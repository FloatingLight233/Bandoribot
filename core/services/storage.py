from __future__ import annotations
import json
from pathlib import Path
import sqlite3
import time
from core.contracts import *
from .m2_storage import M2Storage


class SQLiteStore(M2Storage):
    def __init__(self, path, migration_default_importance=0.5, *, core_id=None):
        # Legacy callers (core_id=None) retain the original single-file behavior.
        base_path = Path(path).resolve() if str(path) != ':memory:' else path
        legacy_path = base_path
        self.core_id = core_id
        if core_id is not None:
            if not isinstance(core_id, str) or not core_id or any(c in core_id for c in '/\\\\'):
                raise ValueError('Invalid core_id')
            if core_id != 'default' and str(base_path) != ':memory:':
                # A core can be started directly: migrate/import legacy shared data
                # before opening its isolated business database.
                if Path(legacy_path).exists():
                    legacy_store = SQLiteStore(legacy_path, migration_default_importance, core_id='default')
                    legacy_store.close()
                base_path = base_path.parent / 'cores' / (core_id + '.sqlite3')
        self.path = base_path
        existing = Path(base_path).exists() if str(base_path) != ':memory:' else False
        if str(base_path) != ':memory:':
            Path(base_path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(base_path, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA busy_timeout=10000')
        if core_id is not None:
            self.shared_path = ':memory:' if str(base_path) == ':memory:' else str((Path(base_path).parent if core_id == 'default' else Path(base_path).parent.parent) / 'shared.sqlite3')
            self.db.execute('ATTACH DATABASE ? AS shared', (self.shared_path,))
        else:
            self.shared_path = None
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS memory_edits(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS conversations(key TEXT PRIMARY KEY, title TEXT, created_at REAL);
        CREATE TABLE IF NOT EXISTS turns(turn_id TEXT PRIMARY KEY, conversation_key TEXT, input_key TEXT UNIQUE,
          outcome TEXT, result TEXT, trace TEXT, created_at REAL);
        CREATE INDEX IF NOT EXISTS turns_created_at ON turns(created_at);
        CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, conversation_key TEXT, turn_id TEXT,
          role TEXT, content TEXT, actor TEXT, persona TEXT, receipt TEXT, created_at REAL);
        CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_key, created_at);
        CREATE TABLE IF NOT EXISTS message_metadata(message_id TEXT PRIMARY KEY,payload TEXT);
        CREATE TABLE IF NOT EXISTS persona_bindings(scope TEXT, scope_key TEXT, persona_id TEXT,
          version TEXT, PRIMARY KEY(scope, scope_key));
        CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, action TEXT, detail TEXT, at REAL);
        ''')
        self.migrate_m2(base_path,existing)
        self.migrate_memory_v3(base_path,existing)
        self.migrate_memory_v4(base_path,existing,migration_default_importance)
        if core_id is not None:
            self._init_shared_store()
        from .usage import UsageService
        self.usage = UsageService(self)

    def _init_shared_store(self):
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS shared.memories(
          id TEXT PRIMARY KEY, owner_key TEXT NOT NULL, tenant_id TEXT NOT NULL,
          layer TEXT NOT NULL, persona_id TEXT NOT NULL DEFAULT '', person_id TEXT NOT NULL DEFAULT '',
          conversation_key TEXT NOT NULL DEFAULT '', actor_id TEXT NOT NULL DEFAULT '', audience TEXT NOT NULL,
          kind TEXT NOT NULL, content_hash TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS shared.memories_v3_dedupe ON memories(owner_key,content_hash);
        CREATE INDEX IF NOT EXISTS shared.memories_v3_layer ON memories(tenant_id,layer,persona_id,conversation_key);
        CREATE TABLE IF NOT EXISTS shared.account_links(actor_key TEXT PRIMARY KEY,person_id TEXT,tenant TEXT);
        CREATE TABLE IF NOT EXISTS shared.relationships(scope_key TEXT PRIMARY KEY,payload TEXT);
        CREATE TABLE IF NOT EXISTS shared.memory_edits(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS shared.meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        ''')
        # Import the pre-multicore database once. A delete tombstone must not be
        # overwritten by importing the old main rows again on the next restart.
        if self.core_id == 'default':
            with self.transaction():
                imported = self.db.execute("SELECT 1 FROM shared.meta WHERE key='legacy_imported'").fetchone()
                if not imported:
                    existing = self.db.execute('SELECT COUNT(*) FROM shared.memories').fetchone()[0]
                    edits = self.db.execute('SELECT COUNT(*) FROM shared.memory_edits').fetchone()[0]
                    if not existing and not edits:
                        self.db.execute('''INSERT OR IGNORE INTO shared.memories
                            SELECT id,owner_key,tenant_id,layer,persona_id,person_id,conversation_key,actor_id,audience,kind,content_hash,payload FROM main.memories''')
                        self.db.execute('INSERT OR IGNORE INTO shared.memory_edits SELECT * FROM main.memory_edits')
                        self.db.execute('INSERT OR IGNORE INTO shared.account_links SELECT * FROM main.account_links')
                        self.db.execute('INSERT OR IGNORE INTO shared.relationships SELECT * FROM main.relationships')
                    self.db.execute("INSERT OR REPLACE INTO shared.meta VALUES('legacy_imported','1')")

    def close(self):
        self.db.close()

    def _table(self, name):
        if self.core_id is not None and name in {'memories', 'account_links', 'relationships','memory_edits'}:
            return 'shared.' + name
        return name

    def seen(self, raw):
        return self.db.execute('SELECT 1 FROM turns WHERE input_key=?', (self.input_key(raw),)).fetchone() is not None

    @staticmethod
    def input_key(raw):
        # Include tenant to avoid cross-tenant message-id collisions.
        return json.dumps([raw.tenant_id, raw.channel, raw.message_id])

    @staticmethod
    def default_conversation_title(conv):
        if conv.channel_id == 'web':
            return '新会话'
        kind = '群聊' if conv.conversation_type == 'group' else '私聊'
        return f'{conv.channel_id} · {kind} {conv.conversation_id.split(":", 1)[-1]}'[:100]

    def create_conversation(self, conv, title='新会话'):
        if not isinstance(title, str) or not title.strip() or title == '新会话':
            title = self.default_conversation_title(conv)
        title = ' '.join(title.split())[:100]
        self.db.execute('INSERT OR IGNORE INTO conversations VALUES(?,?,?)', (conv.key, title, time.time()))
        # Upgrade old automatic names, preserving manually chosen titles.
        self.db.execute("UPDATE conversations SET title=? WHERE key=? AND (title='新会话' OR title='' OR title=?)",
                        (title, conv.key, self.default_conversation_title(conv)))

    def conversations(self):
        result = []
        for row in self.db.execute('SELECT * FROM conversations ORDER BY created_at DESC'):
            item = dict(row)
            if not item['title'] or item['title'] == '新会话':
                try:
                    conv = ConversationKey(*json.loads(item['key']))
                    item['title'] = self.default_conversation_title(conv)
                except (ValueError, TypeError):
                    # Retain unstructured legacy rows during database migration.
                    pass
            result.append(item)
        return result

    def subject_rows(self):
        """Distinct (conversation_key, actor) pairs that ever spoke as a user.

        Used only to enumerate known chat subjects for the management UI; it never
        returns message text and is not an identity source by itself.
        """
        return [dict(row) for row in self.db.execute(
            "SELECT DISTINCT conversation_key, actor FROM messages WHERE role='user'")]

    def legacy_relationship_tables(self):
        tables = [row[0] for row in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'relationships_legacy_v3%'")
            if row[0].replace('_', '').isalnum()]
        return {name: self.db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0] for name in tables}

    def messages(self, conv_key):
        result = []
        for r in self.db.execute('''SELECT m.*,COALESCE(s.source,'user') AS source,t.result AS turn_result FROM messages m
            LEFT JOIN turn_sources s ON s.turn_id=m.turn_id LEFT JOIN turns t ON t.turn_id=m.turn_id
            WHERE m.conversation_key=? ORDER BY m.created_at,m.rowid''', (conv_key,)):
            row = dict(r)
            row['receipt'] = json.loads(row['receipt']) if row['receipt'] else None
            turn_result=json.loads(row.pop('turn_result') or '{}')
            row['emotion']=(turn_result.get('accepted') or {}).get('emotion','') if row['role']=='assistant' else ''
            meta = self.db.execute('SELECT payload FROM message_metadata WHERE message_id=?', (row['id'],)).fetchone()
            row['attachments'] = json.loads(meta[0]).get('attachments', []) if meta else []
            result.append(row)
        return result

    def history(self, conv, rounds):
        rows = self.db.execute('''SELECT * FROM messages WHERE conversation_key=? AND turn_id IN
          (SELECT turn_id FROM turns WHERE conversation_key=? ORDER BY created_at DESC,rowid DESC LIMIT ?)
          ORDER BY created_at,rowid''', (conv.key, conv.key, rounds)).fetchall()
        result=[];injected=set()
        for r in rows:
            actor=ActorKey(**json.loads(r['actor']))
            def inject():
                if r['turn_id'] in injected:return
                injected.add(r['turn_id'])
                transcript=self.read_json('tool_history','turn_id',r['turn_id'],[])
                for i,message in enumerate(transcript):
                    result.append(Message(r['turn_id']+':tool:'+str(i),conv,actor,message.get('content') or '',source=message['role'],
                        received_at=r['created_at'],turn_id=r['turn_id'],tool_calls=tuple(message.get('tool_calls',())),tool_call_id=message.get('tool_call_id','')))
            if r['role']=='assistant':inject()
            meta = self.db.execute('SELECT payload FROM message_metadata WHERE message_id=?',(r['id'],)).fetchone()
            metadata = json.loads(meta[0]) if meta else {}
            result.append(Message(r['id'],conv,actor,r['content'],source=r['role'],received_at=metadata.get('time',r['created_at']),turn_id=r['turn_id'],metadata=metadata))
        return tuple(result)

    def binding(self, scope, key):
        r = self.db.execute('SELECT persona_id FROM persona_bindings WHERE scope=? AND scope_key=?', (scope, key)).fetchone()
        return r[0] if r else None

    def bind(self, scope, key, persona):
        with self.transaction():
            if persona is None:
                self.db.execute('DELETE FROM persona_bindings WHERE scope=? AND scope_key=?', (scope, key))
            else:
                self.db.execute('INSERT OR REPLACE INTO persona_bindings VALUES(?,?,?,?)', (scope, key, persona.id, persona.version))
            self.audit('persona.bind', {'scope': scope, 'scope_hash': digest(key), 'persona': persona.id if persona else None})

    def rename_conversation(self, conv, title):
        if not isinstance(title, str) or not title.strip() or len(title) > 100:
            raise ValueError('Invalid conversation title')
        title = title.strip()
        with self.transaction():
            changed = self.db.execute('UPDATE conversations SET title=? WHERE key=?', (title, conv.key)).rowcount
            if not changed:
                raise ValueError('Unknown conversation')
            self.audit('conversation.rename', {'key_hash': digest(conv.key), 'title': title})

    def delete_conversation(self, conv, external_memory_deletes=()):
        with self.transaction():
            if not self.db.execute('SELECT 1 FROM conversations WHERE key=?', (conv.key,)).fetchone():
                raise ValueError('Unknown conversation')
            turn_ids = [r[0] for r in self.db.execute(
                'SELECT turn_id FROM turns WHERE conversation_key=?', (conv.key,))]
            self.db.execute('DELETE FROM messages WHERE conversation_key=?', (conv.key,))
            self.db.execute('DELETE FROM tool_history WHERE conversation_key=?', (conv.key,))
            for offset in range(0, len(turn_ids), 500):
                chunk = turn_ids[offset:offset + 500]
                marks = ','.join('?' for _ in chunk)
                self.db.execute(f'DELETE FROM turn_sources WHERE turn_id IN ({marks})', chunk)
                self.db.execute(f'DELETE FROM approvals WHERE turn_id IN ({marks})', chunk)
            self.db.execute('DELETE FROM turns WHERE conversation_key=?', (conv.key,))
            self.db.execute('DELETE FROM summaries WHERE conversation_key=?', (conv.key,))
            self.db.execute('DELETE FROM proactive WHERE conversation_key=?', (conv.key,))
            self.db.execute('DELETE FROM moods WHERE conversation_key=?', (conv.key,))
            self.db.execute("DELETE FROM persona_bindings WHERE scope='conversation' AND scope_key=?", (conv.key,))
            self.db.execute("DELETE FROM identity_overrides WHERE scope='conversation' AND scope_key=?", (conv.key,))
            # Session memories are shared; deleting a core's chat history must not
            # delete records visible to another core. Shared deletion is explicit.
            turn_set = set(turn_ids)
            for row in self.db.execute('SELECT id,payload FROM jobs').fetchall():
                try:
                    payload = json.loads(row['payload'])
                except (TypeError, ValueError):
                    continue
                associated = payload.get('conversation', {})
                associated_key = ConversationKey(**associated).key if associated else ''
                memory_items = payload.get('items', [])
                if payload.get('source_turn') in turn_set or associated_key == conv.key:
                    self.db.execute('DELETE FROM jobs WHERE id=?', (row['id'],))
                elif memory_items:
                    retained = [i for i in memory_items if not (i.get('layer') == 'session' and i.get('conversation_key') == conv.key)]
                    if len(retained) != len(memory_items):
                        if retained:
                            payload['items'] = retained
                            self.db.execute('UPDATE jobs SET payload=? WHERE id=?', (json.dumps(payload), row['id']))
                        else:
                            self.db.execute('DELETE FROM jobs WHERE id=?', (row['id'],))
            for settings, item_id in external_memory_deletes:
                self.enqueue('external_delete', {'settings': settings, 'id': item_id})
            self.db.execute('DELETE FROM conversations WHERE key=?', (conv.key,))
            self.db.execute('DELETE FROM message_metadata WHERE message_id NOT IN (SELECT id FROM messages)')
            self.audit('conversation.delete', {'key_hash': digest(conv.key), 'turns': len(turn_ids)})

    def audit(self, action, detail):
        self.db.execute('INSERT INTO audit(action,detail,at) VALUES(?,?,?)', (action, json.dumps(plain(detail)), time.time()))

    def transaction(self):
        from contextlib import contextmanager
        @contextmanager
        def run():
            self.db.execute('BEGIN IMMEDIATE')
            try:
                yield
                self.db.execute('COMMIT')
            except BaseException:
                self.db.execute('ROLLBACK')
                raise
        return run()

    async def commit(self, ctx, accepted, receipts):
        old = self.db.execute('SELECT result FROM turns WHERE turn_id=?', (ctx.turn_id,)).fetchone()
        if old:
            value = json.loads(old[0])
            return CommittedTurn(value['turn_id'], AcceptedOutput(**value['accepted']) if value['accepted'] else None,
                                 tuple(Receipt(**r) for r in value['receipts']), value['outcome'],tuple(value.get('memory_refs',())))
        result = CommittedTurn(ctx.turn_id, accepted, receipts, ctx.outcome,tuple(ctx.state.get('memory_ids',())))
        now = time.time()
        started = time.monotonic()
        with self.transaction():
            self.create_conversation(ctx.conversation, ctx.raw.raw_meta.get('conversation_title', '新会话'))
            actor = json.dumps(plain(ctx.actor))
            persona = ctx.persona.id + '@' + ctx.persona.version if ctx.persona else ''
            if ctx.state.get('source','user')=='user':
                self.db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?)', (
                    ctx.turn_id + ':user', ctx.conversation.key, ctx.turn_id, 'user', ctx.raw.text,
                    actor, persona, None, ctx.raw.received_at or now))
                meta = dict(ctx.raw.raw_meta.get('message_context', {}))
                meta.update(message_id=ctx.raw.message_id, speaker_id=ctx.raw.user_id, channel=ctx.raw.channel,
                            time=ctx.raw.received_at or now, reply_to=ctx.raw.reply_to, role='user')
                meta['attachments'] = plain(ctx.raw.attachments)
                meta.setdefault('types', ['text', *[a.type for a in ctx.raw.attachments]])
                self.db.execute('INSERT INTO message_metadata VALUES(?,?)',(ctx.turn_id+':user',json.dumps(plain(meta),ensure_ascii=False)))
            # Only sent/attempted segments become assistant history; failed segments remain visible via receipts.
            if ctx.plan:
                for i, (part, receipt) in enumerate(zip(ctx.plan.parts, receipts)):
                    if receipt.status == 'delivered':
                        self.db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?)', (
                            ctx.turn_id + ':' + str(i), ctx.conversation.key, ctx.turn_id, 'assistant', part.text,
                            actor, persona, json.dumps(plain(receipt)), receipt.at or now))
                        meta = dict(message_id=receipt.message_id,speaker_id=ctx.config.values['bot_user_id'],
                                    speaker_name=ctx.persona.name, role='assistant',channel=part.channel,
                                    time=receipt.at or now,types=(['text'] if part.text else [])+[a.type for a in part.attachments],
                                    attachments=plain(part.attachments),reply_to=part.quote)
                        overrides = ctx.state.get('delivery_metadata', {}).get(i, {})
                        for field in ('speaker_id','speaker_name','time','types','reply_to','attachments'):
                            if field in overrides:
                                meta[field] = plain(overrides[field])
                        self.db.execute('INSERT INTO message_metadata VALUES(?,?)',(ctx.turn_id+':'+str(i),json.dumps(meta,ensure_ascii=False)))
            pending_binding = ctx.state.get('persona_binding')
            if pending_binding is not None:
                value = pending_binding
                if value == 'reset':
                    self.db.execute("DELETE FROM persona_bindings WHERE scope='conversation' AND scope_key=?", (ctx.conversation.key,))
                else:
                    self.db.execute('INSERT OR REPLACE INTO persona_bindings VALUES(?,?,?,?)', (
                        'conversation', ctx.conversation.key, value.id, value.version))
            self.commit_m2_turn(ctx)
            if hasattr(self, 'task_service'):
                self.task_service.commit(ctx)
            self.audit('turn.commit', {'turn_id': ctx.turn_id, 'outcome': ctx.outcome,
                                      'substeps': ctx.state.get('commit_substeps', {})})
            for event in reversed(ctx.trace):
                if event.get('stage') == 'commit' and event.get('event') == 'stage':
                    event.update(status='transaction.prepared', latency_ms=int((time.monotonic()-started)*1000))
                    break
            self.db.execute('INSERT INTO turns VALUES(?,?,?,?,?,?,?)', (
                ctx.turn_id, ctx.conversation.key, self.input_key(ctx.raw), ctx.outcome,
                json.dumps(plain(result), ensure_ascii=False), __import__('core.observability', fromlist=['redact']).redact(json.dumps(ctx.trace, ensure_ascii=False)), now))
        return result

    def traces(self):
        return [dict(r) for r in self.db.execute('SELECT turn_id,outcome,created_at FROM turns ORDER BY created_at DESC LIMIT 200')]

    def _trace_rows(self, limit=200):
        return self.db.execute('''SELECT t.turn_id,t.conversation_key,t.outcome,t.trace,t.created_at,
            c.title AS conversation_title FROM turns t LEFT JOIN conversations c ON c.key=t.conversation_key
            ORDER BY t.created_at DESC,t.rowid DESC LIMIT ?''', (limit,)).fetchall()

    @staticmethod
    def _trace_usage(trace):
        prompt = completion = total = 0
        calls = []
        # Agent rounds already contain one usage event per model call; the
        # llm.invoke guard repeats the final call, so do not count both.
        has_agent_usage = any(isinstance(event, dict) and event.get('event') == 'agent.model' and event.get('usage')
                              for event in trace)
        responses = [e for e in trace if e.get('event') == 'model.response']
        if responses:
            trace = [{'event': 'model.response', 'usage': e['response']['usage']} for e in responses]
            has_agent_usage = False
        for event in trace:
            usage = event.get('usage') if isinstance(event, dict) else None
            if not isinstance(usage, dict):
                continue
            if has_agent_usage and event.get('event') == 'usage':
                continue
            p = int(usage.get('prompt_tokens', 0) or 0)
            c = int(usage.get('completion_tokens', 0) or 0)
            t = int(usage.get('total_tokens', 0) or (p + c))
            prompt += p
            completion += c
            total += t
            calls.append({'kind': event.get('event', 'usage'), 'task': event.get('task', ''),
                          'prompt': p, 'completion': c, 'total': t})
        return prompt, completion, total, calls

    def usage_summary(self, limit=500):
        return self.usage.summary()

    def trace_overview(self, limit=200):
        result = []
        for row in self._trace_rows(limit):
            try:
                trace = json.loads(row['trace'] or '[]')
            except (TypeError, ValueError):
                trace = []
            prompt, completion, tokens, calls = self._trace_usage(trace)
            user = self.db.execute("SELECT content FROM messages WHERE turn_id=? AND role='user' ORDER BY rowid LIMIT 1",
                                   (row['turn_id'],)).fetchone()
            stages = [event.get('stage') for event in trace
                      if isinstance(event, dict) and event.get('event') == 'stage' and event.get('stage')]
            plugins = sorted({event.get('plugin_id') for event in trace
                              if isinstance(event, dict) and event.get('plugin_id')})
            result.append({'turn_id': row['turn_id'], 'conversation_key': row['conversation_key'],
                           'conversation_title': row['conversation_title'] or '',
                           'outcome': row['outcome'], 'created_at': row['created_at'],
                           'user_text': (user[0] if user else '')[:160],
                           'tokens': {'prompt': prompt, 'completion': completion, 'total': tokens},
                           'calls': calls, 'stages': [stage for stage in stages if stage],
                           'plugins': plugins})
        return result

    def trace(self, turn_id):
        r = self.db.execute('SELECT trace FROM turns WHERE turn_id=?', (turn_id,)).fetchone()
        return json.loads(r[0]) if r else None

    def stats(self):
        return {'turns': self.db.execute('SELECT count(*) FROM turns').fetchone()[0],
                'conversations': self.db.execute('SELECT count(*) FROM conversations').fetchone()[0],
                'recent_errors': [dict(r) for r in self.db.execute("SELECT turn_id,outcome,created_at FROM turns WHERE outcome IN ('error','commit_failed') ORDER BY created_at DESC LIMIT 10")]}
