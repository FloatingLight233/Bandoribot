import json
from aiohttp.test_utils import TestClient, TestServer
from core.contracts import ConversationKey
from core.http import create_app
from core.services.storage import SQLiteStore
from test_v2 import app


def populate_large_traces(app):
    conv = ConversationKey('default','web','private','private:overview')
    app.store.create_conversation(conv)
    trace = json.dumps([{'event':'usage','usage':{'prompt_tokens':2,'completion_tokens':1}},
                        {'event':'diagnostic','text':'x'*512000}])
    with app.store.transaction():
        app.store.db.executemany('INSERT INTO turns VALUES(?,?,?,?,?,?,?)',
            [(str(i),conv.key,'input-'+str(i),'ok','{}',trace,float(i)) for i in range(40)])


def test_trace_query_uses_index_without_disk_sort(app):
    populate_large_traces(app)
    plan = app.store.db.execute('''EXPLAIN QUERY PLAN
        SELECT t.turn_id,t.conversation_key,t.outcome,t.trace,t.created_at,c.title AS conversation_title
        FROM turns t LEFT JOIN conversations c ON c.key=t.conversation_key
        ORDER BY t.created_at DESC,t.rowid DESC LIMIT ?''',(500,)).fetchall()
    descriptions = ' '.join(row['detail'] for row in plan)
    assert 'turns_created_at' in descriptions
    assert 'TEMP B-TREE' not in descriptions


async def test_overview_with_large_traces_and_unavailable_temp(app,tmp_path,monkeypatch):
    populate_large_traces(app)
    app.store.db.execute('PRAGMA temp_store=FILE')
    missing = str(tmp_path/'missing-temp')
    monkeypatch.setenv('TEMP',missing)
    monkeypatch.setenv('TMP',missing)
    monkeypatch.setenv('SQLITE_TMPDIR',missing)
    async with TestClient(TestServer(create_app(app))) as client:
        for path in ('/api/v1/status','/api/v1/usage','/api/v1/traces'):
            response = await client.get(path)
            assert response.status == 200
            data = await response.json()
            if path.endswith('/usage'):
                assert data['total'] == {'prompt':80,'completion':40,'total':120}


def test_existing_database_gets_index_on_restart(app):
    path = app.root/'data'/'chatbot.sqlite3'
    app.store.db.execute('DROP INDEX turns_created_at')
    other = SQLiteStore(path)
    try:
        indexes = {r['name'] for r in other.db.execute('PRAGMA index_list(turns)')}
        assert 'turns_created_at' in indexes
    finally:
        other.close()
