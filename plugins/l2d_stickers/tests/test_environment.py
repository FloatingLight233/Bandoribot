import json
import threading

from plugins.l2d_stickers import environment as env


READY = dict(playwright='1.66', pillow='13', chromium='130')


def test_simultaneous_hosts_install_once(tmp_path, monkeypatch):
    monkeypatch.setattr(env, 'WORK', tmp_path)
    monkeypatch.delenv('L2D_CHROMIUM', raising=False)
    manager = env.Environment()
    checking, release = threading.Event(), threading.Event()
    commands = []
    states = iter([dict(READY, playwright='缺失', chromium='待检测'),
                   dict(READY, chromium='缺失'), READY, READY])

    def run(args, timeout):
        commands.append(args[0])
        if args[0] == env.__name__:
            checking.set()
            assert release.wait(5)
            return json.dumps(next(states))

    monkeypatch.setattr(env, 'run', run)
    manager.start('core1')
    assert checking.wait(5)
    manager.start('core2')
    manager.stop('core1')
    assert manager.status()['phase'] == 'running'
    assert manager.status()['enabled']
    with env.install_lock() as acquired:
        assert not acquired
    release.set()
    manager.thread.join(5)
    assert manager.status()['phase'] == 'ready'
    manager.start('core3')
    manager.thread.join(5)
    assert commands == [env.__name__, 'pip', env.__name__, 'playwright', env.__name__, env.__name__]
    assert manager.status()['progress'] == 100


def test_disabled_check_failure_and_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(env, 'WORK', tmp_path)
    monkeypatch.delenv('L2D_CHROMIUM', raising=False)
    manager = env.Environment()
    attempts = []

    def run(args, timeout):
        if args[0] == env.__name__:
            return json.dumps(READY if len(attempts) == 2 else dict(READY, chromium='缺失'))
        attempts.append(args)
        if len(attempts) == 1:
            raise RuntimeError('offline')

    monkeypatch.setattr(env, 'run', run)
    manager.start()
    manager.thread.join(5)
    assert not attempts
    manager.start('core')
    manager.thread.join(5)
    assert manager.status()['phase'] == 'failed'
    manager.start()
    manager.thread.join(5)
    assert manager.status()['phase'] == 'ready'
    assert attempts == [['playwright', 'install', 'chromium', '--only-shell']] * 2
