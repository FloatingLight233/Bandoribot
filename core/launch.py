"""Short-lived Windows launcher and shared workspace/launcher lifecycle helpers.

Only the management service owns the database and the persistent console. A
launcher serializes service discovery/startup, then asks that service to start
one core. All filesystem transactions run under the manager's workspace lock.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import webbrowser


def workspace_id(root):
    """Stable across processes, equivalent relative paths and Windows aliases."""
    path = os.path.normcase(str(Path(root).resolve()))
    return hashlib.sha256(os.fsencode(path)).hexdigest()


class WorkspaceBusy(RuntimeError):
    pass


class _FileLock:
    """Lock byte zero. Never unlink the lock file, even after an unclean exit."""
    def __init__(self, path):
        self.path = path
        self.file = None

    def acquire(self):
        if self.file is not None:
            raise WorkspaceBusy('工作区已锁定')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open('a+b')
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if not isinstance(exc, (BlockingIOError, PermissionError)):
                raise
            raise WorkspaceBusy('工作区已由其他进程使用') from None
        self.file = handle
        return self

    def release(self):
        if self.file is not None:
            self.file.close()  # OS releases the lock on close, also on process exit.
            self.file = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()


def _publish(path, content, *, replace=False):
    """Publish complete bytes. A newly arrived user script must never be replaced."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if replace:
            os.replace(temp, path)
        elif os.name == 'nt':
            os.rename(temp, path)  # Windows fails if destination exists.
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class WorkspaceLock(_FileLock):
    """Hold throughout HTTP/CLI lifetime, before constructing any runtime."""
    def __init__(self, root, port=None, config=None):
        self.root = Path(root).resolve()
        super().__init__(self.root / 'data' / '.workspace.lock')
        self.info = self.path.with_suffix('.json')
        self.port = port
        self.config = config or self.root / 'config.yaml'

    def acquire(self):
        super().acquire()
        try:
            info = {'workspace_id': workspace_id(self.root), 'port': self.port,
                    'config_id': workspace_id(self.config)}
            _publish(self.info, json.dumps(info).encode(), replace=True)
        except BaseException:
            super().release()
            raise
        return self

    def release(self):
        try:
            if self.file is not None:
                self.info.unlink(missing_ok=True)
        finally:
            super().release()


def service_port(root, config=None):
    """Return only a live lock owner's port. Never trust stale discovery files."""
    lock = WorkspaceLock(root)
    try:
        with _FileLock(lock.path):
            return None
    except WorkspaceBusy:
        pass
    try:
        info = json.loads(lock.info.read_bytes())
    except (FileNotFoundError, ValueError):
        return None  # Service is still publishing its descriptor.
    if not isinstance(info, dict) or info.get('workspace_id') != workspace_id(root):
        return None
    if config is not None and info.get('config_id') != workspace_id(config):
        raise ValueError('当前工作区正在使用另一份配置')
    port = info.get('port')
    return port if type(port) is int and 0 < port < 65536 else None


def _validate_id(core_id):
    if not isinstance(core_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', core_id):
        raise ValueError('核心 ID 无效')
    return core_id


def _script(core_id):
    text = rf'''@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo [BandoriBotV2] Run first_run.bat to install dependencies.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m core.launch --console --core-id {_validate_id(core_id)}{' --no-browser' if core_id == 'default' else ''} %*
set "rc=%ERRORLEVEL%"
if not "%rc%"=="0" (
    echo [BandoriBotV2] Launch failed, exit code %rc%.
)
if not defined BANDORI_NO_PAUSE pause
exit /b %rc%
'''
    return text.replace('\n', '\r\n').encode('ascii')


class LauncherRegistry:
    """Publish fixed-ID BAT files, reconciled to the committed configuration."""
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.journal = self.root / 'data' / '.launcher-change.json'

    @staticmethod
    def filename(name):
        if (not isinstance(name, str) or not name or name.strip() != name or name.endswith('.')
                or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)):
            raise ValueError('核心名称不能包含 Windows 文件名保留字符、首尾空格或末尾句点')
        filename = f'start-{name}.bat'
        if len(filename.encode('utf-16-le')) > 510:
            raise ValueError('核心启动脚本文件名过长')
        return filename

    def _target(self, name):
        path = self.root / self.filename(name)
        if len(str(path).encode('utf-16-le')) >= 520:
            raise ValueError('启动脚本路径过长')
        return path

    @staticmethod
    def _ours(path, core_id):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2048:
            return False
        # Checkout may normalize CRLF to LF.
        actual = path.read_bytes().replace(b'\r\n', b'\n')
        expected = _script(core_id).replace(b'\r\n', b'\n')
        # Recognize the previous generated launcher during upgrades.
        return actual == expected or (core_id == 'default' and actual == expected.replace(b' --no-browser', b''))

    def preflight(self, core_id, name, old_name=None):
        _validate_id(core_id)
        target = self._target(name)
        old = self._target(old_name) if old_name is not None else None
        for item in self.root.iterdir():
            if item.name.casefold() == target.name.casefold():
                if (item.name != target.name and item != old) or not self._ours(item, core_id):
                    raise ValueError('启动脚本已被占用或修改，请先备份并移开冲突文件')
        if old is not None and os.path.lexists(old) and not self._ours(old, core_id):
            raise ValueError('原启动脚本已被修改，请先备份并移开冲突文件')
        return target.name

    def ensure(self, core_id, name):
        path = self.root / self.preflight(core_id, name)
        if not os.path.lexists(path):
            _publish(path, _script(core_id))
        return path.name

    def _cleanup(self, core_id, name):
        path = self._target(name)
        if os.path.lexists(path):
            if not self._ours(path, core_id):
                raise ValueError('保留了用户修改过的启动脚本')
            path.unlink()

    @contextmanager
    def change(self, core_id, name, old_name=None):
        """Prepare filesystem changes, then yield to the manager's atomic config save."""
        filename = self.preflight(core_id, name, old_name)
        if name == old_name:
            yield self.ensure(core_id, name)
            return
        target = self.root / filename
        original = self._target(old_name) if old_name is not None else None
        if os.path.lexists(self.journal):
            raise ValueError('上次启动脚本操作未完成，请先执行恢复')
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        record = {'id': core_id, 'new': name, 'old': old_name}
        _publish(self.journal, json.dumps(record).encode())
        removed = created = False
        try:
            if original is not None and original.exists():
                self._cleanup(core_id, old_name)
                removed = True
            if not os.path.lexists(target):
                _publish(target, _script(core_id))
                created = True
            elif not self._ours(target, core_id):
                raise ValueError('目标启动脚本已存在')
            yield filename
        except BaseException:
            if created:
                self._cleanup(core_id, name)
            if removed:
                self.ensure(core_id, old_name)
            self.journal.unlink()
            raise
        self.journal.unlink()

    def recover(self, names):
        """Reconcile interrupted changes and missing scripts, never overwrite edits."""
        warnings = []
        if self.journal.exists():
            try:
                record = json.loads(self.journal.read_bytes())
                cid = _validate_id(record['id'])
                expected = names.get(cid)
                for name in (record['new'], record['old']):
                    if name is not None and name != expected:
                        self._cleanup(cid, name)
                self.journal.unlink()
            except (OSError, ValueError, KeyError, TypeError):
                warnings.append('启动脚本恢复遇到冲突，已保留现场')
        for cid, name in names.items():
            try:
                self.ensure(cid, name)
            except (OSError, ValueError):
                warnings.append(f'核心 {cid} 的启动脚本遇到冲突或无法写入')
        return warnings


def _spawn_service(root, port, config):
    args = [sys.executable, '-m', 'core.http', '--root', str(root), '--port', str(port)]
    if config is not None:
        args.extend(['--config', str(config)])
    # The management console must outlive every short-lived launcher process.
    options = ({'creationflags': subprocess.CREATE_NEW_CONSOLE} if os.name == 'nt'
               else {'start_new_session': True})
    return subprocess.Popen(args, **options)


def _request(port, core_id=None, timeout=2):
    conn = HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        if core_id is None:
            conn.request('GET', '/api/v1/cores')
        else:
            conn.request('POST', f'/api/v1/cores/{_validate_id(core_id)}/start', b'{}',
                         {'Content-Type': 'application/json'})
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise RuntimeError(f'管理服务请求失败，HTTP {response.status}')
        try:
            result = json.loads(response.read(2_000_000))
        except ValueError:
            raise RuntimeError('管理服务返回的数据无效') from None
        if not isinstance(result, dict):
            raise RuntimeError('管理服务返回的数据无效')
        return result
    finally:
        conn.close()


def _listing(root, port):
    data = _request(port)
    if data.get('workspace_id') != workspace_id(root) or not isinstance(data.get('cores'), list):
        raise RuntimeError('服务不属于此工作区，已取消操作')
    return {item['id']: item for item in data['cores'] if isinstance(item, dict) and 'id' in item}


def _connect(root, port, config, timeout):
    """Serialize cold starts only. Never hold this lock while starting a core."""
    deadline = time.monotonic() + timeout
    gate = _FileLock(root / 'data' / '.launch.lock')
    while True:
        try:
            gate.acquire()
            break
        except WorkspaceBusy:
            if time.monotonic() >= deadline:
                raise RuntimeError('等待其他启动器超时') from None
            time.sleep(.1)
    try:
        child = None
        while time.monotonic() < deadline:
            active = service_port(root, config)
            if active is not None:
                try:
                    return active, _listing(root, active)
                except (OSError, HTTPException):
                    pass  # Workspace locked but HTTP socket not listening yet.
            elif child is None:
                try:
                    with _FileLock(WorkspaceLock(root).path):
                        pass
                except WorkspaceBusy:
                    pass  # Another service or offline CLI still owns this workspace.
                else:
                    child = _spawn_service(root, port, config)
            if child is not None and child.poll() is not None and active is None:
                raise RuntimeError('管理服务已退出，请检查端口占用和工作区配置')
            time.sleep(.1)
        raise RuntimeError('等待管理服务就绪超时，请检查工作区占用和服务日志')
    finally:
        gate.release()


def launch(root, core_id=None, *, port=8765, config=None, browser=True, timeout=90):
    """Connect to the shared WebUI, optionally ensuring one core is online."""
    root = Path(root).resolve()
    if not root.is_dir() or not 0 < port < 65536:
        raise ValueError('工作区路径或端口无效')
    if core_id is not None:
        _validate_id(core_id)
    config = Path(config).resolve() if config is not None else None
    active, cores = _connect(root, port, config, timeout)
    url = f'http://127.0.0.1:{active}/'
    failed = False
    if core_id is not None:
        if core_id not in cores:
            raise ValueError('指定的核心不存在，请检查启动脚本')
        item = cores[core_id]
        if item.get('state') != 'running':
            item = _request(active, core_id, timeout=timeout)
            if item.get('id') != core_id:
                raise RuntimeError('管理服务返回了错误的核心 ID')
        deadline = time.monotonic() + timeout
        while item.get('state') == 'starting' and time.monotonic() < deadline:
            time.sleep(.2)
            item = _listing(root, active).get(core_id, {})
        failed = item.get('state') != 'running'
        url += f'?core={core_id}#overview'
    if browser:
        webbrowser.open(url, new=2)
    if failed:
        raise RuntimeError('核心未能进入运行状态，请在管理界面检查')
    return url


def launch_console(root, core_id=None, *, port=8765, config=None, browser=True, timeout=90, log_level='INFO'):
    """Start or reuse the management service and keep its logs in this console."""
    root = Path(root).resolve()
    if not root.is_dir() or not 0 < port < 65536:
        raise ValueError('工作区路径或端口无效')
    if core_id is not None:
        _validate_id(core_id)
    config = Path(config).resolve() if config is not None else None
    active = service_port(root, config)
    if active is not None:
        url = launch(root, core_id, port=port, config=config, browser=browser, timeout=timeout)
        print('[BandoriBotV2] 管理服务已在运行，日志显示在原服务窗口。', flush=True)
        print(url, flush=True)
        return url
    from core.http import run_service

    def ready(actual_port):
        url = f'http://127.0.0.1:{actual_port}/'
        if core_id is not None:
            url += f'?core={core_id}#overview'
        print(url, flush=True)
        print('[BandoriBotV2] 日志已输出到当前窗口，按 Ctrl+C 可停止管理服务。', flush=True)
        if browser:
            try:
                webbrowser.open(url, new=2)
            except webbrowser.Error:
                pass

    try:
        run_service(root, port, config, log_level=log_level, initial_core=core_id, on_ready=ready)
    except WorkspaceBusy:
        # Another launcher claimed the workspace after the check above.
        url = launch(root, core_id, port=port, config=config, browser=browser, timeout=timeout)
        print('[BandoriBotV2] 管理服务已在运行，日志显示在原服务窗口。', flush=True)
        print(url, flush=True)
        return url
    url = f'http://127.0.0.1:{port}/'
    if core_id is not None:
        url += f'?core={core_id}#overview'
    return url


def main(argv=None):
    parser = argparse.ArgumentParser(description='启动或复用 BandoriBotV2 管理服务')
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--core-id')
    parser.add_argument('--first-run', action='store_true')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--console', action='store_true', help='在当前窗口运行管理服务并输出日志')
    args = parser.parse_args(argv)
    try:
        if args.first_run and args.core_id is None:
            config = args.config or args.root / 'config.yaml'
            if not config.exists() and not (args.root / 'data' / 'chatbot.sqlite3').exists():
                args.core_id = 'default'
        if args.console:
            url = launch_console(args.root, args.core_id, port=args.port, config=args.config,
                                 browser=not args.no_browser)
        else:
            url = launch(args.root, args.core_id, port=args.port, config=args.config,
                         browser=not args.no_browser)
            print(url)
        return 0
    except (OSError, HTTPException, webbrowser.Error):
        print('无法连接管理服务或打开浏览器，请检查工作区和端口。', file=sys.stderr)
        return 1
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
