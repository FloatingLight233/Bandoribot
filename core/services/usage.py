"""Durable, idempotent accounting for actual model requests (never estimates)."""
import json
import time
import uuid


class UsageService:
    def __init__(self, store):
        self.db = store.db
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS model_usage(
          call_id TEXT PRIMARY KEY, created_at REAL, turn_id TEXT, conversation_key TEXT,
          source TEXT, plugin_id TEXT, role TEXT, purpose TEXT, provider TEXT, status TEXT,
          usage TEXT, prompt INTEGER, completion INTEGER, total INTEGER, known INTEGER);
        CREATE INDEX IF NOT EXISTS model_usage_created ON model_usage(created_at DESC);
        CREATE TABLE IF NOT EXISTS usage_imports(source TEXT PRIMARY KEY, last_row INTEGER);
        ''')

    def report(self, usage, *, call_id=None, ctx=None, source='core', plugin_id='',
               role='', purpose='', provider='', status='ok', turn_id='', conversation_key='', created_at=None):
        """One ID per network attempt. Re-reporting that ID is a no-op."""
        if not isinstance(usage, dict) and not hasattr(usage, 'items'):
            raise ValueError('usage must be a mapping')
        usage = dict(usage)
        for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'input_tokens', 'output_tokens'):
            if key in usage and (type(usage[key]) is not int or usage[key] < 0):
                raise ValueError('Token counts must be nonnegative integers')
        prompt = usage.get('prompt_tokens', usage.get('input_tokens', 0))
        completion = usage.get('completion_tokens', usage.get('output_tokens', 0))
        total = usage.get('total_tokens', prompt + completion)
        known = any(k in usage for k in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'input_tokens', 'output_tokens'))
        if ctx is not None:
            turn_id = getattr(ctx, 'usage_turn_id', '') or getattr(ctx, 'turn_id', turn_id)
            conv = getattr(ctx, 'conversation', None)
            conversation_key = getattr(ctx, 'conversation_key', '') or getattr(conv, 'key', conversation_key)
            source = getattr(ctx, 'usage_source', source) if source == 'core' else source
            plugin_id = plugin_id or getattr(ctx, 'usage_plugin_id', '')
        call_id = call_id or uuid.uuid4().hex
        if not isinstance(call_id, str) or not call_id or len(call_id) > 256:
            raise ValueError('Invalid call_id')
        self.db.execute('INSERT OR IGNORE INTO model_usage VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (call_id, time.time() if created_at is None else created_at, turn_id, conversation_key,
                         source, plugin_id, role, purpose, provider, status, json.dumps(usage),
                         prompt, completion, total, int(known)))
        return call_id

    def import_history(self):
        # Stream old traces once, using rowid instead of sorting their large JSON.
        for table, identity in (('turns', 'turn_id'), ('jobs', 'id')):
            checkpoint = self.db.execute('SELECT last_row FROM usage_imports WHERE source=?', (table,)).fetchone()
            last = checkpoint[0] if checkpoint else 0
            columns = 'conversation_key' if table == 'turns' else 'payload,kind'
            for row in self.db.execute(f'SELECT rowid AS n,{identity} AS id,trace,created_at,{columns} FROM {table} WHERE rowid>? ORDER BY rowid', (last,)):
                try:
                    trace = json.loads(row['trace'] or '[]')
                    payload = json.loads(row['payload'] or '{}') if table == 'jobs' else {}
                    conv = row['conversation_key'] if table == 'turns' else payload.get('conversation', '')
                    if isinstance(conv, dict):
                        from core.contracts import ConversationKey
                        conv = ConversationKey(**conv).key
                    responses = [(i, e) for i, e in enumerate(trace) if isinstance(e, dict) and e.get('event') == 'model.response']
                    if not responses:
                        agent = any(e.get('event') == 'agent.model' and e.get('usage') for e in trace if isinstance(e, dict))
                        responses = [(i, e) for i, e in enumerate(trace) if isinstance(e, dict) and isinstance(e.get('usage'), dict)
                                     and not (agent and e.get('event') == 'usage')]
                    for i, event in responses:
                        response = event.get('response') or event
                        self.report(response.get('usage') or {}, call_id=response.get('usage_id') or event.get('usage_id') or f'legacy:{table}:{row["id"]}:{i}',
                                    turn_id=row['id'], conversation_key=conv or '', source='legacy-turn' if table == 'turns' else 'background',
                                    purpose=event.get('task', '') or (row['kind'] if table == 'jobs' else ''), provider=event.get('provider', ''),
                                    status='error' if event.get('error') else 'ok', created_at=row['created_at'])
                except (ValueError, TypeError, KeyError):
                    pass
                self.db.execute('INSERT OR REPLACE INTO usage_imports VALUES(?,?)', (table, row['n']))

    def calls(self, *, limit=100, offset=0, plugin_id=None, source=None, conversation_key=None):
        self.import_history()
        if not 1 <= limit <= 500 or offset < 0:
            raise ValueError('limit must be 1..500 and offset must be nonnegative')
        conditions, args = [], []
        for key, value in (('plugin_id', plugin_id), ('source', source), ('conversation_key', conversation_key)):
            if value is not None:
                conditions.append(key + '=?'); args.append(value)
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        count = self.db.execute('SELECT count(*) FROM model_usage' + where, args).fetchone()[0]
        rows = self.db.execute('SELECT * FROM model_usage' + where + ' ORDER BY created_at DESC LIMIT ? OFFSET ?', (*args, limit, offset))
        items = []
        for row in rows:
            item = dict(row); item['usage'] = json.loads(item['usage']); item['known'] = bool(item['known'])
            item['kind'] = item['source']; item['task'] = item['purpose']
            title = self.db.execute('SELECT title FROM conversations WHERE key=?', (item['conversation_key'],)).fetchone()
            item['conversation_title'] = title[0] if title else ''
            items.append(item)
        return {'items': items, 'count': count, 'limit': limit, 'offset': offset}

    def summary(self):
        self.import_history()
        totals = self.db.execute('SELECT COALESCE(sum(prompt),0),COALESCE(sum(completion),0),COALESCE(sum(total),0),count(*),COALESCE(sum(known),0) FROM model_usage').fetchone()
        groups = {}
        for field in ('conversation_key', 'source', 'plugin_id'):
            rows = self.db.execute(f'SELECT {field},sum(prompt) AS prompt,sum(completion) AS completion,sum(total) AS total,count(*) AS calls,count(DISTINCT turn_id) AS turns FROM model_usage GROUP BY {field}')
            values = [dict(r) for r in rows]
            if field == 'conversation_key':
                for item in values:
                    title = self.db.execute('SELECT title FROM conversations WHERE key=?', (item[field],)).fetchone()
                    item['conversation_title'] = title[0] if title else '未关联会话'
            groups['by_' + ('conversation' if field == 'conversation_key' else 'plugin' if field == 'plugin_id' else field)] = sorted(values, key=lambda x: x['total'], reverse=True)
        return {'total': dict(zip(('prompt', 'completion', 'total'), totals[:3])),
                'coverage': {'calls': totals[3], 'reported': totals[4], 'unknown': totals[3]-totals[4]},
                'scope': 'all_saved_requests', **groups, 'calls': self.calls()['items']}
