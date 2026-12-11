import asyncio
import base64
import importlib.util
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from core.http import create_app
from core.contracts import ConversationKey
from core.plugins import PluginManager

spec = importlib.util.spec_from_file_location('voice_test_host', Path(__file__).parents[1] / 'plugins/asr/host.py')
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


@pytest.fixture
def service(app):
    app.config.values['plugins']['asr'] = {'enabled': True, 'config': {'target': 'private:voice'}}
    s = host.Service(app)
    s.active = True
    s._decode_audio = lambda audio: audio  # Model unit tests isolate device behavior from codecs.
    return s


def test_optional_plugin_and_pause_leases(app, service):
    app.plugins.reload({'asr': {'enabled': True, 'config': {}}})
    assert 'expression:asr' in app.plugins.capabilities
    a = service.pause('luvpet', 'audio')
    b = service.pause('live2dviewerex', 'audio')
    service.capture_mode = 'manual'
    assert service.resume(a)['paused']
    assert service.capture_mode == 'manual'
    assert not service.resume(a)['released']
    service.capture_mode = ''
    assert not service.resume(b)['paused']
    assert service.capture_mode == ''  # release never starts capture


async def test_remote_only_returns_text_and_cancel_does_not_unlock_model(service, monkeypatch):
    service.dependencies = lambda: {'faster_whisper': True, 'sounddevice': True}
    entered, finish = threading.Event(), threading.Event()
    calls = []
    def recognize(audio, language):
        calls.append(audio)
        entered.set()
        finish.wait(5)
        return '你好'
    monkeypatch.setattr(service, '_recognize', recognize)
    first = asyncio.create_task(service.transcribe(b'first'))
    await asyncio.to_thread(entered.wait, 2)
    first.cancel()
    second = asyncio.create_task(service.transcribe(b'second', request_id='qq1'))
    await asyncio.sleep(.03)
    assert calls == [b'first']
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    result = await second
    assert result['text'] == '你好' and result['request_id'] == 'qq1'
    assert service.app.store.conversations() == []


@pytest.mark.parametrize('file_path', [False, True])
def test_cpu_only_model_loading_and_reuse(service, tmp_path, monkeypatch, file_path):
    (tmp_path / 'model.bin').write_bytes(b'model')
    service.app.config.values['plugins']['asr']['config']['model_path'] = str(tmp_path / 'model.bin' if file_path else tmp_path)
    loads = []
    class Model:
        def __init__(self, path, device, compute_type, **kwargs):
            loads.append((device, compute_type))
            self.device = device
        def transcribe(self, *args, **kwargs):
            assert self.device == 'cpu'
            def segments():
                yield SimpleNamespace(text='识别结果')
            return segments(), None
    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=Model))
    assert service._recognize(b'audio', 'zh') == '识别结果'
    assert loads == [('cpu', 'int8')] and service.device == 'cpu'
    assert not service.fallback
    assert service._recognize(b'audio', 'zh') == '识别结果'
    assert loads == [('cpu', 'int8')]  # the resident model is reused


def test_model_path_quotes_and_relative_root(service, tmp_path):
    config = service.app.config.values['plugins']['asr']['config']
    config['model_path'] = '"' + str(tmp_path / 'model.bin') + '"'
    assert service.resolved_model_dir() == tmp_path.resolve()
    config['model_path'] = 'data/faster_whisper/models/small/model.bin'
    assert service.resolved_model_dir() == (service.app.root / 'data/faster_whisper/models/small').resolve()


def test_model_errors_propagate_without_device_switch(service, tmp_path, monkeypatch):
    (tmp_path / 'model.bin').write_bytes(b'model')
    service.app.config.values['plugins']['asr']['config']['model_path'] = str(tmp_path)
    calls = []
    def broken(*args, **kwargs):
        calls.append((kwargs.get('device'), kwargs.get('compute_type')))
        raise ValueError('invalid model format')
    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=broken))
    with pytest.raises(ValueError, match='invalid model'):
        service._recognize(b'audio', 'zh')
    assert calls == [('cpu', 'int8')]


async def test_target_submission_and_changed_target_drops_late_text(service):
    submitted = []
    async def handle(raw, **kw):
        submitted.append(raw)
        return SimpleNamespace(turn_id='voice-turn', outcome='ok')
    service.app.kernel.handle = handle
    target = service.target()
    await service.submit_text('你好', target)
    assert len(submitted) == 1 and submitted[0].channel == 'web'
    service.app.config.values['plugins']['asr']['config']['target'] = 'group:other'
    await service.submit_text('晚到', target)
    assert len(submitted) == 1


async def test_manual_capture_ignores_external_pause(service, monkeypatch):
    service.dependencies = lambda: {'faster_whisper': True, 'sounddevice': True}
    service.pause('luvpet', 'playing')
    recorded = []
    class Stream:
        def __init__(self, **kwargs):
            self.callback = kwargs['callback']
            self.active = True
        def start(self):
            self.callback(b'\x10\x10' * 480, 480, None, False)
        def close(self):
            self.active = False
    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(RawInputStream=Stream))
    monkeypatch.setattr(service, '_dispatch', lambda audio, *args: recorded.append(audio))
    await service.start_capture('manual', 'browser')
    await asyncio.sleep(.06)
    await service.stop_capture('browser', submit=True)
    assert recorded and recorded[0].startswith(b'RIFF')
    assert service.tokens and not service.capture_mode


async def test_continuous_capture_drops_playback_audio(service, monkeypatch):
    service.dependencies = lambda: {'faster_whisper': True, 'sounddevice': True}
    service.pause('luvpet', 'playing')
    recorded = []
    class Stream:
        def __init__(self, **kwargs):
            self.callback = kwargs['callback']
            self.active = True
        def start(self):
            self.callback(b'\x70\x70' * 480, 480, None, False)
        def close(self):
            self.active = False
    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(RawInputStream=Stream))
    monkeypatch.setattr(service, '_dispatch', lambda audio, *args: recorded.append(audio))
    await service.start_capture('continuous', 'browser')
    await asyncio.sleep(.06)
    await service.stop_capture('browser')
    assert not recorded


async def test_http_editor_remote_validation_and_disabled_setup(app):
    client = TestClient(TestServer(create_app(app)))
    await client.start_server()
    try:
        async def request(operation, **kwargs):
            return await (await client.post('/api/v1/plugins/asr/editor', json={'operation': operation, **kwargs})).json()
        assert not (await request('status'))['active']
        result = await request('transcribe', audio_base64='%%%')
        assert result['code'] == 'invalid_audio'
        result = await request('transcribe', audio_base64=base64.b64encode(b'audio').decode())
        assert result['code'] == 'disabled'
        assert (await client.get('/api/v1/plugins/asr/assets/web/ui.js')).status == 200
    finally:
        await client.close()


async def test_install_failure_and_duplicate_jobs(service, monkeypatch):
    completed = asyncio.Event()
    calls = []
    class Process:
        async def wait(self):
            await completed.wait()
            return 1
    async def process(*args, **kwargs):
        calls.append(args)
        return Process()
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', process)
    service.begin_job('install')
    with pytest.raises(host.VoiceError, match='正在进行'):
        service.begin_job('download')
    completed.set()
    await service.job_task
    assert service.job['state'] == 'failed'
    assert calls[0][0] == sys.executable and '-r' in calls[0]


async def test_download_stays_under_data(service, monkeypatch):
    calls = []
    service.dependencies = lambda: {'faster_whisper': True}
    def download(model, **kw):
        calls.append((model, kw))
    monkeypatch.setitem(sys.modules, 'faster_whisper.utils', SimpleNamespace(download_model=download))
    service.begin_job('download')
    await service.job_task
    assert service.job['state'] == 'done'
    assert Path(calls[0][1]['output_dir']).is_relative_to(service.app.root / 'data')
    assert Path(calls[0][1]['cache_dir']).is_relative_to(service.app.root / 'data')


async def test_late_delivery_dropped_after_stop(service):
    started, release = asyncio.Event(), asyncio.Event()
    messages = []
    async def transcribe(audio):
        started.set()
        await release.wait()
        return {'text': 'late'}
    async def submit(*args):
        messages.append(args)
    service.transcribe, service.submit_text = transcribe, submit
    task = asyncio.create_task(service._deliver(b'audio', service.target(), service.input_generation))
    await started.wait()
    await service.stop_capture()
    release.set()
    await task
    assert not messages


async def test_runtime_chat_target_overrides_config_without_saving(service):
    service.dependencies = lambda: {'faster_whisper': True, 'sounddevice': True}
    captured = []
    async def capture(mode, target, owner):
        captured.append(target.key)
    service._capture = capture
    key = ConversationKey('default', 'web', 'private', 'private:opened-chat').key
    await service.start_capture('continuous', 'browser', target_key=key)
    await service.capture_task
    assert service.target().key == key and captured == [key]
    assert service.cfg('target') == 'private:voice'


@pytest.mark.parametrize('mode', ['manual', 'continuous'])
async def test_capture_test_needs_no_target_and_never_submits_chat(service, mode):
    service.app.config.values['plugins']['asr']['config']['target'] = ''
    service.dependencies = lambda: {'faster_whisper': True, 'sounddevice': True}
    captured = []
    async def capture(mode, target, owner):
        captured.append((mode, target))
    service._capture = capture
    await service.start_capture(mode, 'test-browser', test=True)
    await service.capture_task
    assert captured == [(mode, None)]
    async def transcribe(audio):
        return {'text': '测试成功', 'status': 'ok'}
    async def forbidden(*args):
        pytest.fail('Test audio must never enter a chat')
    service.transcribe, service.submit_text = transcribe, forbidden
    await service._deliver(b'audio', None, service.input_generation)
    assert service.status()['test_results'][-1]['text'] == '测试成功'


@pytest.mark.parametrize('plugin', ['luvpet', 'live2dviewerex'])
async def test_pet_delivery_pauses_before_send_and_keeps_token_until_real_end(plugin, tmp_path, monkeypatch):
    import aiohttp
    path = Path(__file__).parents[1] / 'plugins' / plugin / 'plugin.py'
    spec = importlib.util.spec_from_file_location('voice_pet_' + plugin, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    audio = tmp_path / 'reply.wav'
    import wave
    with wave.open(str(audio), 'wb') as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000); wav.writeframes(bytes(3200))
    events = []
    class Voice:
        async def pause(self, owner, reason):
            events.append(('pause', owner))
            return 'playback-token'
        async def resume(self, token):
            pytest.fail('Command send/ACK is not playback completion')
    class Provider:
        settings = SimpleNamespace(audio_dir=tmp_path)
        async def wait_audio(self, tid, timeout):
            return {'turn_id': tid, 'text': 'hello', 'core_conversation_key': 'c', 'absolute_file': str(audio)}
        def release_audio(self, record):
            events.append(('release_file', None))
    class Socket:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def send_json(self, value):
            self.last = value['msgId']
            events.append(('send', value['msg']))
        async def receive_json(self): return {'msgId': self.last}
    class Session(Socket):
        def ws_connect(self, *args, **kwargs): return Socket()
    monkeypatch.setattr(aiohttp, 'ClientSession', Session)
    bridge = module.Bridge(SimpleNamespace(get_plugin_config=lambda k, d=None: True if k in ('send_audio', 'use_asr') else d))
    frame = SimpleNamespace(turn_id='t', conversation=SimpleNamespace(key='c'),
        accepted=SimpleNamespace(emotion='happy', actions=()), plan=SimpleNamespace(parts=[SimpleNamespace(text='hello')]),
        state={'capabilities': {'expression:gsv_audio': lambda: Provider(), 'expression:asr': lambda: Voice()}})
    await bridge.deliver(frame)
    assert events[0] == ('pause', plugin)
    assert ('send', 13500) in events
    for task in getattr(bridge, 'playback_tasks', ()):
        task.cancel()
    await asyncio.gather(*getattr(bridge, 'playback_tasks', ()), return_exceptions=True)
