import asyncio
import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer

from core.contracts import RawInput, digest
from core.core_cleanup import CoreFiles, recover_core_files
from core.multicore import CoreManager, CoreUnavailable
from core.workspace_http import create_workspace_app
from test_mc_runtime import workspace


def test_delete_running_core_cleans_only_private_files(tmp_path):
    async def run():
        manager = CoreManager(workspace(tmp_path))
        cid = manager.create('delete-me')['id']
        await manager.start(cid)
        await manager.start('default')
        runtime = manager.slots[cid].runtime
        other = manager.slots['default'].runtime
        await runtime.kernel.handle(RawInput('web', 'm1', 'private', 'room', 'alice', 'hello'))
        trace = [runtime.kernel.trace_root / (digest(row[0]) + '.json')
                 for row in runtime.store.db.execute('SELECT turn_id FROM turns')]
        assert trace and all(p.exists() for p in trace)
        shared = copy.deepcopy(manager.config._doc['shared'])
        other_config = copy.deepcopy(manager.config.cores['default'])
        other.store.db.execute("INSERT INTO shared.meta VALUES('delete-test', 'keep')")
        files = [tmp_path / 'data' / 'cores' / cid / 'private.txt',
                 tmp_path / 'data' / 'gptsovits_voice' / 'cores' / cid / 'audio.wav',
                 tmp_path / 'data' / 'luvpet' / 'cores' / cid / 'private.json',
                 tmp_path / 'data' / 'cores' / (cid + '.sqlite3.pre-m2-123.bak')]
        keep = [tmp_path / 'data' / 'gptsovits_voice' / 'server' / 'shared.txt',
                tmp_path / 'data' / 'media' / 'shared.txt',
                tmp_path / 'data' / 'cores' / (cid + '-other.sqlite3'),
                tmp_path / 'data' / 'trace' / ('f' * 64 + '.json')]
        for p in files + keep:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('keep-or-delete', 'utf-8')
        result = await manager.delete(cid)
        assert result == {'id': cid, 'deleted': True}
        assert cid not in manager.slots and cid not in manager.config.cores
        assert cid not in manager.config._views
        assert manager.config._doc['shared'] == shared
        assert manager.config.cores['default'] == other_config
        assert manager.slots['default'].state == 'running'
        assert other.store.db.execute("SELECT value FROM shared.meta WHERE key='delete-test'").fetchone()[0] == 'keep'
        assert all(not p.exists() for p in files + trace)
        assert not (tmp_path / 'data' / 'cores' / (cid + '.sqlite3')).exists()
        assert not (tmp_path / 'start-delete-me.bat').exists()
        assert all(p.exists() for p in keep)
        assert not list((tmp_path / 'data').glob('.core-delete-*'))
        await manager.close()
    asyncio.run(run())


def test_delete_rollback_and_modified_launcher_protection(tmp_path):
    async def run():
        manager = CoreManager(workspace(tmp_path))
        cid = manager.create('delete-me')['id']
        manager._application(cid)
        db = tmp_path / 'data' / 'cores' / (cid + '.sqlite3')
        script = tmp_path / 'start-delete-me.bat'
        with patch.object(manager.config, '_atomic_write', side_effect=OSError('disk full')):
            with pytest.raises(OSError):
                await manager.delete(cid)
        assert cid in manager.config.cores and db.exists() and script.exists()
        assert not list((tmp_path / 'data').glob('.core-delete-*'))
        script.write_text('user script', 'utf-8')
        with pytest.raises(ValueError):
            await manager.delete(cid)
        assert script.read_text() == 'user script' and db.exists()
        assert cid in manager.slots
        async with TestClient(TestServer(create_workspace_app(manager))) as client:
            response = await client.delete('/api/v1/cores/' + cid, json={})
            assert response.status == 409
            assert 'error' in await response.json()
            assert script.read_text() == 'user script' and db.exists()
        await manager.close()
    asyncio.run(run())


@pytest.mark.parametrize('committed', [False, True])
def test_interrupted_delete_recovery(tmp_path, committed):
    manager = CoreManager(workspace(tmp_path))
    cid = manager.create('delete-me')['id']
    private = tmp_path / 'data' / 'cores' / cid / 'private.txt'
    private.parent.mkdir(parents=True)
    private.write_text('private', 'utf-8')
    files = CoreFiles(tmp_path, manager.launchers, cid, 'delete-me')
    files.prepare(['default'])
    if committed:
        manager.config.delete(cid)
        manager.slots.pop(cid)
    assert not recover_core_files(tmp_path, manager.launchers, manager.config.cores)
    assert private.exists() is not committed
    assert (tmp_path / 'start-delete-me.bat').exists() is not committed
    assert not files.staging.exists()
    asyncio.run(manager.close())


def test_http_delete_default_restart_and_last_core_guard(tmp_path):
    async def run():
        manager = CoreManager(workspace(tmp_path))
        cid = manager.create('remaining')['id']
        async with TestClient(TestServer(create_workspace_app(manager))) as client:
            response = await client.delete('/api/v1/cores/default', json={})
            assert response.status == 200, await response.text()
            assert (await client.get('/api/v1/cores/default/config')).status == 404
            assert (await client.delete('/api/v1/cores/missing', json={})).status == 404
            assert (await client.delete('/api/v1/cores/' + cid, json={})).status == 409
        manager = CoreManager(tmp_path)
        assert list(manager.slots) == [cid]
        await manager.start(cid)
        assert manager.slots[cid].state == 'running'
        assert not (tmp_path / 'data' / 'chatbot.sqlite3').exists()
        with pytest.raises(CoreUnavailable):
            await manager.delete(cid)
        await manager.close()
    asyncio.run(run())


@pytest.mark.parametrize('nested', [False, True])
def test_delete_rejects_junction_before_touching_files(tmp_path, nested):
    async def run():
        manager = CoreManager(workspace(tmp_path))
        cid = manager.create('delete-me')['id']
        shared = tmp_path / 'data' / 'shared-assets'
        shared.mkdir()
        marker = shared / 'keep.txt'
        marker.write_text('shared', 'utf-8')
        private = tmp_path / 'data' / 'cores' / cid
        private.mkdir(parents=True)
        redirected = private / 'linked' if nested else private
        if nested:
            redirected.mkdir()
        try:
            # This workspace does not grant permission to create NTFS junctions.
            with patch.object(Path, 'is_junction', lambda path: path == redirected):
                with pytest.raises(ValueError):
                    await manager.delete(cid)
            assert marker.read_text() == 'shared'
            assert cid in manager.slots
        finally:
            await manager.close()
    asyncio.run(run())


def test_delete_drains_requests_and_rejects_queued_start(tmp_path):
    async def run():
        manager = CoreManager(workspace(tmp_path))
        cid = manager.create('delete-me')['id']
        await manager.start(cid)
        entered, release = asyncio.Event(), asyncio.Event()
        async def request():
            async with manager.request(cid):
                entered.set()
                await release.wait()
        task = asyncio.create_task(request())
        await entered.wait()
        deleting = asyncio.create_task(manager.delete(cid))
        await asyncio.sleep(0)
        assert manager.slots[cid].state == 'deleting'
        with pytest.raises(CoreUnavailable):
            async with manager.request(cid, online=False):
                pass
        starting = asyncio.create_task(manager.start(cid))
        release.set()
        await task
        assert (await deleting)['deleted']
        with pytest.raises(CoreUnavailable):
            await starting
        assert cid not in manager.slots
        await manager.close()
    asyncio.run(run())


def test_cleanup_failure_is_recovered_on_restart(tmp_path):
    async def run():
        manager = CoreManager(workspace(tmp_path))
        cid = manager.create('delete-me')['id']
        private = tmp_path / 'data' / 'cores' / cid / 'private.txt'
        private.parent.mkdir(parents=True)
        private.write_text('private', 'utf-8')
        with patch.object(CoreFiles, 'finish', side_effect=OSError('busy file')):
            assert 'warning' in await manager.delete(cid)
        assert cid not in manager.slots
        assert list((tmp_path / 'data').glob('.core-delete-*'))
        await manager.close()
        manager = CoreManager(tmp_path)
        assert not manager.warnings
        assert not list((tmp_path / 'data').glob('.core-delete-*'))
        assert not private.exists()
        await manager.close()
    asyncio.run(run())


def test_shared_trace_is_preserved_and_cli_survives_default_delete(tmp_path):
    async def run():
        manager = CoreManager(workspace(tmp_path))
        cid = manager.create('remaining')['id']
        for core_id in ('default', cid):
            store = manager._application(core_id).store
            store.db.execute('INSERT INTO turns VALUES(?,?,?,?,?,?,?)',
                             ('shared-turn', 'conv', 'input', 'ok', '{}', '[]', 1))
        trace = tmp_path / 'data' / 'trace' / (digest('shared-turn') + '.json')
        trace.write_text('shared trace', 'utf-8')
        await manager.delete('default')
        assert trace.read_text() == 'shared trace'
        await manager.close()
        from core.cli import run as cli_run
        args = SimpleNamespace(root=tmp_path, config=None, message='hello', conversation='console')
        assert await cli_run(args)
        assert not (tmp_path / 'data' / 'chatbot.sqlite3').exists()
    asyncio.run(run())
