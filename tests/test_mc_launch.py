"""Exercise the launcher in temporary workspaces without starting core.http."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from unittest.mock import Mock

import pytest

from core import launch
from core.launch import LauncherRegistry, WorkspaceBusy, WorkspaceLock


def test_packaged_launcher_matches_template(tmp_path):
    source = Path(__file__).resolve().parents[1]
    registry = LauncherRegistry(tmp_path)
    assert registry.ensure('default', '默认') == 'start-默认.bat'
    assert (tmp_path / 'start-默认.bat').read_text() == (source / 'start-默认.bat').read_text()
    assert b'--no-browser' in launch._script('default')
    assert b'--no-browser' not in launch._script('other')
    legacy = tmp_path / 'start-默认.bat'
    legacy.write_bytes(launch._script('default').replace(b' --no-browser', b''))
    assert registry._ours(legacy, 'default')
    assert '-m core.launch --first-run' in (source / 'first_run.bat').read_text()
    assert not (source / 'start.bat').exists()


def test_change_rollback_regeneration_and_manual_edits(tmp_path):
    registry = LauncherRegistry(tmp_path)
    with registry.change('b', '核心2') as name:
        assert name == 'start-核心2.bat'
    original = tmp_path / name
    script = original.read_bytes()
    assert b'--core-id b' in script
    with pytest.raises(RuntimeError):
        with registry.change('b', '群助手', '核心2'):
            raise RuntimeError('simulated config write failure')
    assert original.read_bytes() == script
    assert not (tmp_path / 'start-群助手.bat').exists()
    with registry.change('b', '群助手', '核心2'):
        pass
    new = tmp_path / 'start-群助手.bat'
    assert not original.exists() and new.read_bytes() == script
    new.unlink()
    assert registry.recover({'b': '群助手'}) == []
    assert new.read_bytes() == script
    new.write_text('custom', encoding='utf-8')
    with pytest.raises(ValueError):
        registry.preflight('b', '其他', '群助手')
    assert registry.recover({'b': '群助手'})
    assert new.read_text() == 'custom'


@pytest.mark.parametrize('name', ['../oops', 'a\\b', 'c:d', 'a|b', 'name.', ' ', 'hi\nthere', 'x' * 254])
def test_reject_unsafe_names(tmp_path, name):
    registry = LauncherRegistry(tmp_path)
    with pytest.raises(ValueError):
        registry.ensure('ok', name)
    assert not list(tmp_path.iterdir())


def test_collision_and_safe_template(tmp_path):
    registry = LauncherRegistry(tmp_path)
    registry.ensure('first', 'Alpha')
    with pytest.raises(ValueError):
        registry.ensure('second', 'alpha')
    with pytest.raises(ValueError):
        registry.ensure('bad&echo', 'name')
    name = registry.ensure('safe-id', 'name%PATH%&echo')
    assert b'name%PATH%' not in (tmp_path / name).read_bytes()
    with registry.change('first', 'ALPHA', 'Alpha'):
        pass
    assert any(p.name == 'start-ALPHA.bat' for p in tmp_path.iterdir())


@pytest.mark.parametrize('committed', [True, False])
def test_interrupted_rename_recovered_from_committed_names(tmp_path, committed):
    registry = LauncherRegistry(tmp_path)
    registry.journal.parent.mkdir()
    registry.journal.write_text(json.dumps({'id': 'b', 'old': 'A', 'new': 'B'}))
    registry.ensure('b', 'B')
    expected = 'B' if committed else 'A'
    names = {'b': expected}
    assert registry.recover(names) == registry.recover(names) == []
    assert not registry.journal.exists()
    assert [p.name for p in tmp_path.glob('*.bat')] == [registry.filename(expected)]


def test_exclusive_and_stale_descriptor(tmp_path):
    config = tmp_path / 'custom.yaml'
    lock = WorkspaceLock(tmp_path, 9215, config)
    with lock:
        with pytest.raises(WorkspaceBusy):
            WorkspaceLock(tmp_path, 9100).acquire()
        assert launch.service_port(tmp_path) == launch.service_port(tmp_path, config) == 9215
        with pytest.raises(ValueError):
            launch.service_port(tmp_path, tmp_path / 'other.yaml')
        stale = lock.info.read_bytes()
        assert str(config).encode() not in stale
        # This child probes the lock only. It never imports the application.
        check = ('from core.launch import WorkspaceLock, WorkspaceBusy\n'
                 'import sys\ntry: WorkspaceLock(sys.argv[1]).acquire()\n'
                 'except WorkspaceBusy: sys.exit(0)\nelse: sys.exit(1)')
        subprocess.run([sys.executable, '-c', check, str(tmp_path)], check=True, timeout=10)
    lock.info.write_bytes(stale)
    assert launch.service_port(tmp_path) is None
    with WorkspaceLock(tmp_path):
        assert launch.service_port(tmp_path) is None


def test_spawn_arguments_and_console(tmp_path, monkeypatch):
    popen = Mock()
    monkeypatch.setattr(subprocess, 'Popen', popen)
    config = tmp_path / 'custom.yaml'
    launch._spawn_service(tmp_path, 9922, config)
    assert popen.call_args.args[0] == [sys.executable, '-m', 'core.http', '--root', str(tmp_path),
                                     '--port', '9922', '--config', str(config)]
    if os.name == 'nt':
        assert popen.call_args.kwargs['creationflags'] == subprocess.CREATE_NEW_CONSOLE
    else:
        assert popen.call_args.kwargs['start_new_session']


def test_concurrent_launch_reuses_service_and_routes_correctly(tmp_path, monkeypatch):
    # A disposable fake server validates real HTTP request shapes on loopback.
    cores = {key: {'id': key, 'state': 'stopped'} for key in ('default', 'b', 'c')}
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, data):
            response = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def do_GET(self):
            assert self.path == '/api/v1/cores'
            self.respond({'workspace_id': launch.workspace_id(tmp_path), 'cores': list(cores.values())})

        def do_POST(self):
            assert self.headers['Content-Type'] == 'application/json'
            assert self.rfile.read(int(self.headers['Content-Length'])) == b'{}'
            cid = self.path.split('/')[-2]
            assert self.path == f'/api/v1/cores/{cid}/start'
            requests.append(cid)
            cores[cid]['state'] = 'running'
            self.respond(cores[cid])

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        port = server.server_port
        lock = WorkspaceLock(tmp_path, port)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def start(root, requested_port, config):
                assert root == tmp_path and requested_port == port and config is None
                lock.acquire()
                return Mock(poll=lambda: None)
            spawn = Mock(side_effect=start)
            monkeypatch.setattr(launch, '_spawn_service', spawn)
            browser = Mock()
            monkeypatch.setattr(launch.webbrowser, 'open', browser)
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(launch.launch, tmp_path, cid, port=port, timeout=5) for cid in ('b', 'c')]
                assert [f.result(timeout=7) for f in futures] == [
                    f'http://127.0.0.1:{port}/?core={cid}#overview' for cid in ('b', 'c')]
            assert browser.call_count == 2
            launch.launch(tmp_path, 'b', port=9001, browser=False)
            with pytest.raises(ValueError):
                launch.launch(tmp_path, 'missing', browser=False)
            assert sorted(requests) == ['b', 'c']
            assert cores['default']['state'] == 'stopped'
            spawn.assert_called_once()
        finally:
            lock.release()
            server.shutdown()
            thread.join(timeout=5)


def test_reject_wrong_workspace_and_do_not_start(tmp_path, monkeypatch):
    request = Mock(return_value={'workspace_id': 'other', 'cores': []})
    monkeypatch.setattr(launch, '_request', request)
    with WorkspaceLock(tmp_path, 12345), pytest.raises(RuntimeError):
        launch.launch(tmp_path, 'default', browser=False)
    request.assert_called_once_with(12345)


def test_first_run_only_starts_default_for_new_workspace(tmp_path, monkeypatch):
    call = Mock(return_value='http://127.0.0.1:12345/')
    monkeypatch.setattr(launch, 'launch', call)
    config = tmp_path / 'custom.yaml'
    argv = ['--root', str(tmp_path), '--first-run', '--config', str(config), '--port', '12345']
    assert launch.main(argv) == 0
    call.assert_called_once_with(tmp_path, 'default', port=12345, config=config, browser=True)
    config.touch()
    assert launch.main(argv) == 0
    assert call.call_args.args == (tmp_path, None)
