from types import SimpleNamespace
from core.contracts import LLMResponse, PromptPacket, PromptSection, RawInput, plain
from core.services.prompt_layout import structure
from core.stages import compact_history_metadata, HISTORY_METADATA_FIELDS
from test_v2 import app


def test_compact_history_metadata_preserves_values_and_unknown_fields():
    metadata = {
        'message_id': '123', 'speaker_id': '456', 'speaker_name': '小明',
        'time': 123.5, 'types': ['reply', 'image'], 'reply_to': '122',
        'channel': 'napcatqq', 'role': 'user',
        'attachments': [{'schema_version': 1, 'type': 'image', 'id': 'media', 'url': 'https://example.invalid/x',
                         'summary': '', 'mime': 'image/png', 'size': 42}],
        'extension': {'keep': True},
    }
    rendered = compact_history_metadata(metadata)
    decoded = __import__('json').loads(rendered)
    assert decoded[:len(HISTORY_METADATA_FIELDS)] == [metadata[key] for key in HISTORY_METADATA_FIELDS]
    assert decoded[-1] == {'extension': {'keep': True}}
    assert 'message_id' not in rendered and 'speaker_name' not in rendered
    assert decoded[8] == metadata['attachments']
    assert metadata['attachments'][0]['url'] == 'https://example.invalid/x'


async def test_prompt_compacts_metadata_without_changing_local_storage(app):
    metadata = {'speaker_id': '123', 'speaker_name': '小明', 'channel': 'web', 'types': ['text'],
                'message_id': 'web-1', 'role': 'user', 'reply_to': None, 'time': 123.5,
                'attachments': [], 'adapter_extra': 'preserved'}
    first = await app.kernel.handle(RawInput('web', 'web-1', 'private', 'room-meta', 'alice', 'hello',
                                             raw_meta={'message_context': metadata}))
    result = await app.kernel.handle(RawInput('web', 'web-2', 'private', 'room-meta', 'alice', 'next'))
    assert result.outcome == 'ok'
    prompt = app.kernel.live_prompts[result.turn_id]['messages']
    historic = next(message['content'] for message in prompt if message['role'] == 'user' and message['content'].endswith('hello'))
    marker = historic.splitlines()[0]
    rest = historic.splitlines()[-1]
    assert marker.startswith('[历史消息元数据] [')
    decoded = __import__('json').loads(marker[len('[历史消息元数据] '):])
    assert decoded[-1] == {'adapter_extra': 'preserved'}
    assert rest == 'hello'
    stored = app.store.db.execute('SELECT payload FROM message_metadata WHERE message_id=?', (first.turn_id+':user',)).fetchone()
    persisted = __import__('json').loads(stored[0])
    expected = {**metadata, 'speaker_id': 'alice', 'time': persisted['time']}
    assert persisted == expected


def test_structure_preserves_exact_message_order_and_text():
    messages = ({'role':'system','content':'persona\nstyle'},
                {'role':'user','content':'old input'},
                {'role':'assistant','content':'old reply'},
                {'role':'user','content':'current\n\n[dynamic]\nretained memory'})
    sections = (PromptSection('persona','persona'),PromptSection('style','style'),
                PromptSection('context','dropped memory'))
    layout = structure(messages,sections,())
    assert [m['role'] for m in layout['messages']] == ['system','user','assistant','user']
    for original, rendered in zip(messages,layout['messages']):
        assert ''.join(part['text'] for part in rendered['parts']) == original['content']
    assert all(part['label'] != 'context' for m in layout['messages'] for part in m['parts'])


async def test_command_expression_is_a_main_model_request(app):
    result = await app.kernel.handle(RawInput('web','command','private','r','alice','/persona list'))
    assert result.outcome == 'ok'
    assert result.turn_id in app.kernel.live_prompts
    assert '指令执行结果' in app.kernel.live_prompts[result.turn_id]['messages'][-1]['content']


async def test_main_pool_planner_does_not_replace_reply_layout(app):
    result = await app.kernel.handle(RawInput('web','reply','private','r','alice','hello'))
    previous = plain(app.kernel.live_prompts)
    values = plain(app.config.snapshot().values)
    values['llm']['providers'] = [{'id':'test','base_url':'https://example.invalid/v1','model':'test'}]
    app.update_config(values)
    class Provider:
        async def generate(self,request,endpoint,timeout):
            return LLMResponse('{"action":"wait"}')
    app.aux.router.real = Provider()
    ctx = SimpleNamespace(turn_id='planner',trace=[],config=app.config.snapshot())
    assert (await app.aux.run('planner',{},ctx,role='main'))['action'] == 'wait'
    assert plain(app.kernel.live_prompts) == previous
    assert result.turn_id in previous


async def test_reply_snapshot_matches_wire_tools_and_tool_messages(app):
    class Provider:
        async def generate(self,request,endpoint,timeout):
            return LLMResponse('done')
    app.defaults.router.real = Provider()
    values = plain(app.config.snapshot().values)
    values['llm']['providers'] = [{'id':'test','base_url':'https://example.invalid/v1','model':'test'}]
    app.update_config(values)
    ctx = SimpleNamespace(turn_id='tool-round',trace=[],config=app.config.snapshot())
    messages = ({'role':'system','content':'rules'},{'role':'user','content':'question'},
                {'role':'assistant','content':'','tool_calls':[{'id':'call','type':'function','function':{'name':'lookup','arguments':'{}'}}]},
                {'role':'tool','tool_call_id':'call','content':'result'})
    tools = ({'type':'function','function':{'name':'lookup','parameters':{'type':'object'}}},)
    packet = PromptPacket('rules',messages,(),'hash')
    await app.defaults.router.generate(packet,ctx,tools=tools)
    snapshot = app.kernel.live_prompts[ctx.turn_id]
    assert snapshot['messages'] == plain(messages)
    assert snapshot['tools'] == plain(tools)
    assert snapshot['structure']['messages'][-1]['role'] == 'tool'
    await app.defaults.router.generate(PromptPacket('',({'role':'user','content':'image task'},),(),'image',template_id='image-description-v1'),ctx,role='main')
    assert app.kernel.live_prompts[ctx.turn_id] == snapshot
