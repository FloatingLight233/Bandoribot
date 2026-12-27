import asyncio
import os
import time

from aiohttp.test_utils import TestClient, TestServer

from core.multicore import CoreManager
from core.retention import DEFAULTS, sweep
from core.services.storage import SQLiteStore
from core.workspace_http import create_workspace_app
from test_mc_runtime import workspace


def aged(directory, name, body='{}', days=45):
    directory.mkdir(exist_ok=True, parents=True)
    path = directory / name
    path.write_text(body)
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))
    return path


def test_references_and_expiry(tmp_path):
    data = tmp_path / 'data'
    data.mkdir()
    media = data / 'media'
    key = 'a' * 64
    store = SQLiteStore(data / 'chatbot.sqlite3', core_id='other')
    db = store.db
    db.execute("INSERT INTO messages(id,created_at) VALUES('m',1)")
    db.execute("INSERT INTO message_metadata VALUES('m',?)", ('{"id":"' + key + '"}',))
    db.execute("INSERT INTO turns(turn_id,trace,created_at) VALUES('t','[1]',1)")
    db.execute("INSERT INTO tool_history VALUES('t','c','[]')")
    store.close()
    raw = aged(media, key + '.bin')
    meta = aged(media, key + '.json')
    parsed = aged(media, key + '.parse.json', '{"status":"success"}')
    orphan = aged(media, 'b'*64 + '.bin')
    failed = aged(media, 'b'*64 + '.parse.json', '{"status":"failed"}')
    plugin = aged(data / 'irodori_tts', 'sound.wav')
    assert sweep(tmp_path, DEFAULTS) == 0
    assert raw.exists() and meta.exists() and parsed.exists()
    assert not orphan.exists() and not failed.exists()
    store = SQLiteStore(data / 'chatbot.sqlite3', core_id='other')
    assert store.db.execute('SELECT trace FROM turns').fetchone()[0] == '[]'
    assert not store.db.execute('SELECT * FROM tool_history').fetchall()
    assert store.db.execute('SELECT id FROM messages').fetchone()[0] == 'm'
    store.close()
    assert sweep(tmp_path, dict(DEFAULTS, chat=10)) == 0
    assert not raw.exists() and not meta.exists() and parsed.exists()
    assert sweep(tmp_path, dict(DEFAULTS, success=30)) == 0
    assert not parsed.exists() and plugin.exists()


def test_unreadable_core(tmp_path):
    path = aged(tmp_path / 'data/media', 'a'*64+'.bin')
    aged(tmp_path / 'data/cores', 'bad.sqlite3')
    assert sweep(tmp_path, DEFAULTS)
    assert path.exists()


def test_startup_and_policy(tmp_path):
    async def run():
        manager = CoreManager(workspace(tmp_path))
        trace = aged(tmp_path / 'data/trace', 'c'*64 + '.json')
        url = '/api/v1/workspace/retention'
        async with TestClient(TestServer(create_workspace_app(manager))) as client:
            assert not trace.exists()
            assert (await client.put(url, json=dict(DEFAULTS, at='25:99'))).status == 400
            assert (await client.put(url, json=dict(DEFAULTS, trace=0))).status == 200
        trace = aged(trace.parent, trace.name)
        async with TestClient(TestServer(create_workspace_app(CoreManager(tmp_path)))) as client:
            assert (await (await client.get(url)).json())['policy']['trace'] == 0
            assert trace.exists()
    asyncio.run(run())


def test_daily_schedule_and_chat_interval(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from core.retention import Retention, due

    before = datetime(2026, 1, 1, 23, 59, 52)
    after = before + timedelta(seconds=20)
    assert due(before, after, '00:00')
    assert not due(after, after + timedelta(seconds=20), '00:00')
    assert not due(before, after, '04:00')

    calls = []
    monkeypatch.setattr('core.retention.sweep', lambda root, policy: calls.append(policy))
    service = Retention(tmp_path)
    service.save(dict(DEFAULTS, chat=30, interval=3))

    async def run():
        await service.run(startup=True)
        await service.run()
        service.last_chat -= timedelta(days=3)
        await service.run()

    asyncio.run(run())
    assert [p['chat'] for p in calls] == [30, 0, 30]
    assert all(p['media'] == 30 for p in calls)


def test_reused_attachment(tmp_path):
    from core.services.media import MediaService
    media = MediaService(tmp_path / 'data/media', None, None)
    key = media.save(b'image', 'image/png')['id']
    for file in media.root.iterdir():
        os.utime(file, (1, 1))
    media.info(key)
    assert sweep(tmp_path, DEFAULTS) == 0
    assert media.read(key) == b'image'
