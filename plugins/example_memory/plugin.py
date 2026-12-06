"""Reference MemoryStore: its persistence is invoked only through CommitPort jobs."""
import json
from pathlib import Path
import sqlite3
from core.contracts import MemoryItem, MemoryHit, plain


class IndependentMemory:
    def __init__(self):
        path=Path(__file__).parent/'data'/'memory.sqlite3'
        path.parent.mkdir(exist_ok=True)
        self.db=sqlite3.connect(path)
        self.db.execute('CREATE TABLE IF NOT EXISTS facts(id TEXT PRIMARY KEY,payload TEXT)')
    async def query(self,q):
        items=[MemoryItem(**json.loads(r[0])) for r in self.db.execute('SELECT payload FROM facts')]
        def match(m):
            return (m.tenant_id==q.tenant_id and m.layer==q.layer
                and m.persona_id==q.persona_id
                and (not q.person_id or m.person_id==q.person_id)
                and m.conversation_key==q.conversation_key
                and m.actor_id==q.actor_id
                and (not q.kinds or m.kind in q.kinds))
        return [MemoryHit(m,1,'provider') for m in items if match(m)][:q.limit]
    async def upsert(self,item):
        with self.db:self.db.execute('INSERT OR REPLACE INTO facts VALUES(?,?)',(item.id,json.dumps(plain(item),ensure_ascii=False)))
    async def delete(self,item_id):
        with self.db:self.db.execute('DELETE FROM facts WHERE id=?',(item_id,))
    async def export(self):return json.dumps([json.loads(r[0]) for r in self.db.execute('SELECT payload FROM facts')],ensure_ascii=False).encode()
    async def import_(self,data):
        for item in json.loads(data):await self.upsert(MemoryItem(**item))
    def close(self):self.db.close()


def register(ctx):ctx.provide('memory:example',IndependentMemory)
