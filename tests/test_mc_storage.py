import sqlite3
from pathlib import Path
from core.services.storage import SQLiteStore


def test_legacy_mode_keeps_single_db(tmp_path):
    path = tmp_path / 'data' / 'chatbot.sqlite3'
    store = SQLiteStore(path)
    assert store.core_id is None
    assert store.db.execute("SELECT name FROM main.sqlite_master WHERE name='memories'").fetchone()
    assert not store.db.execute("SELECT name FROM pragma_database_list WHERE name='shared'").fetchone()
    store.close()


def test_core2_direct_start_imports_legacy_and_isolates_business_db(tmp_path):
    path = tmp_path / 'data' / 'chatbot.sqlite3'
    legacy = SQLiteStore(path)
    legacy.db.execute("INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", ('m1','owner','t','world','','','','','shareable','note','hash','{}'))
    legacy.close()
    core = SQLiteStore(path, core_id='core2')
    assert core.path == path.parent / 'cores' / 'core2.sqlite3'
    assert core.db.execute("SELECT name FROM shared.sqlite_master WHERE name='memories'").fetchone()
    assert core.db.execute("SELECT id FROM shared.memories WHERE id='m1'").fetchone()[0] == 'm1'
    core.db.execute("CREATE TABLE IF NOT EXISTS conversations(key TEXT PRIMARY KEY, title TEXT, created_at REAL)")
    core.db.execute("INSERT INTO conversations VALUES('c2','core2',0)")
    core.close()
    assert not (path.parent / 'chatbot.sqlite3').exists() is False
    assert SQLiteStore(path, core_id='default').db.execute("SELECT key FROM conversations").fetchone() is None


def test_shared_memory_deduplicates_across_cores(tmp_path):
    path = tmp_path / 'data' / 'chatbot.sqlite3'
    a = SQLiteStore(path, core_id='a')
    b = SQLiteStore(path, core_id='b')
    a.db.execute("INSERT INTO shared.memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", ('m1','o','t','world','','','','','shareable','note','h','{}'))
    with b.transaction():
        assert b.db.execute("SELECT id FROM shared.memories WHERE owner_key='o' AND content_hash='h'").fetchone()[0] == 'm1'
    a.close(); b.close()
