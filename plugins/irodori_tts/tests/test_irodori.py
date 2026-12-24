import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace as NS
import wave

import pytest
from core.contracts import (RawInput, Frame, LLMResponse, PromptPacket, AcceptedOutput,
                            DeliveryPlan, DeliveryPart)
from core.plugins import PluginManager
from plugins.irodori_tts import host, plugin

ROOT = Path(__file__).resolve().parents[2]


def setup(config, workspace=None, core='A', qq=False):
    manager = PluginManager(ROOT)
    settings = {'irodori_tts': {'enabled': True, 'config': {'allow_all_private': True, **config}}}
    if qq:
        settings['napcatqq'] = {'enabled': True}
    manager.reload(settings)
    app = NS(plugins=manager, workspace=workspace, core_id=core)
    return host.Host(app)


async def deliver(h, turn_id, response, persona='P'):
    f = Frame('trace', turn_id, 'test', persona_name=persona)
    raw = RawInput('web', 'id', 'private', '1', '1', 'hi')
    hooks = {(k.stage, k.phase): k.fn for k in h.app.plugins.hooks if k.plugin_id == 'irodori_tts'}
    await hooks['ingress', 'pre'](raw, f)
    packet = await hooks['prompt.compile', 'post'](PromptPacket('sys', (), (), ''), f)
    protocol = h.app.plugins.capabilities.get('core:reply')
    if protocol:
        packet = protocol().prepare(packet, f)
        response = protocol().extract(response, f)
    response = await hooks['llm.invoke', 'post'](response, f)
    await hooks['delivery', 'pre'](AcceptedOutput(response.text, emotion='happy'), f)
    await hooks['delivery', 'post'](DeliveryPlan((DeliveryPart(response.text, 'web'),)), f)
    return packet, response


@pytest.mark.parametrize('text', ['', None, '你好', 'hello', '你好。こんにちは', '你好吗こんにちは', '日本語', '한글です'])
def test_gate(text):
    with pytest.raises(ValueError):
        plugin.japanese(text)


@pytest.mark.parametrize('qq', [False, True])
def test_translation(tmp_path, monkeypatch, qq):
    monkeypatch.setattr(host, 'DATA', tmp_path)

    async def run():
        h = setup(dict(follow=True, translation_terms='薇欧拉翻译为ヴィオラ，小薇翻译为ヴィー', profiles={'P': {}, '默认': {}}), qq=qq)
        await h.start()
        async def synth(p, text, style):
            assert text == 'こんにちは。' and style == '優しく'
            return b'audio'
        h.synthesize = synth
        try:
            raw = '{"reply":"你好","irodori_ja":"こんにちは。","irodori_style":"優しく"}'
            packet, reply = await deliver(h, 't', LLMResponse(raw, usage_id='uid'))
            assert 'ヴィー' not in packet.system and '逐字保留' in packet.system
            assert 'irodori_ja' in packet.system and reply.text == '你好' and reply.usage_id == 'uid'
            record = await h.voice.wait_audio('t')
            assert record['voice_profile'] == 'P' and record['text'] == '你好'
            assert record['core_conversation_key'] == '["default","web","private","private:1",null]'
            assert Path(record['absolute_file']).read_bytes() == b'audio'
            await deliver(h, 'bad', LLMResponse('{"reply":"你好","irodori_style":"優しく"}'))
            assert await h.voice.wait_audio('bad') is None
        finally:
            await h.stop()
    asyncio.run(run())


def test_router(tmp_path, monkeypatch):
    monkeypatch.setattr(host, 'DATA', tmp_path)

    async def run():
        h = setup(dict(profiles={'默认': {'emotion': '后判断'}}, translation='后翻译', translate_model='main', translation_terms='小薇翻译为ヴィー'))
        calls = []
        async def invoke(packet, ctx, **kwargs):
            assert 'ヴィー' not in packet.system
            calls.append((kwargs['purpose'], kwargs['role']))
            return LLMResponse(json.dumps({'value': 'こんにちは' if len(calls)==1 else '楽しそうに'}))
        async def synth(p, text, style):
            assert (text, style) == ('こんにちは', '楽しそうに')
            return b'ok'
        h.app.services = NS(invoke=invoke)
        h.app.config = NS(snapshot=lambda: None)
        h.synthesize = synth
        await h.start()
        try:
            packet, _ = await deliver(h, 'a', LLMResponse('你好'))
            assert not packet.generation_params
            assert await h.voice.wait_audio('a')
            assert calls == [('translate', 'main'), ('emotion', 'auxiliary')]
        finally:
            await h.stop()
    asyncio.run(run())


def test_cores(tmp_path, monkeypatch):
    monkeypatch.setattr(host, 'DATA', tmp_path)
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as f:
        f.setparams((1, 2, 16000, 0, 'NONE', ''))
        f.writeframes(b'\0\0')
    calls = []
    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, json):
            calls.append(json)
            await asyncio.sleep(.02)
            calls.append('end')
            return host.httpx.Response(200, content=buf.getvalue())
    async def ensure(*args): pass
    monkeypatch.setattr(host.httpx, 'AsyncClient', Client)
    monkeypatch.setattr(host.Service, 'ensure', ensure)

    async def run():
        workspace = NS(resources={})
        hosts = []
        for i, p in enumerate([dict(base='.', lora='.', emotion='情绪标签'),
                               dict(weights='合并', merged='.', voice='ref_voice', reference='.', emotion='自定义')]):
            h = setup(dict(root=str(tmp_path), codec_path='.', translation_enabled=False,
                           profiles={'默认': p}), workspace, str(i))
            await h.start()
            hosts.append(h)
        try:
            await asyncio.gather(*(deliver(h, 'same', LLMResponse('こんにちは')) for h in hosts))
            a, b = await asyncio.gather(*(h.voice.wait_audio('same') for h in hosts))
            assert a['absolute_file'] != b['absolute_file']
            assert a['style_caption'] == '嬉しそうに' and b['style_caption'] == '穏やかに話す'
            first, end, second, last = calls
            assert end == last == 'end'
            assert first['use_lora'] and 'voice_caption' in first
            assert not second['use_lora'] and 'lora_path' not in second and 'reference_wav' in second
            assert not hosts[0].service.pending
        finally:
            for h in hosts:
                await h.stop()
    asyncio.run(run())


def test_rsvk_provider():
    h = setup({'engine': 'RSVK'})
    assert 'expression:irodori_audio' in h.app.plugins.capabilities


@pytest.mark.parametrize('qq', [True, False])
async def test_full_turn(tmp_path, qq, monkeypatch):
    monkeypatch.setattr(host, 'DATA', tmp_path)
    import shutil
    from core.bootstrap import Application
    from core.config.workspace import _manifest_scopes
    for name in ['irodori_tts', 'gptsovits_voice', 'napcatqq']:
        shutil.copytree(ROOT / name, tmp_path / 'plugins' / name,
                        ignore=shutil.ignore_patterns('tests', '__pycache__', '.runtime', 'pip-*', 'tmp*'))
    shutil.copytree(ROOT.parent / 'personas', tmp_path / 'personas')
    assert _manifest_scopes(tmp_path)['irodori_tts']['default'] == 'shared'
    app = Application(tmp_path)
    settings = {'irodori_tts': {'enabled': True, 'config': {'conversation_whitelist':'web:1'}},
                'napcatqq': {'enabled': qq},
                'gptsovits_voice': {'enabled': True, 'config': {'auto_start_gsv': False}}}
    app.config.values['plugins'] = settings
    app.plugins.reload(settings)
    h = host.Host(app)
    await h.start()
    calls = []
    async def synth(profile, text, style):
        calls.append((text, style))
        return b'audio'
    h.synthesize = synth
    class Router:
        async def generate(self, packet, ctx, **kwargs):
            assert 'irodori_ja' in packet.system and 'irodori_style' in packet.system
            return LLMResponse('{"reply":"你好","irodori_ja":"こんにちは","irodori_style":"明るく"}', model='test')
    app.defaults.router = app.agent.router = Router()
    try:
        result = await app.kernel.handle(RawInput('web', 'm1', 'private', '1', '1', 'hello'))
        assert result.outcome == 'ok', result
        assert result.committed.accepted.text == '你好'
        record = await h.voice.wait_audio(result.turn_id)
        assert record['text'] == '你好'
        assert calls == [('こんにちは', '明るく')]
        assert not app.plugins.capabilities['expression:gsv_audio']()._audio_jobs
    finally:
        await h.stop()
        app.close()


async def test_environment_shared_across_cores(tmp_path, monkeypatch):
    workspace = NS()
    calls = []
    proc = NS(returncode=None, poll=lambda: proc.returncode)
    def launch(args, **kwargs):
        assert Path(kwargs['env']['PIP_CACHE_DIR']) == tmp_path / 'pip-cache'
        assert (tmp_path / 'pip-cache').is_dir()
        calls.append(args)
        return proc
    monkeypatch.setattr(host, 'DATA', tmp_path)
    monkeypatch.setattr(host.sys, 'prefix', str(tmp_path))
    monkeypatch.setattr(host.subprocess, 'Popen', launch)
    editor = host.create_editor(NS(workspace=workspace))
    assert not (await editor('status', {}))['running']
    for _ in range(2):
        assert (await host.create_editor(NS(workspace=workspace))('install', {'device':'cpu'}))['running']
    assert len(calls) == 1 and calls[0][0] == host.sys.executable and calls[0][-1] == 'cpu'
    proc.returncode = 1
    assert '失败' in (await editor('status', {}))['message']
    with pytest.raises(ValueError):
        await editor('install', {'device': '--help'})


def test_install_plan(monkeypatch, tmp_path):
    from plugins.irodori_tts import install
    monkeypatch.setattr(install, 'CODEC', tmp_path)
    commands = []
    monkeypatch.setattr(install, 'version', lambda name: '')
    monkeypatch.setattr(install.subprocess, 'run', lambda args, **opts: commands.append(args))
    install.provision('cuda')
    assert all(args[0] == host.sys.executable for args in commands)
    assert 'torch==2.10.0+cu128' in commands[0]
    assert commands[0][commands[0].index('--progress-bar')+1] == 'raw'
    assert '--no-deps' in commands[2] and any('dacvae @' in arg for arg in commands[2])
    assert 'cuda.synchronize' in commands[-1][-1]
    monkeypatch.setattr(install, 'version', lambda name: '2.10.0+cu128')
    commands.clear()
    install.provision('cpu')
    assert len(commands) == 3 and not any('cu128' in arg for arg in commands[0])


def test_lora_file_or_folder(tmp_path):
    adapter = tmp_path / 'adapter_model.safetensors'
    adapter.touch()
    for path in (adapter, tmp_path):
        body = host.payload(dict(device='cpu', model_precision='fp32', codec_precision='fp32',
                           fast_load=False, cuda_graph=False, num_steps=10, seed=42, codec_path='.'),
                           dict(weights='LoRA', lora=str(path), base='.', voice='voice_caption', caption='声'),
                           tmp_path, 'おはよう', '明るく')
        assert body['lora_path'] == str(tmp_path)


async def test_napcat_voice_turn(tmp_path, monkeypatch):
    import shutil
    from core.bootstrap import Application
    from plugins.napcatqq.host import NapCat
    monkeypatch.setattr(host, 'DATA', tmp_path)
    for name in ['irodori_tts', 'napcatqq']:
        shutil.copytree(ROOT / name, tmp_path / 'plugins' / name,
                        ignore=shutil.ignore_patterns('tests', '__pycache__', '.runtime', 'pip-*', 'tmp*'))
    shutil.copytree(ROOT.parent / 'personas', tmp_path / 'personas')
    app = Application(tmp_path)
    settings = {'irodori_tts': {'enabled': True, 'config': {'conversation_whitelist': 'napcatqq:group:456\nnapcatqq:group:123'}},
                'napcatqq': {'enabled': True, 'config': {'groups': '123', 'send_gsv_audio': True}}}
    app.config.values['plugins'] = settings
    app.plugins.reload(settings)
    h = host.Host(app)
    await h.start()
    bot = NapCat(app)
    app.plugins.capabilities['channel:napcatqq']().adapter = bot
    messages = []
    async def call(action, params):
        assert action == 'send_group_msg' and params['group_id'] == 123
        messages.append(params['message'])
        return {'message_id':str(len(messages))}
    bot.call = call
    async def synth(profile, text, style):
        assert text == 'こんにちは'
        return b'RIFF'
    h.synthesize = synth
    class Router:
        async def generate(self, packet, ctx, **kwargs):
            return LLMResponse('{"reply":"你好","irodori_ja":"こんにちは","irodori_style":"明るく"}', model='test')
    app.defaults.router = app.agent.router = Router()
    try:
        raw = bot.decode(dict(post_type='message', self_id=99, user_id=42, group_id=123,
                              message_id='m1', message=[{'type':'at','data':{'qq':'99'}},
                                                        {'type':'text','data':{'text':'hello'}}]))
        result = await app.kernel.handle(raw)
        assert result.outcome == 'ok'
        await asyncio.gather(*bot.audio_tasks)
        assert len(messages) == 2
        assert messages[0][-1]['data']['text'] == '你好'
        assert messages[1][-1] == {'type':'record','data':{'file':'base64://UklGRg=='}}
    finally:
        await bot.stop_audio()
        await h.stop()
        app.close()


async def test_old_port_avoids_management_listener():
    h = setup(dict(port=8765, cleanup=False), NS(resources={}, management_port=8765))
    await h.start()
    try:
        assert h.cfg['port'] == 18765
        assert h.voice.cfg['port'] == 8765
    finally:
        await h.stop()


def test_progress_phases_and_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(host, 'DATA', tmp_path)
    monkeypatch.setattr(host, 'HERE', tmp_path)
    log = tmp_path / 'install.log'
    first = 'IRODORI_STAGE torch\nDownloading torch-2.10.0%2Bcu128.whl (2.0 MB)\n'
    log.write_text(first, 'utf8')
    wheel = tmp_path / 'pip-unpack-test' / 'torch-2.10.0+cu128.whl'
    wheel.parent.mkdir()
    wheel.write_bytes(b'partial')
    assert host.install_progress()['downloaded'] == 7
    with log.open('a', encoding='utf8') as f:
        def append(line):
            f.write(line + '\n')
            f.flush()
            return host.install_progress()
        assert append('Progress 500000 of 2000000') == dict(
            running=True, message='PyTorch · 下载 torch', downloaded=500000, total=2000000)
        assert 'downloaded' not in append('Downloading https://private.example/a.zip?secret=x')
        assert append('Progress 123 of 0') == dict(
            running=True, message='PyTorch · 下载 a.zip', downloaded=123, total=0)
        assert 'downloaded' not in append('Installing collected packages: torch')
        assert append('IRODORI_STAGE verify')['message'] == '验证环境'


@pytest.mark.parametrize('text', ['今日はhello', '「cbz」ってなに？', 'Live2Dが好き！', 'ＡＢＣです'])
def test_mixed_japanese(text):
    assert plugin.japanese(text) == text


@pytest.mark.parametrize('qq', [False, True])
async def test_voice_example_and_single_recovery(tmp_path, monkeypatch, qq):
    monkeypatch.setattr(host, 'DATA', tmp_path)
    h = setup({}, qq=qq)
    requests = []
    async def invoke(packet, ctx, **kwargs):
        requests.append((kwargs['purpose'], 'irodori_style' in packet.system))
        return LLMResponse('{"value":"こんにちは！","irodori_style":"明るく"}')
    h.app.config = NS(snapshot=lambda: {})
    h.app.services = NS(invoke=invoke)
    async def synth(profile, text, style):
        assert text == 'こんにちは！'
        return b'audio'
    h.synthesize = synth
    await h.start()
    try:
        packet, _ = await deliver(h, 'plain', LLMResponse('你好！'))
        assert '"irodori_ja":"こんにちは！"' in packet.system
        assert '"irodori_style":"明るく、親しみを込めて"' in packet.system
        assert (await h.voice.wait_audio('plain'))['style_caption'] == '明るく'
        await deliver(h, 'partial', LLMResponse('{"reply":"你好！","irodori_style":"優しく"}'))
        assert (await h.voice.wait_audio('partial'))['style_caption'] == '優しく'
        assert requests == [('translate', True), ('translate', False)]
    finally:
        await h.stop()


async def test_fallback_and_latin(tmp_path, monkeypatch):
    monkeypatch.setattr(host, 'DATA', tmp_path)
    h = setup({})
    calls = []
    async def ask(purpose, instruction, meta):
        calls.append(purpose)
        return 'こんにちは'
    async def synth(p, text, style):
        assert style == '嬉しそうに'
        return b'audio'
    h.ask, h.synthesize = ask, synth
    await h.start()
    try:
        await deliver(h, 'plain', LLMResponse('你好'))
        assert (await h.voice.wait_audio('plain'))['translation_fallback']
        await deliver(h, 'latin', LLMResponse(json.dumps(dict(reply='你好', irodori_ja='cbzさん、こんにちは', irodori_style='开心'))))
        assert (await h.voice.wait_audio('latin'))['voice_text'] == 'cbzさん、こんにちは'
        assert calls == ['translate']
    finally:
        await h.stop()


async def test_private_terms():
    from core.sdk.voice_terms import VoiceTerms
    terms = VoiceTerms('小薇，薇姐翻译为viola\n祥子翻译为さきこ ，小祥翻译为さき\n初华翻译为ういか')
    original = '小薇、薇姐、祥子、小祥、初华'
    expected = 'viola、viola、さきこ、さき、ういか'
    assert terms.apply(original) == expected
    assert terms.missing(original, 'ヴィオラ、祥子')
    assert not terms.missing(original, expected)
    async def ask(purpose, instruction, meta):
        assert 'viola' not in instruction and '小薇' not in meta['text']
        return meta['text'] + 'です。'
    voice = NS(terms=terms, host=NS(ask=ask))
    assert await plugin.Voice.translate(voice, {'text':original}) == expected + 'です。'


async def test_pitch_opt_in_cache_and_seed(tmp_path, monkeypatch):
    ref = tmp_path / 'ref.wav'
    ref.touch()
    samples = io.BytesIO()
    with wave.open(samples, 'wb') as audio:
        audio.setparams((1, 2, 16000, 0, 'NONE', ''))
        audio.writeframes(bytes(80))
    seeds, analyzed = [], []
    def respond(request):
        seeds.append(json.loads(request.content)['seed'])
        return host.httpx.Response(200, content=samples.getvalue())
    original = host.httpx.AsyncClient
    monkeypatch.setattr(host.httpx, 'AsyncClient', lambda **kw: original(
        transport=host.httpx.MockTransport(respond), **kw))
    async def ensure(*args):
        pass
    def pitch(source):
        analyzed.append(source)
        return 200 if isinstance(source, str) else (80 if len(seeds) == 2 else 180)
    monkeypatch.setattr(host, 'median_pitch', pitch)
    monkeypatch.setattr(host.secrets, 'randbits', lambda bits: 123)
    cfg = {k:v['default'] for k,v in plugin.SCHEMA.items()}
    cfg.update(root=str(tmp_path), engine='Python', codec_path='.')
    h = NS(cfg=cfg, service=NS(lock=asyncio.Lock(), ensure=ensure))
    profile = dict(weights='合并', merged='.', voice='ref_voice', reference='ref.wav')
    async def run():
        await host.Host.synthesize(h, profile, 'こんにちは', '優しく')
    await run()
    assert seeds == [123] and not analyzed
    cfg.update(pitch_check=True, seed=0)
    await run()
    await run()
    assert seeds == [123, 0, 1, 0]
    assert analyzed.count(str(ref)) == 1
    ref.write_bytes(b'changed')
    await run()
    assert analyzed.count(str(ref)) == 2


async def test_rsvk_device_switch(tmp_path, monkeypatch):
    monkeypatch.setattr(host, 'DATA', tmp_path / 'data')
    for name in ('irodori.exe', 'model.safetensors', 'weights.pth', 'ref.wav',
                 'tokenizer/tokenizer.json', 'tokenizer/tokenizer_config.json'):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.touch()
    cfg = dict(rust=str(tmp_path), rust_root=str(tmp_path), codec_path='weights.pth',
               num_steps=24, seed=42, rust_device=0, rust_backend='vulkan', rust_precision='fp16', port=0)
    profile = dict(rust_weights='合并', merged='model.safetensors', voice='ref_voice', reference='ref.wav')
    resources, body = host.rust_request(cfg, profile, 'こんにちは', '優しく')
    assert body['seed'] == 42
    monkeypatch.setattr(host.secrets, 'randbits', lambda bits: 321)
    assert host.rust_request(dict(cfg, seed=''), profile, 'こんにちは', '優しく')[1]['seed'] == 321
    assert body['reference_audio'] == str(tmp_path / 'ref.wav')
    assert not {'cuda_graph','fast_load','lora_path','voice_caption','checkpoint'} & body.keys()
    calls = []
    def launch(command, **kwargs):
        calls.append(command)
        return NS(poll=lambda:None, terminate=lambda:None, wait=lambda **kw:0)
    async def health(path, timeout):
        assert path == '/healthz'
        return NS(status_code=200, json=lambda:dict(backend='vulkan'))
    monkeypatch.setattr(host.subprocess, 'Popen', launch)
    svc = host.Service()
    for device in (0,0,1):
        await svc.ensure_rust(NS(get=health), resources, dict(cfg, rust_device=device))
    assert [cmd[cmd.index('--device')+1] for cmd in calls] == ['0','1']
    await svc.close()
