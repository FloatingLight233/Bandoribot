import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import shutil
import pytest
from core.bootstrap import Application
from core.contracts import Attachment, ActorKey, ConversationKey, Message, RawInput, LLMResponse

ROOT = Path(__file__).resolve().parents[1]

def load_host():
    spec = importlib.util.spec_from_file_location('asr_host_test', ROOT / 'host.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

@pytest.fixture
def runtime(tmp_path):
    shutil.copytree(ROOT, tmp_path / 'plugins/asr', ignore=shutil.ignore_patterns('tests', '__pycache__'))
    shutil.copytree(ROOT.parents[1] / 'personas', tmp_path / 'personas')
    app = Application(tmp_path)
    config = {'skip_self_audio': True, 'audio_count': 1}
    app.config.values['plugins'] = {'asr': {'enabled':True, 'config':config}}
    app.plugins.reload(app.config.values['plugins'])
    app.recognitions = []
    app._asr_service = load_host().Service(app)
    app._asr_service.dependencies = lambda: {'faster_whisper':True, 'sounddevice':True}
    def recognize(audio, language):
        app.recognitions.append((audio, language))
        return '音频文字'
    app._asr_service._recognize = recognize
    yield app
    app.close()

class Router:
    def __init__(self): self.calls = []
    async def generate(self, packet, ctx, **kwargs):
        self.calls.append((packet, kwargs))
        return LLMResponse('音频文字', model='audio')

async def test_audio_routing_cache_and_host_restore(runtime):
    app = runtime
    router = Router()
    original = app.media
    app.media.router = router
    host = load_host().create_host(app)
    await host.start()
    saved = app.media.save(b'wav', 'audio/wav')
    attachment = Attachment('audio', id=saved['id'])
    ctx = SimpleNamespace(config=app.config, turn_id='t', trace=[])
    msg = Message('m', ConversationKey('default','web','private','x'), ActorKey('default','web','user'), '', (attachment,))
    result = await app.media.image_context([msg], ctx, user_limit=1, round_limit=10)
    assert result['items'][0]['text'] == '[你听到的用户语音]\n音频文字'
    assert app.recognitions == [(b'wav', 'zh')]
    assert router.calls == []
    await app.media.parse(saved['id'], ctx)
    assert len(app.recognitions) == 1
    assert app.media.view('', (attachment,), image_texts=[]) == ''
    await host.stop()
    assert app.media is original and app.kernel.media is original

@pytest.mark.parametrize('source,user_id', [('assistant','other'), ('user','bot')])
async def test_ignore_self_audio_including_cached(runtime, source, user_id):
    app = runtime
    app.config.values['bot_user_id'] = 'bot'
    router = Router(); app.media.router = router
    host = load_host().create_host(app); await host.start()
    try:
        saved = app.media.save(b'self-wav', 'audio/wav')
        ctx = SimpleNamespace(config=app.config, turn_id='before', trace=[])
        await app.media.parse(saved['id'], ctx)
        attachment = Attachment('audio', id=saved['id'])
        msg = Message('m', ConversationKey('default','web','private','x'), ActorKey('default','web',user_id), '', (attachment,), source=source)
        ctx.turn_id = 'after'
        result = await app.media.image_context([msg], ctx, user_limit=1, round_limit=10)
        assert result['items'] == []
        assert (await app.media.parse(saved['id'], ctx))['status'] == 'skipped'
        assert app.media.view('', (attachment,), image_texts=[]) == ''
        assert len(app.recognitions) == 1
        app.config.values['plugins']['asr']['config']['skip_self_audio'] = False
        result = await app.media.image_context([msg], ctx, user_limit=1, round_limit=10)
        assert result['items'][0]['text'].startswith('[你回听到的自己先前发送的语音]')
    finally:
        await host.stop()

async def test_failed_parse_retries(runtime):
    app = runtime
    class Failing(Router):
        async def generate(self, *args, **kwargs): raise ValueError('failed')
    app.media.router = Failing()
    host = load_host().create_host(app); await host.start()
    try:
        saved = app.media.save(b'ogg', 'audio/ogg')
        ctx = SimpleNamespace(config=app.config, turn_id='t', trace=[])
        original = app._asr_service._recognize
        def fail(*args): raise ValueError('failed')
        app._asr_service._recognize = fail
        assert (await app.media.parse(saved['id'], ctx))['status'] == 'failed'
        app._asr_service._recognize = original
        app.media.base.router = Router()
        assert (await app.media.parse(saved['id'], ctx))['status'] == 'success'
    finally:
        await host.stop()

async def test_uploaded_audio_reaches_core_prompt(runtime):
    app = runtime
    router = Router(); app.media.router = router
    host = load_host().create_host(app); await host.start()
    try:
        saved = app.media.save(b'uploaded', 'audio/wav')
        result = await app.kernel.handle(RawInput('web', 'voice', 'private', 'room', 'alice', '',
            attachments=(Attachment('audio', id=saved['id'], mime='audio/wav'),)))
        assert result.outcome == 'ok'
        prompt=list(app.kernel.live_prompts.values())[-1]
        assert '你听到的用户语音' in prompt['messages'][-1]['content']
        assert '音频文字' in str(prompt['messages'])
        assert '不要说自己只能看到解析文字' in prompt['messages'][0]['content']
        assert len(app.recognitions) == 1
    finally:
        await host.stop()

async def test_failed_audio_only_retries_on_next_turn(runtime):
    app = runtime
    host = load_host().create_host(app)
    await host.start()
    try:
        attempts = []
        async def transcribe(data, **kwargs):
            attempts.append(data)
            if len(attempts) == 1:
                raise ValueError('temporary failure')
            return {'text': '恢复成功'}
        app._asr_service.transcribe = transcribe
        audio = Attachment('audio', id=app.media.save(b'clip', 'audio/wav')['id'], mime='audio/wav')
        for index, status in enumerate(('failed', 'success', 'success')):
            await app.kernel.handle(RawInput('web', f'voice-{index}', 'private', 'room', 'alice',
                                             '听听这段', attachments=(audio,)))
            assert app.media.result(audio.id)['status'] == status
        assert attempts == [b'clip', b'clip']
    finally:
        await host.stop()


async def test_parallel_mixed_media_and_audio_cache(runtime):
    app = runtime
    app.config.values['plugins']['asr']['config']['audio_count'] = 2
    host = load_host().create_host(app)
    await host.start()
    try:
        image_ready, audio_ready = asyncio.Event(), asyncio.Event()
        calls = []
        async def generate(*args, **kwargs):
            image_ready.set()
            await audio_ready.wait()
            return LLMResponse('图片')
        async def transcribe(data, **kwargs):
            calls.append(data)
            audio_ready.set()
            await image_ready.wait()
            return {'text':'语音'}
        app.media.base.router = SimpleNamespace(generate=generate)
        app._asr_service.transcribe = transcribe
        audio = Attachment('audio', id=app.media.save(b'clip', 'audio/wav')['id'])
        image = Attachment('image', id=app.media.save(b'photo', 'image/png')['id'])
        msg = Message('m', ConversationKey('default','web','private','x'),
                      ActorKey('default','web','alice'), '', (audio, image, audio))
        ctx = SimpleNamespace(config=app.config, turn_id='t', trace=[])
        for hits in (0, 1):
            ctx.trace.clear()
            async with asyncio.timeout(3):
                result = await app.media.image_context([msg], ctx, user_limit=1, round_limit=2)
            assert [item['index'] for item in result['items']] == [1, 0, 2]
            event = next(e for e in ctx.trace if e['event'] == 'media.audio_context')
            assert event['user_audio'] == 2 and event['unique_audio'] == 1
            assert event['cache_hits'] == hits and event['latency_ms'] >= 0
            assert calls == [b'clip']
        app.media.base._path(audio.id, '.parse.json').write_bytes(b'{')
        await app.media.image_context([msg], ctx, user_limit=1, round_limit=2)
        assert calls == [b'clip', b'clip']
    finally:
        await host.stop()


async def test_audio_selection_count_and_rounds(runtime):
    app = runtime
    router = Router(); app.media.router = router
    host = load_host().create_host(app); await host.start()
    try:
        messages = []
        for index in range(3):
            saved = app.media.save(str(index).encode(), 'audio/wav')
            messages.append(Message(str(index), ConversationKey('default','web','private','x'),
                ActorKey('default','web','alice'), '', (Attachment('audio', id=saved['id']),), turn_id=str(index)))
        ctx = SimpleNamespace(config=app.config, turn_id='t', trace=[])
        result = await app.media.image_context(messages, ctx, user_limit=1, round_limit=2)
        assert [i['message_id'] for i in result['items']] == ['2']
        assert app.media.result(messages[0].attachments[0].id)['status'] == 'unparsed'
        app.config.values['plugins']['asr']['config']['audio_count'] = 3
        result = await app.media.image_context(messages, ctx, user_limit=1, round_limit=2)
        assert [i['message_id'] for i in result['items']] == ['1', '2']
        assert len(app.recognitions) == 2
    finally:
        await host.stop()


async def test_self_audio_is_extra_to_user_limit(runtime):
    app=runtime
    app.config.values['plugins']['asr']['config']['skip_self_audio']=False
    host=load_host().create_host(app); await host.start()
    try:
        messages=[]
        for index, source in enumerate(('user','assistant','assistant')):
            saved=app.media.save(str(index).encode(), 'audio/wav')
            messages.append(Message(str(index), ConversationKey('default','web','private','x'),
                ActorKey('default','web','alice'), '', (Attachment('audio',id=saved['id']),), source=source,turn_id=str(index)))
        ctx=SimpleNamespace(config=app.config,turn_id='t',trace=[])
        result=await app.media.image_context(messages,ctx,user_limit=1,round_limit=10)
        assert [i['message_id'] for i in result['items']]==['0','1','2']
        assert len(app.recognitions)==3
    finally:
        await host.stop()

async def test_live_preview_transcribes_without_delivering(runtime):
    host=load_host().create_host(runtime); await host.start()
    try:
        host.service.capture_mode='manual'
        host.service.preview([b'pcm'])
        await host.service.preview_task
        assert host.service.partial_text=='音频文字'
        assert not host.service.deliveries
    finally:
        await host.stop()
