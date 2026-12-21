import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import shutil
import pytest
from aiohttp.test_utils import TestClient, TestServer
from core.bootstrap import Application
from core.contracts import RawInput, Attachment, ActorKey, ConversationKey, PromptPacket, LLMResponse, MemoryItem
from core.http import create_app
from core.services.llm import ModelRouter, ProviderError
from core.services.token_estimator import estimate


@pytest.fixture
def app(tmp_path):
    shutil.copytree(Path(__file__).resolve().parents[1] / 'personas', tmp_path / 'personas')
    (tmp_path / 'plugins').mkdir()
    runtime = Application(tmp_path)
    yield runtime
    runtime.close()


async def test_chat_default_and_full_trace(app):
    result = await app.kernel.handle(RawInput('web', 'm1', 'private', 'room', 'alice', 'hello'))
    assert result.outcome == 'ok'
    assert app.personas.resolve('hoka').id == 'hoka'
    assert app.config.values['persona']['default'] == 'hoka'
    assert list(app.kernel.live_prompts.values())[0]['messages'][-1]['content'].endswith('hello')
    assert any(p.stat().st_size > 20000 for p in app.kernel.trace_root.glob('*.json'))


def test_user_identity_cross_conversation(app):
    actor = ActorKey('default', 'qq', '123')
    a = ConversationKey('default', 'qq', 'group', 'a')
    b = ConversationKey('default', 'qq', 'private', 'b')
    assert app.identity.resolve(a, actor, app.config.values)[0] == app.identity.resolve(b, actor, app.config.values)[0]
    assert app.subject_profiles.subject_id(a, actor) == app.subject_profiles.subject_id(b, actor)


async def test_media_persists_audio_without_asr(app):
    saved = app.media.save(b'RIFF-test-audio', 'audio/wav')
    attachment = Attachment('audio', id=saved['id'], mime='audio/wav')
    result = await app.kernel.handle(RawInput('web', 'audio', 'private', 'audio', 'alice', '', attachments=(attachment,)))
    assert result.outcome == 'ok'
    messages = app.store.messages('["default","web","private","private:audio",null]')
    assert messages[0]['attachments'][0]['id'] == saved['id']
    assert app.media.read(saved['id']) == b'RIFF-test-audio'
    assert app.media.view('text', (attachment,)) == 'text'


async def test_router_roles_timeout_blacklist(app):
    class Provider:
        def __init__(self): self.calls = []
        async def generate(self, request, endpoint, timeout):
            self.calls.append(endpoint['id'])
            if endpoint['id'] == 'slow': raise ProviderError('timeout')
            return LLMResponse('ok', model=endpoint['model'], usage={'total_tokens': 9})
    provider = Provider()
    router = ModelRouter(real=provider)
    config = dict(app.config.values)
    config['llm'] = {**config['llm'], 'providers': [
        {'id':'slow','model':'slow','roles':['auxiliary'],'multimodal':True},
        {'id':'text','model':'text','roles':['main'],'multimodal':False},
        {'id':'vision','model':'vision','roles':['auxiliary'],'multimodal':True}]}
    ctx = SimpleNamespace(config=SimpleNamespace(values=config), turn_id='router', trace=[])
    packet = PromptPacket('', ({'role':'user','content':'hello'},), (), 'hash')
    for _ in range(2):
        assert (await router.generate(packet, ctx, role='auxiliary', requires_multimodal=True)).text == 'ok'
    assert provider.calls == ['slow', 'vision', 'vision']
    assert 'slow' in router.blacklist
    assert ModelRouter().blacklist == {}


def test_three_layers_and_provenance(app):
    item = MemoryItem('m', 'default', 'user', persona_id='hoka', person_id='web:alice',
                      content='likes tea', source_conversation_key='original-room', origin_conversation='original-room')
    app.store.commit_job('insert', [{'op':'memory.upsert','item': __import__('core.contracts', fromlist=['plain']).plain(item)}])
    loaded = app.store.memory_get('m')
    assert loaded.source_conversation_key == 'original-room'
    with pytest.raises(ValueError):
        app.store._validate_memory(replace(item, layer='persona'))


def test_token_estimate_is_not_character_count():
    assert estimate('the quick brown fox jumps over the lazy dog') < 43
    assert estimate('\u4f60\u597d') > 0


async def test_http_plugin_reload_scope(app):
    for pid in ('one', 'two'):
        folder = app.root / 'plugins' / pid
        folder.mkdir()
        (folder / 'manifest.yaml').write_text(f'id: {pid}\nversion: "1"\napi_version: 1\n')
        (folder / 'plugin.py').write_text(
            f'def register(ctx): ctx.provide("expression:{pid}", lambda: ctx)')
    async with TestClient(TestServer(create_app(app))) as client:
        url = '/api/v1/plugins'
        assert (await client.post(url + '/reload', json={})).status == 200
        async def save(pid, enabled=True, value=1):
            response = await client.put(url, json={'id':pid, 'enabled':enabled, 'config':{'value':value}})
            assert response.status == 200
        await save('one')
        one = app.plugins.capabilities['expression:one']
        await save('two')
        two = app.plugins.capabilities['expression:two']
        await save('two', value=2)
        assert app.plugins.capabilities['expression:two'] is not two
        assert app.plugins.capabilities['expression:one'] is one
        await save('two', False)
        assert 'expression:two' not in app.plugins.capabilities
        assert app.plugins.capabilities['expression:one'] is one
        assert (await client.post(url + '/reload', json={})).status == 200
        assert app.plugins.capabilities['expression:one'] is not one


async def test_http_upload_and_chat(app):
    async with TestClient(TestServer(create_app(app))) as client:
        response = await client.post('/api/v1/media', json={'mime':'audio/wav','data':'UklGRg=='})
        assert response.status == 200
        media = await response.json()
        response = await client.get('/api/v1/media/' + media['id'])
        assert await response.read() == b'RIFF'
        assert (await client.get('/api/v1/flow')).status == 200
        assert (await client.get('/')).status == 200


async def test_image_parsed_view_preserves_original(app):
    class VisionRouter:
        async def generate(self, packet, ctx, **kwargs):
            assert kwargs == {'role': 'auxiliary', 'requires_multimodal': True}
            return LLMResponse('a red flower')
    app.media.router = VisionRouter()
    saved = app.media.save(b'test-image-bytes', 'image/png')
    attachment = Attachment('image', id=saved['id'])
    response = await app.kernel.handle(RawInput('web', 'image', 'private', 'image', 'alice', 'describe', attachments=(attachment,)))
    assert response.outcome == 'ok'
    prompt = app.kernel.live_prompts[response.turn_id]
    assert 'a red flower' in prompt['messages'][-1]['content']
    rows = app.store.messages('["default","web","private","private:image",null]')
    assert rows[0]['content'] == 'describe'
    assert app.media.read(saved['id']) == b'test-image-bytes'
    assert app.media.view('', (attachment,)) == '[你看到的用户图片]\na red flower'


def test_on_demand_persona_filters_and_keeps_baseline(app):
    from core.contracts import PersonaUnit
    persona = replace(app.personas.resolve('hoka'), persona_mode='unitized', units=(
        PersonaUnit('base','baseline','core identity'),
        PersonaUnit('tea','resident','likes jasmine tea'),
        PersonaUnit('other','resident','swimming'),
        PersonaUnit('expired','resident','jasmine tea old fact',valid_to=1)))
    render = app.personas.render(persona, query='jasmine tea', read_mode='on_demand', match_threshold=.3)
    assert render.unit_ids == ('base', 'tea')
    assert ('expired', 'expired') in render.filtered
    assert ('other', 'match.below_threshold') in render.filtered


async def test_important_memory_decays_slower_across_chats(app):
    from core.contracts import plain
    app.memory.now = lambda: 200 * 86400
    items = [MemoryItem(str(i),'default','user',persona_id='hoka',person_id='web:alice',
                        content='tea ' + str(i), evidence=('admin.manual',), created_at=86400,
                        importance=importance, origin_conversation='source-chat') for i, importance in enumerate((.1,.9))]
    for item in items:
        app.store.commit_job(item.id, [{'op':'memory.upsert','item':plain(item)}])
    result = await app.kernel.handle(RawInput('web','memory','private','new-chat','alice','tea'))
    trace = app.store.trace(result.turn_id)
    hits = next(e for e in trace if e['event'] == 'memory.retrieve')['items']
    assert len(hits) == 2
    by_id = {hit['id']: hit for hit in hits}
    assert by_id['1']['components']['decay'] > by_id['0']['components']['decay']
    assert app.store.memory_get('0').origin_conversation == 'source-chat'


async def test_provider_config_accepts_roles_and_order(app):
    from core.contracts import plain
    values = plain(app.config.snapshot().values)
    values['llm']['providers'] = [{'id':'one','model':'model','base_url':'https://example.invalid/v1',
                                 'roles':['main','auxiliary'],'multimodal':True}]
    app.update_config(values)
    assert app.config.values['llm']['providers'][0]['roles'] == ['main','auxiliary']


async def test_compression_ignores_unparsed_media(app):
    from core.contracts import plain
    audio = app.media.save(b'RIFF-original', 'audio/wav')
    for index in range(4):
        await app.kernel.handle(RawInput('web', 'c'+str(index), 'private', 'compress', 'alice',
                                        'text-'+str(index), attachments=(Attachment('audio', id=audio['id']),)))
    values = plain(app.config.snapshot().values)
    values['compression'].update(after_rounds=2,keep_recent=1,minimum_rounds=1,interval_s=1)
    app.update_config(values)
    calls = []
    async def summary(kind, data, ctx):
        calls.append(data)
        return {'summary':'compressed text'}
    app.aux.run = summary
    conv = ConversationKey('default','web','private','private:compress')
    ctx = SimpleNamespace(config=app.config.snapshot(),trace=[],turn_id='compression-test')
    effects = await app.worker.process('compress', {'conversation':plain(conv),'force':True},ctx)
    assert effects[0]['op'] == 'summary'
    assert 'text-0' in str(calls)
    assert 'RIFF-original' not in str(calls)
    assert audio['id'] not in str(calls)


async def test_microphone_speech_is_heard_in_current_and_history_prompt(app):
    spoken='我们今天去公园吧'
    result=await app.kernel.handle(RawInput('web','mic','private','hearing','alice',spoken,
        raw_meta={'modality':'audio_transcription','message_context':{'input_modality':'audio_transcription'}}))
    assert result.outcome=='ok'
    prompt=list(app.kernel.live_prompts.values())[-1]
    assert '[你听到的用户语音]\n'+spoken in prompt['messages'][-1]['content']
    assert '谈到图片时可说“我看到”' in prompt['messages'][0]['content']
    conv='["default","web","private","private:hearing",null]'
    assert app.store.messages(conv)[0]['content']==spoken
    await app.kernel.handle(RawInput('web','followup','private','hearing','alice','你刚才听到什么'))
    prompt=list(app.kernel.live_prompts.values())[-1]
    assert any('[你听到的用户语音]\n'+spoken in str(m['content']) for m in prompt['messages'][1:-1])


async def test_flow_revisions(app):
    async with TestClient(TestServer(create_app(app))) as client:
        async def read(**params):
            response = await client.get('/api/v1/flow', params={'latest': '1', **params})
            assert response.status == 200
            return await response.json()

        initial = await read()
        params = dict(prompt=initial['prompt_revision'], plugins=initial['plugin_revision'])
        assert 'main_prompt' not in await read(**params)
        await app.kernel.handle(RawInput('web', 'flow1', 'private', 'room', 'alice', 'hello'))
        changed = await read(**params)
        assert changed['main_prompt']['messages'][-1]['content'].endswith('hello')
        params['prompt'] = changed['prompt_revision']
        assert 'main_prompt' not in await read(**params)
        assert (await client.post('/api/v1/plugins/reload', json={})).status == 200
        reloaded = await read(**params)
        assert reloaded['plugin_revision'] != params['plugins']
        assert reloaded['prompt_revision'] == params['prompt']
        assert not reloaded.get('main_prompt')


async def test_reply_delay_after_trigger(app, monkeypatch):
    draws = []
    def draw(low, high):
        draws.append((low, high))
        return 0.01

    from core.kernel import kernel
    monkeypatch.setattr(kernel, 'uniform', draw)
    raw = RawInput('web', 'zero', 'private', 'room', 'alice', 'hello')
    assert (await app.kernel.handle(raw)).outcome == 'ok'
    app.config.values['trigger'].update(reply_delay_s=0.25, silent=True)
    assert (await app.kernel.handle(replace(raw, message_id='silent'))).outcome == 'silent'
    assert draws == []
    app.config.values['trigger']['silent'] = False
    assert (await app.kernel.handle(replace(raw, message_id='delayed'))).outcome == 'ok'
    assert draws == [(0, 0.25)]


async def test_interrupt_during_reply_delay(app, monkeypatch):
    from core.kernel import kernel
    waiting = asyncio.Event()
    def draw(low, high):
        waiting.set()
        return high

    monkeypatch.setattr(kernel, 'uniform', draw)
    app.config.values['trigger']['reply_delay_s'] = 60
    raw = RawInput('web', 'interrupt-delay', 'private', 'room', 'alice', 'hello')
    task = asyncio.create_task(app.kernel.handle(raw))
    try:
        await asyncio.wait_for(waiting.wait(), 3)
        assert 'reply.delay' in app.kernel.active_stages.values()
        assert not app.kernel.live_prompts
    finally:
        task.cancel()
        result = await task
    assert result.outcome == 'interrupted'
    assert not app.kernel.active_stages
    assert not app.kernel.live_prompts
