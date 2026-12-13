from types import SimpleNamespace
from core.contracts import LLMResponse, PromptPacket, PromptSection, RawInput, plain
from core.services.prompt_layout import structure
from test_v2 import app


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


async def test_command_compilation_is_not_a_model_request(app):
    result = await app.kernel.handle(RawInput('web','command','private','r','alice','/persona list'))
    assert result.outcome == 'ok'
    assert not app.kernel.live_prompts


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
