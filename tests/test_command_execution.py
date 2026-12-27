import asyncio
import time
import pytest
from core.contracts import RawInput, LLMResponse
from test_v2 import app


@pytest.mark.parametrize('raw', ['[]', '{"reply":""}', '{"reply":"列表为空"}'])
async def test_task_list_structured_expression(app, raw):
    class Router:
        async def generate(self, packet, ctx, **kwargs):
            protocol = app.plugins.capabilities['core:reply']()
            protocol.request_field(ctx.turn_id, 'pose', 'pose', example=False)
            return LLMResponse(raw)

    app.defaults.router = Router()
    result = await app.kernel.handle(RawInput('web', 'list', 'private', 'r', 'alice', 'hoka, /task list'))
    assert result.outcome == 'ok'
    assert result.committed.accepted.text == ('列表为空' if '列表为空' in raw else '[]')


@pytest.mark.parametrize('expression',['refuse','fail','empty'])
async def test_command_commits_without_persona_before_persona_expression(app,expression):
    seen=[]
    async def parse(description,ctx):
        assert ctx.persona.text=='' and ctx.persona.units==()
        assert ctx.state['persona_render'].text=='' and ctx.state['subject'].text==''
        assert ctx.hooks==()
        return {'plan':{'first_run_at':time.time()+3600,'actions':[{'kind':'text','text':'wake'}]}}
    app.tasks.parse=parse
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            # The task is already committed, even before S6 expression starts.
            assert len(app.tasks.listing(app.tasks.admin()))==1
            assert ctx.persona.id=='hoka' and ctx.state['persona_render'].text
            assert ctx.state['persona_render'].text in packet.system
            assert kwargs=={'role':'main'}
            seen.append(True)
            if expression=='fail':raise RuntimeError('model unavailable')
            return LLMResponse('我才不想帮你呢。' if expression=='refuse' else '')
    app.defaults.router=Router()
    result=await app.kernel.handle(RawInput('web','force','private','r','alice','hoka /task 明天叫醒我'))
    assert result.outcome=='ok' and seen
    item=app.tasks.listing(app.tasks.admin())[0]
    assert item['state']=='active'
    assert item['id'] not in result.committed.accepted.text
    assert '[指令结果]' not in result.committed.accepted.text
    if expression!='refuse':assert result.committed.accepted.text=='任务已安排。'


async def test_followup_keeps_empty_execution_and_persona_expression(app):
    calls=[]
    async def parse(description,ctx):
        assert ctx.persona.text==''
        calls.append(description)
        if len(calls)==1:return {'clarification':'请提供QQ号'}
        return {'plan':{'first_run_at':time.time()+3600,'actions':[{'kind':'text','text':'done'}]}}
    app.tasks.parse=parse
    for mid,text in [('first','hoka /task 提醒小明'),('next','QQ是123')]:
        result=await app.kernel.handle(RawInput('web',mid,'private','r','alice',text))
        assert result.outcome=='ok'
    assert len(app.tasks.listing(app.tasks.admin()))==1
    assert app.store.db.execute('SELECT COUNT(*) FROM command_pending').fetchone()[0]==0


async def test_cancelled_persona_response_does_not_undo_command(app):
    entered=asyncio.Event()
    async def parse(description,ctx):return {'plan':{'first_run_at':time.time()+3600,'actions':[{'kind':'text','text':'done'}]}}
    app.tasks.parse=parse
    class Router:
        async def generate(self,*args,**kwargs):
            entered.set();await asyncio.sleep(3600)
    app.defaults.router=Router()
    turn=asyncio.create_task(app.kernel.handle(RawInput('web','cancel-expression','private','r','alice','hoka /task 明天叫醒我')))
    await asyncio.wait_for(entered.wait(),2)
    turn.cancel();result=await turn
    assert result.outcome=='interrupted'
    assert app.tasks.listing(app.tasks.admin())[0]['state']=='active'


async def test_command_recovery_after_execution_does_not_create_again(app):
    calls=[]
    async def parse(description,ctx):
        calls.append(description)
        return {'plan':{'first_run_at':time.time()+3600,'actions':[{'kind':'text','text':'done'}]}}
    app.tasks.parse=parse
    original=app.store.commit
    async def fail_commit(*args):raise RuntimeError('simulate crash before S10')
    app.store.commit=fail_commit
    raw=RawInput('web','replay-command','private','r','alice','hoka /task 明天叫醒我')
    result=await app.kernel.handle(raw)
    assert result.outcome=='commit_failed'
    app.store.commit=original
    again=await app.kernel.handle(raw)
    assert again.outcome=='ok' and len(calls)==1
    assert len(app.tasks.listing(app.tasks.admin()))==1


async def test_persona_reply_has_no_appended_or_echoed_internal_receipt(app):
    async def parse(description,ctx):return {'plan':{'first_run_at':time.time()+3600,'actions':[{'kind':'text','text':'done'}]}}
    app.tasks.parse=parse
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            return LLMResponse('任务排好啦。\n\n[指令结果]\n'+ctx.state['command_result'])
    app.defaults.router=Router()
    result=await app.kernel.handle(RawInput('web','no-receipt','private','r','alice','hoka /task 明天叫醒我'))
    assert result.committed.accepted.text=='任务排好啦。'
    item=app.tasks.listing(app.tasks.admin())[0]
    trace=app.store.trace(result.turn_id)
    assert any(e.get('event')=='command.execute' and item['id'] in e['result'] for e in trace)
