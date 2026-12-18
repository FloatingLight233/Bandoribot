import asyncio
import json
from pathlib import Path
import shutil

import pytest
from aiohttp.test_utils import TestClient, TestServer

from core.contracts import RawInput, MemoryItem
from core.multicore import CoreManager
from core.workspace_http import create_workspace_app


def workspace(tmp_path):
    source = Path(__file__).resolve().parents[1]
    shutil.copytree(source / 'personas', tmp_path / 'personas')
    shutil.copytree(source / 'plugins', tmp_path / 'plugins',
                    ignore=shutil.ignore_patterns('tests', 'vendor', 'assets', 'models'))
    (tmp_path / 'config.yaml').write_text('{}', encoding='utf-8')
    return tmp_path


def test_manager_lifecycle_and_shared_memory(tmp_path):
    async def run():
        root = workspace(tmp_path)
        manager = CoreManager(root)
        c2 = manager.create('核心2')
        c3 = manager.create('核心3', copy_from=c2['id'])
        assert (root / 'start-核心2.bat').exists() and (root / 'start-核心3.bat').exists()
        assert manager.slots['default'].state == 'stopped'
        await manager.start(c2['id'])
        assert manager.slots[c2['id']].state == 'running'
        assert manager.slots['default'].state == 'stopped'
        await manager.start('default')
        await manager.start(c3['id'])
        assert manager.slots[c2['id']].runtime.store.path != manager.slots['default'].runtime.store.path
        # Same logical group/message id in two cores is two independent turns.
        raw = RawInput('web', 'same', 'private', 'room', 'alice', 'hello')
        r2 = await manager.slots[c2['id']].runtime.kernel.handle(raw)
        r3 = await manager.slots[c3['id']].runtime.kernel.handle(raw)
        assert r2.outcome == r3.outcome == 'ok'
        assert len(manager.slots[c2['id']].runtime.store.conversations()) == 1
        assert len(manager.slots[c3['id']].runtime.store.conversations()) == 1
        # Stop the default core from a request addressed to core 2.
        await manager.stop('default')
        assert manager.slots[c2['id']].state == manager.slots[c3['id']].state == 'running'
        assert manager.slots['default'].state == 'stopped'
        # Shared memory table is physically shared, business tables are not.
        a, b = manager.slots[c2['id']].runtime.store, manager.slots[c3['id']].runtime.store
        a.db.execute("INSERT INTO shared.memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     ('m1', 'owner', 'default', 'world', '', '', '', '', 'shareable', 'note', 'h1', '{}'))
        assert b.db.execute("SELECT id FROM shared.memories WHERE id='m1'").fetchone()[0] == 'm1'
        # The shared DB was never duplicated into each core.
        assert not (root / 'data' / 'cores' / (c2['id'] + '-shared.sqlite3')).exists()
        await manager.close()
        assert all(slot.state == 'stopped' for slot in manager.slots.values())

    asyncio.run(run())


def test_shared_memory_optimistic_conflict_and_delete_tombstone(tmp_path):
    async def run():
        root = workspace(tmp_path)
        manager = CoreManager(root)
        c2 = manager.create('核心2')
        await manager.start('default')
        await manager.start(c2['id'])
        app = create_workspace_app(manager)
        async with TestClient(TestServer(app)) as client:
            r = await client.post('/api/v1/cores/default/memory', json={'layer': 'world', 'content': 'shared fact'})
            assert r.status == 201, await r.text()
            created = (await r.json())['item']
            mid = created['id']
            assert created['revision'] == 1
            r = await client.put(f'/api/v1/cores/{c2["id"]}/memory/{mid}',
                                 json={'content': 'edited by core2', 'revision': 1})
            assert r.status == 200, await r.text()
            assert (await r.json())['item']['revision'] == 2
            r = await client.put('/api/v1/cores/default/memory/' + mid,
                                 json={'content': 'stale edit', 'revision': 1})
            assert r.status == 409
            r = await client.delete(f'/api/v1/cores/{c2["id"]}/memory/{mid}', json={'revision': 1})
            assert r.status == 409
            r = await client.delete(f'/api/v1/cores/{c2["id"]}/memory/{mid}', json={'revision': 2})
            assert r.status == 200, await r.text()
            runtime = manager.slots['default'].runtime
            # A delayed extraction job carrying the deleted id must not revive it.
            from core.contracts import MemoryItem, plain
            item = MemoryItem(id=mid, tenant_id='default', layer='world', content='stale write', source='extract')
            runtime.store.commit_job('late-job', [{'op': 'memory.upsert', 'item': plain(item), 'maximum': 100}])
            assert runtime.store.memory_get(mid) is None
        await manager.close()

    asyncio.run(run())


def test_http_jobs_metadata_and_lazy_trace(tmp_path):
    async def run():
        root = workspace(tmp_path)
        manager = CoreManager(root)
        runtime = manager._application('default')
        trace = [{'text': 'x' * 20000}]
        with runtime.store.transaction():
            jid = runtime.store.enqueue('test_job', {})
            runtime.store.db.execute("UPDATE jobs SET state='done', trace=? WHERE id=?",
                                     (json.dumps(trace), jid))
        app = create_workspace_app(manager)
        async with TestClient(TestServer(app)) as client:
            response = await client.get('/api/v1/cores/default/jobs')
            assert response.status == 200, await response.text()
            items = await response.json()
            item = next(row for row in items if row['id'] == jid)
            assert 'trace' not in item
            response = await client.get(f'/api/v1/cores/default/jobs/{jid}/trace')
            assert response.status == 200, await response.text()
            assert await response.json() == trace
            response = await client.get('/api/v1/cores/default/jobs/missing/trace')
            assert response.status == 404
        await manager.close()

    asyncio.run(run())


def test_http_core_management_and_revision(tmp_path):
    async def run():
        root = workspace(tmp_path)
        manager = CoreManager(root)
        app = create_workspace_app(manager)
        async with TestClient(TestServer(app)) as client:
            r = await client.get('/api/v1/cores')
            data = await r.json()
            assert r.status == 200 and data['cores'][0]['id'] == 'default'
            r = await client.post('/api/v1/cores', json={'name': '核心2'})
            assert r.status == 201
            item = await r.json()
            cid = item['id']
            r = await client.post(f'/api/v1/cores/{cid}/start', json={})
            assert r.status == 200 and (await r.json())['state'] == 'running'
            # default is still stopped, but a new core can be started/stopped from here.
            r = await client.get('/api/v1/cores/default/config')
            assert r.status == 200
            values = (await r.json())['values']
            values['proactive']['enabled'] = True
            r = await client.put('/api/v1/cores/default/config', json=values)
            assert r.status == 200
            r = await client.get(f'/api/v1/cores/{cid}/config')
            assert (await r.json())['values']['proactive']['enabled'] is False
            # Shared provider becomes visible in both, while independent setting stays local.
            values = (await r.json())['values']
            values['llm']['providers'] = [{'id': 'p1', 'base_url': 'http://localhost:9/v1', 'model': 'm'}]
            values['proactive']['enabled'] = True
            r = await client.put(f'/api/v1/cores/{cid}/config', json=values)
            assert r.status == 200, await r.text()
            d = (await (await client.get('/api/v1/cores/default/config')).json())['values']
            assert d['llm']['providers'][0]['id'] == 'p1'
            assert d['proactive']['enabled'] is True
            r = await client.patch(f'/api/v1/cores/{cid}', json={'name': '群聊助手'})
            assert r.status == 200 and (await r.json())['launcher'] == 'start-群聊助手.bat'
            assert (root / 'start-群聊助手.bat').exists() and not (root / 'start-核心2.bat').exists()
            # stopping core 2 leaves the workspace UI accessible
            r = await client.post(f'/api/v1/cores/{cid}/stop', json={})
            assert r.status == 200
            assert (await client.get('/api/v1/cores')).status == 200
        await manager.close()

    asyncio.run(run())
