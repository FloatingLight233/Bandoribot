"""Shared Live2D runtime setup. No dependency imports on the bot's event loop."""
import json
import errno
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / 'data/l2d_stickers'
PACKAGES = Path(__file__).with_name('requirements.txt')
LOG = logging.getLogger(__name__)


def launch(playwright):
    override = os.getenv('L2D_CHROMIUM')
    options = {'args': ['--enable-unsafe-swiftshader']}
    if override:
        return playwright.chromium.launch(executable_path=override, **options)
    try:
        return playwright.chromium.launch(**options)
    except Exception as error:
        # A full Windows Chromium may already be available from a prior install.
        if os.name != 'nt' or 'Executable doesn' not in str(error):
            raise
        browsers = Path(playwright.chromium.executable_path).parents[2]
        for exe in sorted(browsers.glob('chromium-*/chrome-win*/chrome.exe'), reverse=True):
            try:
                return playwright.chromium.launch(executable_path=str(exe), **options)
            except Exception:
                continue
        raise


def probe():
    from importlib.metadata import version
    result = {'pillow': '缺失或版本不符', 'playwright': '缺失或版本不符', 'chromium': '待检测'}
    try:
        from PIL import Image
        if int(version('Pillow').split('.')[0]) >= 10:
            result['pillow'] = version('Pillow')
    except (ImportError, OSError):
        pass
    try:
        from playwright.sync_api import sync_playwright, Error
        v = version('playwright')
        if not (1, 50) <= tuple(map(int, v.split('.')[:2])) < (2, 0):
            return result
        result['playwright'] = v
    except (ImportError, OSError):
        return result
    with sync_playwright() as pw:
        try:
            browser = launch(pw)
        except Error as exc:
            result['chromium'] = '缺失' if 'Executable doesn' in str(exc) else '启动失败'
            return result
        try:
            gl = browser.new_page().evaluate("!!document.createElement('canvas').getContext('webgl')")
            result['chromium'] = browser.version if gl else 'WebGL 不可用'
        finally:
            browser.close()
    return result


@contextmanager
def install_lock():
    # The OS releases the lock even if a bot process exits unexpectedly.
    with (WORK / 'environment.lock').open('a+b') as stream:
        try:
            if os.name == 'nt':
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            yield False
            return
        yield True


def run(args, timeout):
    with tempfile.TemporaryDirectory(dir=WORK, ignore_cleanup_errors=True) as temp:
        result = subprocess.run(
            [sys.executable, '-m', *args], cwd=ROOT, stdin=subprocess.DEVNULL,
            capture_output=True, encoding='utf-8', errors='replace', timeout=timeout,
            env=dict(os.environ, TEMP=temp, TMP=temp, TMPDIR=temp, PYTHONUTF8='1'),
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError(f'{args[0]} 退出码 {result.returncode}')
    return result.stdout


class Environment:
    def __init__(self):
        self.lock = threading.RLock()
        self.users = set()
        self.state = dict(phase='idle', message='尚未检测', progress=0)

    def status(self):
        with self.lock:
            return dict(self.state, enabled=bool(self.users))

    def update(self, **changes):
        with self.lock:
            self.state.update(changes)

    def start(self, owner=None):
        with self.lock:
            if owner is not None:
                self.users.add(owner)
            if self.state['phase'] == 'running':
                return
            self.state = dict(phase='running', message='等待运行环境检测', progress=0)
            self.thread = threading.Thread(target=self.worker, name='l2d-setup', daemon=True)
            self.thread.start()

    def stop(self, owner):
        with self.lock:
            self.users.discard(owner)

    def worker(self):
        try:
            WORK.mkdir(parents=True, exist_ok=True)
            for _ in range(720):
                with install_lock() as acquired:
                    if acquired:
                        self.setup()
                        return
                self.update(message='等待其他进程完成安装')
                time.sleep(1)
            raise TimeoutError('等待安装锁超时')
        except Exception as exc:
            LOG.exception('Live2D 运行环境准备失败')
            self.update(phase='failed', message=f"{self.status()['message']}失败（{exc}），请检查网络和写入权限后重试")

    def check(self):
        info = json.loads(run(['plugins.l2d_stickers.environment'], 50))
        self.update(**info)
        return info

    def setup(self):
        self.update(progress=10, message='检测 Pillow、Playwright 和 Chromium')
        info = self.check()
        with self.lock:
            if not self.users:
                self.finish(info)
                return
        if any(info[k].startswith('缺失') for k in ('pillow', 'playwright')):
            self.update(progress=30, message='安装 Python 依赖')
            run(['pip', 'install', '--disable-pip-version-check', '--no-input', '-r', str(PACKAGES)], 240)
            self.update(progress=50, message='复查依赖和浏览器')
            info = self.check()
        if self.status()['enabled'] and info['chromium'] == '缺失' and not os.getenv('L2D_CHROMIUM'):
            self.update(progress=65, message='下载并安装 Chromium')
            run(['playwright', 'install', 'chromium', '--only-shell'], 300)
            self.update(progress=90, message='验证 Chromium 和 WebGL')
            info = self.check()
        self.finish(info)

    def finish(self, info):
        if all(value[:1].isdigit() for value in info.values()):
            self.update(phase='ready', message='运行环境已就绪', progress=100)
        else:
            message = '请启用插件以自动安装缺失组件' if not self.users else '请检查组件状态后重试'
            if os.getenv('L2D_CHROMIUM') and not info['chromium'][:1].isdigit():
                message = '请检查 L2D_CHROMIUM 指定的浏览器路径和 WebGL 支持'
            self.update(phase='failed', message=message)


shared = Environment()

if __name__ == '__main__':
    print(json.dumps(probe()))
