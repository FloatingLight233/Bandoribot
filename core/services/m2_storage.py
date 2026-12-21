"""Versioned M2 persistence. All effects are written through this commit port."""
import json
from pathlib import Path
import sqlite3
import time
import uuid
from core.contracts import plain, digest, memory_owner_key, memory_content_hash, MemoryItem


def inspect_database(path):
    """Read-only pre-migration report; never creates or migrates the database."""
    target = Path(path)
    if not target.exists():
        return {'database': str(target), 'exists': False}
    db = sqlite3.connect(str(target))
    db.row_factory = sqlite3.Row
    try:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        report = {'database': str(target), 'exists': True, 'user_version': version,
                  'relationships_rows': None, 'memories_rows': None,
                  'legacy_relationship_tables': {}, 'migration_report': {}}
        if 'relationships' in tables:
            report['relationships_rows'] = db.execute('SELECT COUNT(*) FROM relationships').fetchone()[0]
        if 'memories' in tables:
            report['memories_rows'] = db.execute('SELECT COUNT(*) FROM memories').fetchone()[0]
        for name in sorted(tables):
            if name.startswith('relationships_legacy_v3') and name.replace('_', '').isalnum():
                report['legacy_relationship_tables'][name] = db.execute(
                    f'SELECT COUNT(*) FROM {name}').fetchone()[0]
        if 'migrations' in tables:
            row = db.execute("SELECT applied_at,details FROM migrations WHERE id='memory_v4'").fetchone()
            if row:
                report['migration_report'] = {'applied_at': row[0], 'details': json.loads(row[1])}
        report['pending_v4'] = version < 4
        return report
    finally:
        db.close()


class M2Storage:
    def migrate_m2(self, path, existing):
        version=self.db.execute('PRAGMA user_version').fetchone()[0]
        if version>4: raise ValueError('Database version is newer than this application')
        if version>=2:return
        if existing:
            target=Path(str(path)+'.pre-m2-'+str(time.time_ns())+'.bak')
            backup=sqlite3.connect(target)
            try:self.db.backup(backup)
            finally:backup.close()
        with self.transaction():
            for sql in (
                'CREATE TABLE IF NOT EXISTS memories(id TEXT PRIMARY KEY,scope TEXT,scope_key TEXT,content_hash TEXT,payload TEXT)',
                'CREATE UNIQUE INDEX IF NOT EXISTS memories_dedupe ON memories(scope,scope_key,content_hash)',
                'CREATE TABLE IF NOT EXISTS account_links(actor_key TEXT PRIMARY KEY,person_id TEXT,tenant TEXT)',
                'CREATE TABLE IF NOT EXISTS identity_overrides(scope TEXT,scope_key TEXT,mode TEXT,PRIMARY KEY(scope,scope_key))',
                'CREATE TABLE IF NOT EXISTS relationships(scope_key TEXT PRIMARY KEY,payload TEXT)',
                'CREATE TABLE IF NOT EXISTS moods(conversation_key TEXT PRIMARY KEY,payload TEXT)',
                'CREATE TABLE IF NOT EXISTS summaries(conversation_key TEXT PRIMARY KEY,payload TEXT,updated_at REAL)',
                'CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,kind TEXT,payload TEXT,state TEXT,attempts INTEGER,retry_at REAL,error TEXT,created_at REAL,trace TEXT)',
                'CREATE TABLE IF NOT EXISTS effect_ledger(id TEXT PRIMARY KEY,at REAL)',
                'CREATE TABLE IF NOT EXISTS proactive(conversation_key TEXT PRIMARY KEY,payload TEXT)',
                'CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY,turn_id TEXT,tool TEXT,args TEXT,state TEXT,created_at REAL)',
                'CREATE TABLE IF NOT EXISTS tool_history(turn_id TEXT PRIMARY KEY,conversation_key TEXT,payload TEXT)',
                'CREATE TABLE IF NOT EXISTS turn_sources(turn_id TEXT PRIMARY KEY,source TEXT)',
            ):self.db.execute(sql)
            self.db.execute('PRAGMA user_version=2')
            self.audit('database.migrate',{'from':version,'to':2})

    def migrate_memory_v3(self, path, existing):
        version=self.db.execute('PRAGMA user_version').fetchone()[0]
        if version>=3:return
        if existing:
            target=Path(str(path)+'.pre-memory-v3-'+str(time.time_ns())+'.bak')
            backup=sqlite3.connect(target)
            try:self.db.backup(backup)
            finally:backup.close()
        with self.transaction():
            legacy='memories_legacy'
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memories'").fetchone():
                if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(legacy,)).fetchone():
                    legacy='memories_legacy_v2_'+str(time.time_ns())
                self.db.execute(f'ALTER TABLE memories RENAME TO {legacy}')
            self.db.execute('''CREATE TABLE IF NOT EXISTS memories(
                id TEXT PRIMARY KEY, owner_key TEXT NOT NULL, tenant_id TEXT NOT NULL,
                layer TEXT NOT NULL, persona_id TEXT NOT NULL DEFAULT '',
                person_id TEXT NOT NULL DEFAULT '', conversation_key TEXT NOT NULL DEFAULT '',
                actor_id TEXT NOT NULL DEFAULT '', audience TEXT NOT NULL, kind TEXT NOT NULL,
                content_hash TEXT NOT NULL, payload TEXT NOT NULL)''')
            self.db.execute('CREATE UNIQUE INDEX IF NOT EXISTS memories_v3_dedupe ON memories(owner_key,content_hash)')
            self.db.execute('CREATE INDEX IF NOT EXISTS memories_v3_layer ON memories(tenant_id,layer,persona_id,conversation_key)')
            self.db.execute('PRAGMA user_version=3')
            self.audit('database.migrate',{'from':version,'to':3,'legacy_table':legacy})

    def migrate_memory_v4(self, path=None, existing=False, default_importance=0.5):
        version = self.db.execute('PRAGMA user_version').fetchone()[0]
        if version >= 4:
            return
        if not isinstance(default_importance, (int, float)) or not 0 <= default_importance <= 1:
            default_importance = 0.5
        needs_backup = bool(self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name IN "
            "('relationships','memories') LIMIT 1").fetchone())
        if existing and needs_backup and path is not None:
            target = Path(str(path) + '.pre-memory-v4-' + str(time.time_ns()) + '.bak')
            backup = sqlite3.connect(target)
            try:
                self.db.backup(backup)
            finally:
                backup.close()
        report = {}
        with self.transaction():
            # Legacy relationship keys were only a digest of tenant+person, so they
            # cannot be re-derived for a persona-person pair without guessing. Keep
            # them in an isolated table for manual recovery; never read them live
            # and never copy them to every persona.
            self.db.execute('CREATE TABLE IF NOT EXISTS relationships(scope_key TEXT PRIMARY KEY,payload TEXT)')
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='relationships'").fetchone():
                rows = self.db.execute('SELECT COUNT(*) FROM relationships').fetchone()[0]
                report['legacy_relationship_rows'] = rows
                if rows:
                    legacy = 'relationships_legacy_v3'
                    if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                       (legacy,)).fetchone():
                        legacy = 'relationships_legacy_v3_' + str(time.time_ns())
                    self.db.execute(f'ALTER TABLE relationships RENAME TO {legacy}')
                    self.db.execute('CREATE TABLE relationships(scope_key TEXT PRIMARY KEY,payload TEXT)')
                    report['legacy_relationship_table'] = legacy
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memories'").fetchone():
                migrated_at = time.time()
                backfilled = 0
                for row in self.db.execute('SELECT id,payload FROM memories').fetchall():
                    try:
                        payload = json.loads(row['payload'])
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(payload, dict):
                        continue
                    changed = False
                    if 'importance' not in payload:
                        payload['importance'] = default_importance
                        payload['importance_source'] = 'migration'
                        changed = True
                    if 'importance_source' not in payload:
                        payload['importance_source'] = 'migration'
                        changed = True
                    if 'recalled_at' not in payload:
                        payload['recalled_at'] = 0.0
                        changed = True
                    if 'recall_count' not in payload:
                        payload['recall_count'] = 0
                        changed = True
                    if 'decay_class' not in payload:
                        payload['decay_class'] = ''
                        changed = True
                    if not payload.get('created_at'):
                        # The real creation time is unknown; use migration time and
                        # mark it instead of pretending the item is brand new.
                        payload['created_at'] = migrated_at
                        payload['migration_defaulted'] = True
                        backfilled += 1
                        changed = True
                    elif 'migration_defaulted' not in payload:
                        payload['migration_defaulted'] = False
                        changed = True
                    if changed:
                        self.db.execute('UPDATE memories SET payload=? WHERE id=?',
                                        (json.dumps(payload, ensure_ascii=False), row['id']))
                report['created_at_backfilled'] = backfilled
                report['importance_defaulted'] = default_importance
            self.db.execute('CREATE TABLE IF NOT EXISTS migrations(id TEXT PRIMARY KEY, applied_at REAL, details TEXT)')
            self.db.execute('INSERT OR REPLACE INTO migrations VALUES(?,?,?)',
                            ('memory_v4', time.time(), json.dumps(report, ensure_ascii=False)))
            self.db.execute('PRAGMA user_version=4')
            self.audit('database.migrate', {'from': version, 'to': 4, **report})

    def migration_report(self, name='memory_v4'):
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='migrations'").fetchone():
            return {}
        row = self.db.execute('SELECT applied_at,details FROM migrations WHERE id=?', (name,)).fetchone()
        return {'applied_at': row[0], 'details': json.loads(row[1])} if row else {}

    def read_json(self, table, key_name, key, default=None):
        # Callers supply table/column constants, never user-provided identifiers.
        table = self._table(table)
        row=self.db.execute(f'SELECT payload FROM {table} WHERE {key_name}=?',(key,)).fetchone()
        return json.loads(row[0]) if row else default

    def memory_list(self, layer=None, tenant_id=None, persona_id=None, person_id=None,
                    conversation_key=None, actor_id=None):
        conditions, values = [], []
        for column, value in (('layer', layer), ('tenant_id', tenant_id), ('persona_id', persona_id),
                              ('person_id', person_id), ('conversation_key', conversation_key),
                              ('actor_id', actor_id)):
            if value is not None:
                conditions.append(f'{column}=?')
                values.append(value)
        where = (' WHERE ' + ' AND '.join(conditions)) if conditions else ''
        rows = self.db.execute('SELECT payload FROM ' + self._table('memories') + where + ' ORDER BY rowid', values).fetchall()
        return [MemoryItem(**json.loads(r[0])) for r in rows]

    def memory_get(self, item_id):
        row = self.db.execute('SELECT payload FROM ' + self._table('memories') + ' WHERE id=?', (item_id,)).fetchone()
        return MemoryItem(**json.loads(row[0])) if row else None

    @staticmethod
    def _validate_memory(item):
        if item.layer not in ('world', 'user', 'session'):
            raise ValueError('Invalid memory layer')
        from core.services.memory_validation import validate_fields
        validate_fields(item.kind, item.content, item.confidence, item.pinned)
        if not isinstance(item.importance, (int, float)) or not 0 <= item.importance <= 1:
            raise ValueError('Invalid memory importance')
        if not item.tenant_id:
            raise ValueError('Invalid memory')
        if item.layer == 'world':
            if any((item.persona_id, item.person_id, item.conversation_key, item.actor_id)):
                raise ValueError('World memory cannot have owners')
            if item.audience != 'shareable':
                raise ValueError('World memory must be shareable')
        elif item.layer == 'user':
            if not item.persona_id or not item.person_id or item.conversation_key or item.actor_id:
                raise ValueError('Persona-person memory requires persona_id and person_id')
            if item.audience not in ('private', 'shareable'):
                raise ValueError('Invalid persona-person audience')
        else:
            if not item.persona_id or not item.conversation_key:
                raise ValueError('Session memory requires persona_id and conversation_key')
            if item.audience not in ('private', 'group'):
                raise ValueError('Invalid session audience')
            if item.audience == 'private' and not item.actor_id:
                raise ValueError('Private session memory requires actor_id')
            from core.contracts import ConversationKey
            conv = ConversationKey(*json.loads(item.conversation_key))
            if conv.tenant_id != item.tenant_id:
                raise ValueError('Cross-tenant conversation')
            if item.audience == 'group' and conv.conversation_type != 'group':
                raise ValueError('Group memory requires a group conversation')
            if item.audience == 'group' and (item.actor_id or item.person_id):
                raise ValueError('Group-shared session memory cannot have actor_id')

    def memory_revision(self, item_id):
        table = self._table('memory_edits')
        row = self.db.execute(f'SELECT revision FROM {table} WHERE id=?', (item_id,)).fetchone()
        return row[0] if row else 0

    def _memory_deleted(self, item_id):
        table = self._table('memory_edits')
        row = self.db.execute(f'SELECT deleted FROM {table} WHERE id=?', (item_id,)).fetchone()
        return bool(row and row[0])

    def _bump_memory_revision(self, item_id, *, deleted=0):
        table = self._table('memory_edits')
        self.db.execute(f'INSERT INTO {table}(id,revision,deleted) VALUES(?,1,?) '
                        'ON CONFLICT(id) DO UPDATE SET revision=revision+1, deleted=excluded.deleted',
                        (item_id, deleted))

    def _delete_memory_row(self, item_id):
        self.db.execute(f'DELETE FROM {self._table("memories")} WHERE id=?', (item_id,))
        self._bump_memory_revision(item_id, deleted=1)

    def _memory_upsert(self, item, maximum=300, *, manual=False):
        from core.contracts.validation import validate_contract
        validate_contract(item)
        self._validate_memory(item)
        # Retries of a background job must never recreate a deleted memory.
        if not manual and self._memory_deleted(item.id):
            return item.id
        owner = memory_owner_key(item)
        content_hash = memory_content_hash(item.content)
        table = self._table('memories')
        duplicate = self.db.execute(f'SELECT id FROM {table} WHERE owner_key=? AND content_hash=?', (owner, content_hash)).fetchone()
        if not manual and not item.supersedes:
            from core.services.memory_confirmation import confirmation
            candidates = [MemoryItem(**json.loads(r[0])) for r in self.db.execute(
                f'SELECT payload FROM {table} WHERE owner_key=? AND audience=? AND kind=?',
                (owner,item.audience,item.kind))]
            replaced = {m.supersedes for m in candidates}
            for old in candidates:
                if not old or old.id in replaced:
                    continue
                confirmed = confirmation(old,item)
                if confirmed is not None:
                    if confirmed == old:
                        return old.id
                    item = confirmed
                    content_hash = memory_content_hash(item.content)
                    break
        if duplicate and duplicate[0] != item.id:
            if item.supersedes == duplicate[0]:
                # Serialize ownership-preserving replacement inside the caller transaction.
                self.db.execute(f'UPDATE {table} SET content_hash=? WHERE id=?',
                                (content_hash + ':superseded:' + duplicate[0], duplicate[0]))
            else:
                return duplicate[0]
        current = self.memory_get(item.id)
        if current and memory_owner_key(current) != owner:
            raise ValueError('Memory ownership is immutable')
        if item.supersedes == item.id:
            raise ValueError('A memory cannot supersede itself')
        if item.supersedes:
            old = self.db.execute(f'SELECT owner_key FROM {table} WHERE id=?', (item.supersedes,)).fetchone()
            if not old or old[0] != owner:
                raise ValueError('Invalid supersedes target')
        self.db.execute(f'''INSERT OR REPLACE INTO {table}
            (id,owner_key,tenant_id,layer,persona_id,person_id,conversation_key,actor_id,
             audience,kind,content_hash,payload) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
            (item.id, owner, item.tenant_id, item.layer, item.persona_id, item.person_id,
             item.conversation_key, item.actor_id, item.audience, item.kind, content_hash,
             json.dumps(plain(item), ensure_ascii=False)))
        items = [m for m in self.memory_list() if memory_owner_key(m) == owner]
        removable = sorted((m for m in items if not m.pinned and m.id != item.id), key=lambda m: m.created_at)
        if len(items) - len(removable) > maximum:
            raise ValueError('Pinned memories exceed scope capacity')
        for old in removable[:max(0, len(items) - maximum)]:
            self._delete_memory_row(old.id)
        self._bump_memory_revision(item.id)
        self.audit('memory.upsert', {'id': item.id, 'layer': item.layer, 'owner_hash': digest(owner), 'content_hash': content_hash})
        return item.id

    def memory_delete(self, item_id):
        from contextlib import nullcontext
        with (nullcontext() if self.db.in_transaction else self.transaction()):
            self._delete_memory_row(item_id)

    def enqueue(self, kind, payload, job_id=None):
        job_id=job_id or uuid.uuid4().hex
        self.db.execute('INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,?,?,?,?,?)',
            (job_id,kind,json.dumps(plain(payload),ensure_ascii=False),'pending',0,0,'',time.time(),'[]'))
        return job_id

    def jobs(self):
        return [dict(r) for r in self.db.execute('SELECT id,kind,state,attempts,retry_at,error,created_at FROM main.jobs ORDER BY created_at DESC LIMIT 200')]

    def job_trace(self, job_id):
        return self.db.execute('SELECT trace FROM main.jobs WHERE id=?', (job_id,)).fetchone()

    def claim_job(self):
        with self.transaction():
            row=self.db.execute("SELECT * FROM jobs WHERE state='pending' AND retry_at<=? ORDER BY created_at LIMIT 1",(time.time(),)).fetchone()
            if not row:return None
            self.db.execute("UPDATE jobs SET state='running',attempts=attempts+1 WHERE id=?",(row['id'],))
            return dict(row)

    def recover_jobs(self):
        with self.transaction():self.db.execute("UPDATE jobs SET state='pending' WHERE state='running'")

    def record_auxiliary(self,jid,kind,trace,error=''):
        with self.transaction():
            self.db.execute('INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?,?,?,?,?)',
                (jid,kind,'{}','error' if error else 'done',1,0,error,time.time(),json.dumps(plain(trace))))
            self.audit('aux.complete',{'id':jid,'kind':kind,'error':error})

    def expire_approvals(self):
        with self.transaction():self.db.execute("UPDATE approvals SET state='expired' WHERE state='pending'")

    def retry_job(self,jid):
        with self.transaction():
            row=self.db.execute('SELECT state FROM jobs WHERE id=?',(jid,)).fetchone()
            if not row or row[0]!='failed':raise ValueError('Only failed jobs can be retried')
            self.db.execute("UPDATE jobs SET state='pending',attempts=0,retry_at=0,error='' WHERE id=?",(jid,))
            self.audit('job.retry',{'id':jid})

    def commit_job(self, job_id, effects, *, trace=()):
        with self.transaction():
            if self.db.execute('SELECT 1 FROM effect_ledger WHERE id=?',(job_id,)).fetchone():return False
            for effect in effects:
                op=effect['op']
                if op=='memory.upsert':self._memory_upsert(MemoryItem(**effect['item']),effect.get('maximum',300),manual=effect.get('manual',False))
                elif op=='memory.delete':
                    self.memory_delete(effect['id'])
                    self.audit('memory.delete', {'id':effect['id']})
                elif op=='summary':
                    self.db.execute('INSERT OR REPLACE INTO summaries VALUES(?,?,?)',(effect['conversation'],json.dumps(effect['value'],ensure_ascii=False),time.time()))
                elif op=='relation':self.db.execute(f'INSERT OR REPLACE INTO {self._table("relationships")} VALUES(?,?)',(effect['key'],json.dumps(effect['value'])))
                elif op=='mood':self.db.execute('INSERT OR REPLACE INTO moods VALUES(?,?)',(effect['key'],json.dumps(effect['value'])))
                elif op=='proactive':self.db.execute('INSERT OR REPLACE INTO proactive VALUES(?,?)',(effect['key'],json.dumps(effect['value'])))
                elif op=='enqueue':
                    if effect['kind'] not in ('external_memory','external_delete'):raise ValueError('Invalid outbox effect')
                    self.enqueue(effect['kind'],effect['payload'],effect['id'])
                else:raise ValueError('Unknown commit effect')
            self.db.execute('INSERT INTO effect_ledger VALUES(?,?)',(job_id,time.time()))
            self.db.execute("UPDATE jobs SET state='done',error='',trace=? WHERE id=?",(json.dumps(plain(trace)),job_id))
            self.audit('job.commit',{'job_id':job_id,'operations':[e['op'] for e in effects]})
        return True

    def job_state(self, job_id, state, error='', trace=(),retry_at=None):
        with self.transaction():
            self.db.execute('UPDATE jobs SET state=?,error=?,trace=? WHERE id=?',(state,error,json.dumps(plain(trace)),job_id))
            if retry_at is not None:self.db.execute('UPDATE jobs SET retry_at=? WHERE id=?',(retry_at,job_id))

    def identity_link(self, actor, person_id):
        from core.contracts.validation import validate_contract
        validate_contract(actor)
        if not isinstance(person_id,str) or not person_id.strip() or len(person_id)>128:raise ValueError('Invalid person id')
        with self.transaction():
            self.db.execute(f'INSERT OR REPLACE INTO {self._table("account_links")} VALUES(?,?,?)',(digest(plain(actor)),person_id,actor.tenant_id))
            self.audit('identity.link',{'actor_hash':digest(actor),'person_hash':digest(person_id),'verified_by':'local_admin'})

    def identity_override(self, scope, key, mode):
        if scope not in ('person','conversation') or mode not in ('separate','hybrid','same','reset'):raise ValueError('Invalid identity override')
        with self.transaction():
            if mode=='reset':self.db.execute('DELETE FROM identity_overrides WHERE scope=? AND scope_key=?',(scope,key))
            else:self.db.execute('INSERT OR REPLACE INTO identity_overrides VALUES(?,?,?)',(scope,key,mode))
            self.audit('identity.override',{'scope':scope,'key_hash':digest(key),'mode':mode})

    def approval_create(self,turn_id,tool,args):
        aid=uuid.uuid4().hex
        with self.transaction():
            self.db.execute('INSERT INTO approvals VALUES(?,?,?,?,?,?)',(aid,turn_id,tool,json.dumps(plain(args),ensure_ascii=False),'pending',time.time()))
            self.audit('tool.approval.request',{'id':aid,'tool':tool,'args_hash':digest(args)})
        return aid

    def approval_resolve(self,aid,state):
        if state not in ('approved','denied','expired','cancelled'):raise ValueError('Invalid approval decision')
        with self.transaction():
            changed=self.db.execute("UPDATE approvals SET state=? WHERE id=? AND state='pending'",(state,aid)).rowcount
            if not changed:raise ValueError('Approval is no longer pending')
            self.audit('tool.approval.resolve',{'id':aid,'state':state})

    def prepare_substeps(self,ctx):
        config=ctx.config.values
        count=self.db.execute("SELECT count(DISTINCT t.turn_id) FROM turns t JOIN messages m ON t.turn_id=m.turn_id WHERE t.conversation_key=? AND t.outcome='ok' AND m.role='user'",(ctx.conversation.key,)).fetchone()[0]+1
        enabled=ctx.outcome=='ok' and ctx.state.get('source','user')=='user'
        jobs=[{'kind':'extract','enabled':enabled and config['memory']['enabled'] and count%config['memory']['extract_after_turns']==0},
              {'kind':'compress','enabled':enabled and config['compression']['enabled']},
              {'kind':'relation','enabled':enabled and config['relationship']['model_extract']}]
        relation=[ctx.state['relation_delta']] if enabled and ctx.state.get('relation_delta') else []
        return {'commit.memory':jobs,'commit.relation':relation,'commit.audit':[]}

    def apply_substep(self,name,payload,ctx):
        items=payload.get('items',())
        if not isinstance(items,(list,tuple)):raise ValueError('Invalid commit items')
        if name=='commit.memory':
            jobs={}
            for item in items:
                if item.get('kind') not in ('extract','compress','relation') or type(item.get('enabled')) is not bool or item['kind'] in jobs:raise ValueError('Invalid background plan')
                jobs[item['kind']]=item['enabled']
            ctx.state['commit_jobs']=jobs
        elif name=='commit.relation':
            if len(items)>1:raise ValueError('One relation delta per turn')
            if items:
                delta=dict(items[0]);bounds={'affection':(-5,5),'trust':(-3,3),'familiarity':(0,3)}
                if set(delta)!=set(bounds) or any(type(delta[k]) is not int or not low<=delta[k]<=high for k,(low,high) in bounds.items()):raise ValueError('Invalid relation delta')
                ctx.state['relation_delta']=delta
            else:ctx.state.pop('relation_update',None)

    def commit_m2_turn(self, ctx):
        """Called inside S10's existing transaction."""
        source=ctx.state.get('source','user')
        self.db.execute('INSERT OR REPLACE INTO turn_sources VALUES(?,?)',(ctx.turn_id,source))
        if ctx.state.get('tool_messages'):
            self.db.execute('INSERT OR REPLACE INTO tool_history VALUES(?,?,?)',(ctx.turn_id,ctx.conversation.key,json.dumps(plain(ctx.state['tool_messages']),ensure_ascii=False)))
        if source=='user':
            active=self.read_json('proactive','conversation_key',ctx.conversation.key,{})
            active.update(last_input=time.time(),actor=ctx.raw.user_id,unanswered=ctx.outcome!='ok')
            self.db.execute('INSERT OR REPLACE INTO proactive VALUES(?,?)',(ctx.conversation.key,json.dumps(active)))
        delivered=[r.at for r in ctx.receipts if r.status=='delivered']
        if delivered:
            active=self.read_json('proactive','conversation_key',ctx.conversation.key,{})
            active['last_bot_output']=max(active.get('last_bot_output',0),max(delivered))
            self.db.execute('INSERT OR REPLACE INTO proactive VALUES(?,?)',(ctx.conversation.key,json.dumps(active)))
        if ctx.outcome!='ok':return
        relation=ctx.state.get('relation_update')
        if relation and source=='user':
            settings=ctx.config.values['relationship']
            baseline=100 if settings['preset']=='lover' else 0
            latest=self.read_json('relationships','scope_key',ctx.state['relation_key'],{k:baseline for k in ('affection','trust','familiarity')})
            for key,delta in ctx.state.get('relation_delta',{}).items():
                floor=(100 if settings['preset']=='lover' else settings['floors'][key]) if settings['enforce_floor'] else 0
                relation[key]=max(floor,min(100,latest[key]+delta))
            self.db.execute(f'INSERT OR REPLACE INTO {self._table("relationships")} VALUES(?,?)',(ctx.state['relation_key'],json.dumps(relation)))
        emotion=ctx.state.get('emotion')
        if emotion:self.db.execute('INSERT OR REPLACE INTO moods VALUES(?,?)',(ctx.conversation.key,json.dumps(emotion)))
        active=self.read_json('proactive','conversation_key',ctx.conversation.key,{})
        if source=='proactive':
            from datetime import datetime
            from zoneinfo import ZoneInfo
            day=datetime.now(ZoneInfo(ctx.config.values['proactive']['schedule']['timezone'])).date().isoformat()
            count=active.get('count',0) if active.get('day')==day else 0
            active.update(last_send=time.time(),day=day,count=count+1,unanswered=False)
        self.db.execute('INSERT OR REPLACE INTO proactive VALUES(?,?)',(ctx.conversation.key,json.dumps(active)))
        config=ctx.config.values
        count=self.db.execute("SELECT count(DISTINCT t.turn_id) FROM turns t JOIN messages m ON t.turn_id=m.turn_id WHERE t.conversation_key=? AND t.outcome='ok' AND m.role='user'",(ctx.conversation.key,)).fetchone()[0]+1
        payload={'conversation':plain(ctx.conversation),'actor':plain(ctx.actor),'person':plain(ctx.person),
                 'persona_id':ctx.persona.id if ctx.persona else '',
                 'memory_person_id':ctx.state.get('memory_person_id',ctx.person.person_id),
                 'mode':ctx.state.get('link_mode','separate'),'backend':config['memory']['backend'],
                 'provider':config['memory']['provider'],'source_turn':ctx.turn_id}
        jobs=ctx.state.get('commit_jobs',{})
        if source=='user' and config['memory']['enabled'] and jobs.get('extract',count%config['memory']['extract_after_turns']==0):
            self.enqueue('extract',payload,ctx.turn_id+':extract')
        if source=='user' and config['compression']['enabled'] and jobs.get('compress',True):
            self.enqueue('compress',payload,ctx.turn_id+':compress')
        if source=='user' and config['relationship']['model_extract'] and jobs.get('relation',True):
            self.enqueue('relation',payload,ctx.turn_id+':relation')
