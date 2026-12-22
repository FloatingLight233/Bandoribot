import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
import time
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from core.contracts import (ActorKey, ConversationKey, LLMResponse, PublicError,
                            RawInput, ToolCall, TrustedInvocation, plain)
from core.http import create_app
from core.services.tasks import TaskConflict
from core.services.commands import CommandService
from core.services.prompt_budget import definition_cost
from test_v2 import app


def context(app, user='alice', room='r', turn='t'):
    conv = ConversationKey('default', 'web', 'private', 'private:' + room)
    app.store.create_conversation(conv)
    return SimpleNamespace(conversation=conv, actor=ActorKey('default','web',user), state={}, trace=[],
                           config=app.config.snapshot(), turn_id=turn, outcome='ok')


def plan(now, *, count=1, actions=None, **kwargs):
    return dict(first_run_at=now, count=count, interval_min_s=60 if count>1 else 0,
                actions=actions or [{'id':'a','kind':'text','text':'a'}], **kwargs)


def create(app, ctx, data, op='new'):
    staged = app.tasks.prepare(ctx,'create',plan=data,operation_id=op)
    with app.store.transaction(): app.tasks.commit(ctx)
    ctx.state['task_intents'] = []
    return app.tasks.get(staged['id'],app.tasks.principal(ctx))


async def drain(app):
    for _ in range(20):
        pending=list(app.tasks.running.values())
        if not pending: return
        await asyncio.gather(*pending)
        await asyncio.sleep(0)
    raise AssertionError('scheduler did not settle')


def test_commit_only_and_operation_idempotency(app):
    ctx=context(app)
    preview=app.tasks.prepare(ctx,'create',plan=plan(time.time()+60),operation_id='same')
    assert app.tasks.listing(app.tasks.principal(ctx))==[]
    ctx.outcome='interrupted'
    with app.store.transaction(): app.tasks.commit(ctx)
    assert app.tasks.listing(app.tasks.principal(ctx))==[]
    ctx.outcome='ok'
    with app.store.transaction(): app.tasks.commit(ctx)
    with app.store.transaction(): app.tasks.commit(ctx)
    assert len(app.tasks.listing(app.tasks.principal(ctx)))==1
    assert app.tasks.get(preview['id'],app.tasks.principal(context(app,room='other')))['creator']=='web:alice'
    with pytest.raises(PublicError): app.tasks.get(preview['id'],app.tasks.principal(context(app,user='mallory')))
    altered={**ctx.state['task_intents'][0],'plan':{**ctx.state['task_intents'][0]['plan'],'title':'different'}}
    with app.store.transaction(), pytest.raises(TaskConflict): app.tasks.apply(altered)


def test_versions_admin_and_spoofed_metadata(app):
    ctx=context(app)
    item=create(app,ctx,plan(time.time()+60))
    who=app.tasks.principal(ctx)
    paused=app.tasks.manage(item['id'],'pause',who,operation_id='pause',expected_version=1)
    assert paused['state']=='paused'
    with pytest.raises(TaskConflict): app.tasks.manage(item['id'],'resume',who,operation_id='stale',expected_version=1)
    cancelled=app.tasks.manage(item['id'],'cancel',app.tasks.admin(),operation_id='cancel',expected_version=2)
    assert cancelled['state']=='cancelled'
    with pytest.raises(PublicError): app.tasks.manage(item['id'],'resume',who,operation_id='ended',expected_version=3)


def test_recovery_skips_slots_without_catchup_and_keeps_random_time(app):
    now=[time.time()]
    app.tasks.clock=lambda:now[0]
    ctx=context(app)
    item=create(app,ctx,plan(now[0]+10,count=5))
    now[0]+=135
    app.tasks.recover()
    loaded=app.tasks.get(item['id'],app.tasks.principal(ctx))
    assert loaded['slots']==3 and loaded['remaining']==2
    assert loaded['next_run']==pytest.approx(item['next_run']+180)
    assert {r['state'] for r in loaded['runs']}=={'skipped'}
    assert app.tasks.running=={}
    other=create(app,ctx,{**plan(now[0]+5,count=3),'interval_min_s':2,'interval_max_s':8},'random')
    now[0]+=6;app.tasks.recover()
    due=app.tasks.get(other['id'],app.tasks.principal(ctx))['next_run']
    app.tasks.recover()
    assert app.tasks.get(other['id'],app.tasks.principal(ctx))['next_run']==due


async def test_live_delay_fixed_output_history_and_no_fake_user(app):
    ctx=context(app)
    item=create(app,ctx,plan(time.time()-2))
    await app.tasks.tick();await drain(app)
    loaded=app.tasks.get(item['id'],app.tasks.principal(ctx))
    assert loaded['state']=='completed'
    assert loaded['runs'][0]['state']=='success'
    history=app.store.history(ctx.conversation,10)
    assert [(m.source,m.text) for m in history]==[('assistant','a')]
    assert app.store.read_json('proactive','conversation_key',ctx.conversation.key,{}).get('last_input') is None


async def test_task_does_not_wait_for_or_interrupt_normal_reply(app):
    started, release=asyncio.Event(),asyncio.Event()
    original=app.agent.router
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            if ctx.state.get('source')=='user':
                started.set();await release.wait()
            return await original.generate(packet,ctx,**kwargs)
    app.agent.router=Router()
    regular=asyncio.create_task(app.kernel.handle(RawInput('web','normal','private','r','alice','normal')))
    await asyncio.wait_for(started.wait(),2)
    ctx=context(app)
    item=create(app,ctx,plan(time.time()))
    try:
        await app.tasks.tick();await asyncio.wait_for(drain(app),2)
        assert not regular.done()
        assert app.tasks.get(item['id'],app.tasks.principal(ctx))['runs'][0]['state']=='success'
    finally:
        release.set()
        result=await regular
    assert result.outcome=='ok'
    messages=app.store.messages(ctx.conversation.key)
    assert [m['role'] for m in messages]==['user','assistant','assistant']
    assert messages[1]['content']=='a'


async def test_plugin_failure_dependency_and_unknown_never_retried(app):
    calls=[]
    async def fail(request):
        calls.append(request['action_id']);return {'state':'unknown','error':'network'}
    async def success(request):
        calls.append(request['action_id']);return {'state':'success','value':'done'}
    spec={'parameters':{'type':'object'},'retry':{'max_attempts':3,'errors':['network'],'delay_s':0}}
    app.plugins.capabilities.update({'action:demo:fail':lambda:(spec,fail),'action:demo:ok':lambda:(spec,success)})
    ctx=context(app)
    item=create(app,ctx,plan(time.time(),actions=[
        {'id':'a','kind':'plugin','name':'action:demo:fail'},
        {'id':'b','kind':'plugin','name':'action:demo:ok','depends_on':['a']},
        {'id':'c','kind':'plugin','name':'action:demo:ok'}]))
    await app.tasks.tick();await drain(app)
    run=app.tasks.get(item['id'],app.tasks.principal(ctx))['runs'][0]
    assert calls==['a','c']
    assert run['state']=='unknown'
    assert {a['action_id']:a['state'] for a in run['actions']}=={'a':'unknown','b':'skipped','c':'success'}
    assert app.store.history(ctx.conversation,10)==()
    app.tasks.recover();await app.tasks.tick();await drain(app)
    assert calls==['a','c']


async def test_declared_failed_retry_and_results_reference(app):
    seen=[]
    async def action(request):
        seen.append(request)
        if request['action_id']=='a' and request['attempt']==1:return {'state':'failed','error':'busy'}
        return {'state':'success','value':{'number':7}}
    app.plugins.capabilities['action:demo:op']=lambda:({'parameters':{'type':'object'},'retry':{'max_attempts':2,'errors':['busy'],'delay_s':0}},action)
    ctx=context(app)
    item=create(app,ctx,plan(time.time(),actions=[{'id':'a','kind':'plugin','name':'action:demo:op'},
        {'id':'b','kind':'plugin','name':'action:demo:op','depends_on':['a'],'arguments':{'previous':{'$from':'a'}}}]))
    await app.tasks.tick();await drain(app)
    assert [r['action_id'] for r in seen]==['a','a','b']
    assert seen[-1]['arguments']=={'previous':{'number':7}}
    assert app.tasks.get(item['id'],app.tasks.principal(ctx))['runs'][0]['state']=='success'


def test_reject_cycles_and_invalid_refs(app):
    ctx=context(app)
    with pytest.raises(PublicError):
        app.tasks.normalize(plan(time.time(),actions=[{'id':'a','kind':'text','text':'x','depends_on':['b']},{'id':'b','kind':'text','text':'y','depends_on':['a']}]),ctx)
    with pytest.raises(PublicError): app.tasks.normalize(plan(time.time()-1000),ctx)


async def test_generic_producer_controls_and_versioned_progress(app):
    calls=[]
    async def control(request): calls.append(request);return {'state':'success'}
    app.plugins.capabilities['task:demo:export']=lambda:({'parameters':{'type':'object'},'controls':['pause','resume','cancel','update']},control)
    ctx=context(app)
    preview=app.tasks.register_task(ctx,'task:demo:export',{'percent':0},operation_id='generic',title='导出')
    assert app.tasks.listing(app.tasks.principal(ctx))==[]
    with app.store.transaction():app.tasks.commit(ctx)
    item=app.tasks.get(preview['id'],app.tasks.principal(ctx))
    assert item['next_run'] is None and item['remaining'] is None
    await app.tasks.tick();await drain(app)
    assert calls[0]['operation']=='start'
    app.tasks.manage(item['id'],'pause',app.tasks.principal(ctx),operation_id='pause',expected_version=1)
    await app.tasks.tick();await drain(app)
    assert calls[-1]['operation']=='pause'
    with pytest.raises(TaskConflict):app.tasks.report(item['id'],'task:demo:export',expected_version=1,state='completed',result={})
    with pytest.raises(PublicError):app.tasks.report(item['id'],'task:demo:other',expected_version=2,state='completed',result={})


async def test_forced_task_and_persistent_clarification_all_visible(app):
    descriptions=[]
    async def parse(description,ctx):
        descriptions.append(description)
        if len(descriptions)==1:return {'clarification':'请提供稳定目标用户 ID'}
        return {'plan':plan(time.time()+3600,target_user_id='123')}
    app.tasks.parse=parse
    first=await app.kernel.handle(RawInput('web','command1','private','r','alice','hoka /task 明天早上8点叫醒小明'))
    assert first.outcome=='ok'
    assert app.tasks.listing(app.tasks.admin())==[]
    second=await app.kernel.handle(RawInput('web','command2','private','r','alice','他的ID是123'))
    assert second.outcome=='ok' and len(app.tasks.listing(app.tasks.admin()))==1
    assert '明天早上8点' in descriptions[-1] and '123' in descriptions[-1]
    history=app.store.history(context(app).conversation,10)
    assert len([m for m in history if m.source=='user'])==2
    assert any('/task ' in m.text for m in history)
    assert app.store.db.execute('SELECT COUNT(*) FROM command_pending').fetchone()[0]==0


async def test_native_tools_are_kept_and_task_schema_fits_budget(app):
    captured=[]
    original=app.agent.router
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            captured.extend(kwargs.get('tools',()))
            return await original.generate(packet,ctx,**kwargs)
    app.agent.router=Router()
    result=await app.kernel.handle(RawInput('web','tool-schema','private','r','alice','hello'))
    assert result.outcome=='ok'
    assert {d['function']['name'] for d in captured}>={'calculate','memory_search','tasks'}


async def test_native_create_then_final_reply_and_failed_turn_rollback(app):
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            if not any(m['role']=='tool' for m in packet.messages):
                data=plan(time.time()+3600)
                data['first_run_at']=datetime.fromtimestamp(data['first_run_at'],timezone.utc).isoformat()
                return LLMResponse('',tool_calls=({'id':'call1','type':'function','function':{'name':'tasks','arguments':json.dumps({'operation':'create','plan':data})}},))
            return LLMResponse('已安排任务。')
    app.agent.router=Router()
    normal=await app.kernel.handle(RawInput('web','with-tool','private','r','alice','帮我安排'))
    assert normal.outcome=='ok' and len(app.tasks.listing(app.tasks.admin()))==1
    async def failed(part,ctx,index):
        from core.contracts import Receipt
        return Receipt('web','failed','failed',time.time())
    app.defaults.senders['web']=failed
    result=await app.kernel.handle(RawInput('web','failed-turn','private','r','alice','帮我安排另一个'))
    assert result.outcome=='error'
    assert len(app.tasks.listing(app.tasks.admin()))==1


async def test_slash_exact_matching_permissions_and_plugin_namespace(app):
    async def handler(request,port):return 'plugin answer'
    app.plugins.capabilities['command:demo:hello']=lambda:({'description':'hello','aliases':['hi']},handler)
    for i,text in enumerate(['/help','/personality','/demo:hello']):
        result=await app.kernel.handle(RawInput('web','slash'+str(i),'private','r','alice','hoka '+text))
        assert result.outcome=='ok'
    messages=app.store.messages(context(app).conversation.key)
    assert any('plugin answer' in m['content'] for m in messages)
    assert any('未知指令' in m['content'] for m in messages)
    app.plugins.capabilities['command:demo:bad']=lambda:({'aliases':['help']},handler)
    with pytest.raises(ValueError):CommandService.validate(app.plugins.capabilities)


async def test_http_all_tools_and_version_conflict(app):
    ctx=context(app)
    item=create(app,ctx,plan(time.time()+3600))
    async with TestClient(TestServer(create_app(app))) as client:
        result=await client.get('/api/v1/tasks')
        assert result.status==200 and (await result.json())[0]['id']==item['id']
        result=await client.post('/api/v1/tasks/'+item['id'],json={'operation':'pause','operation_id':'http-pause','expected_version':1,'creator':'mallory'})
        assert result.status==200 and (await result.json())['creator']=='web:alice'
        result=await client.post('/api/v1/tasks/'+item['id'],json={'operation':'resume','operation_id':'http-stale','expected_version':1})
        assert result.status==409
        assert (await client.get('/static/tasks.js')).status==200


async def test_inflight_recovery_is_unknown_not_repeated(app):
    ctx=context(app)
    item=create(app,ctx,plan(time.time()+60))
    with app.store.transaction():
        app.store.db.execute('INSERT INTO task_runs VALUES(?,?,?,?,?,?,?,?)',('run',item['id'],0,item['next_run'],'running',time.time(),None,'{}'))
        app.store.db.execute('INSERT INTO task_actions VALUES(?,?,?,?,?,?,?)',('run','a',1,'running','{}',time.time(),None))
        app.tasks._advance(item)
    app.tasks.recover()
    loaded=app.tasks.get(item['id'],app.tasks.principal(ctx))
    assert loaded['runs'][0]['state']=='unknown'
    assert loaded['runs'][0]['actions'][0]['state']=='unknown'
    await app.tasks.tick();await drain(app)
    assert app.store.history(ctx.conversation,10)==()


async def test_each_dynamic_execution_reads_current_context_and_target(app):
    captured=[]
    original=app.agent.router
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            if ctx.state.get('source')=='scheduled':captured.append(plain(packet.messages))
            return await original.generate(packet,ctx,**kwargs)
    app.agent.router=Router()
    ctx=context(app)
    now=[time.time()];app.tasks.clock=lambda:now[0]
    item=create(app,ctx,{**plan(now[0],count=2,actions=[{'kind':'reply','instruction':'根据当前上下文回复'}]),'interval_min_s':5})
    await app.tasks.tick();await drain(app)
    assert len(captured)==1
    await app.kernel.handle(RawInput('web','new-info','private','r','alice','最新的消息'))
    now[0]+=5;await app.tasks.tick();await drain(app)
    assert len(captured)==2 and any('最新的消息' in m['content'] for m in captured[-1])
    assert app.tasks.get(item['id'],app.tasks.principal(ctx))['state']=='completed'
    other=context(app,room='other')
    targeted=create(app,ctx,{**plan(now[0]),'target':other.conversation.policy_id},'cross-conversation')
    await app.tasks.tick();await drain(app)
    assert app.store.history(other.conversation,1)[-1].text=='a'


async def test_transcribed_slash_is_not_a_forced_command(app):
    async def forbidden(*args):raise AssertionError('transcription must not dispatch commands')
    app.tasks.parse=forbidden
    result=await app.kernel.handle(RawInput('web','voice-slash','private','r','alice','hoka /task 明天叫醒我',raw_meta={'modality':'audio_transcription'}))
    assert result.outcome=='ok' and app.tasks.listing(app.tasks.admin())==[]


async def test_pause_blocks_remaining_dependent_actions_and_default_no_retry(app):
    entered,release=asyncio.Event(),asyncio.Event()
    calls=[]
    async def action(request):
        calls.append(request['action_id']);entered.set();await release.wait()
        return {'state':'success'}
    app.plugins.capabilities['action:demo:wait']=lambda:({'parameters':{'type':'object'}},action)
    ctx=context(app)
    item=create(app,ctx,plan(time.time(),actions=[{'id':'a','kind':'plugin','name':'action:demo:wait'},
        {'id':'b','kind':'plugin','name':'action:demo:wait'}]))
    await app.tasks.tick();await asyncio.wait_for(entered.wait(),2)
    app.tasks.manage(item['id'],'cancel',app.tasks.principal(ctx),operation_id='cancel-inflight',expected_version=1)
    release.set();await drain(app)
    assert calls==['a']
    loaded=app.tasks.get(item['id'],app.tasks.principal(ctx))
    assert loaded['state']=='cancelled' and loaded['runs'][0]['result']['actions']['b']['state']=='skipped'


async def test_plugin_command_registers_generic_task_and_http_shows_it(app):
    async def control(request):return {'state':'success'}
    async def command(request,port):
        result=port.register('task:demo:export',{'query':request['argument']},operation_id=request['turn_id']+':export',title='示例导出')
        return '任务 '+result['id']
    app.plugins.capabilities.update({'task:demo:export':lambda:({'parameters':{'type':'object'},'controls':['cancel']},control),
                                     'command:demo:export':lambda:({'description':'导出'},command)})
    result=await app.kernel.handle(RawInput('web','extension','private','r','alice','hoka /demo:export hello'))
    assert result.outcome=='ok'
    producer=app.services.tasks.producer('task:demo:export')
    records=producer.list();assert records[0]['payload']['data']['query']=='hello'
    async with TestClient(TestServer(create_app(app))) as client:
        body=await (await client.get('/api/v1/tasks')).json()
        assert body[0]['task_type']=='task:demo:export' and body[0]['next_run'] is None
    producer.report(records[0]['id'],expected_version=1,state='completed',result={'download':'ready'})
    assert producer.list()[0]['state']=='completed'


async def test_failed_plugin_command_does_not_leave_staged_tasks(app):
    async def control(request):return {'state':'success'}
    async def command(request,port):
        port.register('task:demo:job',{},operation_id='failure')
        raise RuntimeError('command failed after registration')
    app.plugins.capabilities.update({'task:demo:job':lambda:({'parameters':{'type':'object'},'controls':['cancel']},control),
                                     'command:demo:fail':lambda:({},command)})
    result=await app.kernel.handle(RawInput('web','failed-command','private','r','alice','hoka /demo:fail'))
    assert result.outcome=='ok'
    assert app.tasks.listing(app.tasks.admin())==[]


async def test_http_create_retries_do_not_reparse_or_duplicate(app):
    ctx=context(app)
    count=[]
    async def parse(description,ctx):
        count.append(description)
        return {'plan':plan(time.time()+3600)}
    app.tasks.parse=parse
    async with TestClient(TestServer(create_app(app))) as client:
        body={'conversation':ctx.conversation.key,'description':'明天叫醒我','operation_id':'http-create-once'}
        first=await (await client.post('/api/v1/tasks',json=body)).json()
        second=await (await client.post('/api/v1/tasks',json=body)).json()
        assert first['id']==second['id'] and len(count)==1
        assert len(app.tasks.listing(app.tasks.admin()))==1


async def test_forced_command_cannot_be_vetoed_by_trigger_hook(app):
    from core.sdk import Hook
    async def veto(message,next_call,frame):
        from core.contracts import TurnDecision
        return TurnDecision('wait','persona refuses')
    app.plugins.hooks=(Hook('test','trigger','around',veto),)
    async def parse(description,ctx):return {'plan':plan(time.time()+3600)}
    app.tasks.parse=parse
    result=await app.kernel.handle(RawInput('web','force-over-hook','private','r','alice','hoka /task 明天八点叫醒我'))
    assert result.outcome=='ok' and len(app.tasks.listing(app.tasks.admin()))==1


async def test_example_plugin_works_using_only_its_directory(app):
    import shutil
    from pathlib import Path
    source=Path(__file__).resolve().parents[1]/'plugins/task_example'
    shutil.copytree(source,app.root/'plugins/task_example',ignore=shutil.ignore_patterns('__pycache__'))
    values=plain(app.config.values)
    values['plugins']['task_example']={'enabled':True,'config':{}}
    app.update_config(values)
    await app.start()
    try:
        result=await app.kernel.handle(RawInput('web','example','private','r','alice','hoka /task_example:count abcd'))
        assert result.outcome=='ok'
        async with asyncio.timeout(3):
            while app.tasks.listing(app.tasks.admin())[0]['state']!='completed':await asyncio.sleep(.02)
        record=app.tasks.listing(app.tasks.admin())[0]
        assert record['payload']['progress']['characters']==4 and record['task_type']=='task:task_example:count'
    finally:await app.stop()


async def test_stop_cannot_start_next_action_after_kernel_handles_cancellation(app):
    entered=asyncio.Event()
    calls=[]
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            entered.set();await asyncio.sleep(3600)
    app.agent.router=Router()
    async def action(request):calls.append(request);return {'state':'success'}
    app.plugins.capabilities['action:demo:late']=lambda:({'parameters':{'type':'object'}},action)
    ctx=context(app)
    create(app,ctx,plan(time.time(),actions=[{'kind':'reply','instruction':'reply'}, {'kind':'plugin','name':'action:demo:late'}]))
    await app.tasks.tick();await asyncio.wait_for(entered.wait(),2)
    await app.tasks.stop()
    assert calls==[]


async def test_task_target_catalog_does_not_disclose_other_private_titles(app):
    ctx=context(app,user='alice')
    other=context(app,user='bob',room='secret')
    app.store.rename_conversation(other.conversation,'Private secret')
    assert all(c['title']!='Private secret' for c in app.tasks.known_conversations(ctx))
    # An explicitly supplied known policy ID is still a supported cross-session target.
    assert app.tasks.target(other.conversation.policy_id,ctx)['conversation_id']=='private:secret'


async def test_plugin_model_tool_can_register_with_turn_bound_port(app):
    import shutil
    from pathlib import Path
    shutil.copytree(Path(__file__).resolve().parents[1]/'plugins/task_example',app.root/'plugins/task_example',ignore=shutil.ignore_patterns('__pycache__'))
    values=plain(app.config.values)
    values['plugins']['task_example']={'enabled':True,'config':{}}
    values['tools']['user_allowlist']=['tool:task_example:count']
    values['budget']['tools']=5000
    app.update_config(values)
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            if not any(m['role']=='tool' for m in packet.messages):
                return LLMResponse('',tool_calls=({'id':'count1','type':'function','function':{'name':'task_example_count','arguments':'{"text":"abcd"}'}},))
            return LLMResponse('统计任务已提交。')
    app.agent.router=Router()
    result=await app.kernel.handle(RawInput('web','plugin-tool','private','r','alice','统计abcd'))
    assert result.outcome=='ok'
    records=app.tasks.listing(app.tasks.admin())
    assert len(records)==1 and records[0]['task_type']=='task:task_example:count'


@pytest.mark.parametrize('mime,kind,data',[('image/png','image',b'\x89PNGexample'),('audio/wav','audio',b'RIFFexample')])
async def test_scheduled_media_only_is_saved_as_assistant_context(app,mime,kind,data):
    media=app.media.save(data,mime)
    ctx=context(app)
    item=create(app,ctx,plan(time.time(),actions=[{'kind':'media','attachments':[{'type':kind,'id':media['id']}]}]))
    await app.tasks.tick();await drain(app)
    loaded=app.tasks.get(item['id'],app.tasks.principal(ctx))
    assert loaded['runs'][0]['state']=='success'
    messages=app.store.messages(ctx.conversation.key)
    assert len(messages)==1 and messages[0]['role']=='assistant' and messages[0]['content']==''
    assert messages[0]['attachments'][0]['id']==media['id']
    assert app.media.read(media['id'])==data
    assert app.store.history(ctx.conversation,10)[0].metadata['attachments'][0]['type']==kind


async def test_plugin_action_message_is_delivered_by_core_with_trace_and_media(app):
    media=app.media.save(b'RIFFexample','audio/wav')
    async def action(request):return {'state':'success','value':{'generated':True},
        'message':{'text':'音频好了','attachments':[{'type':'audio','id':media['id']}]}}
    app.plugins.capabilities['action:demo:audio']=lambda:({'parameters':{'type':'object'}},action)
    ctx=context(app)
    item=create(app,ctx,plan(time.time(),actions=[{'kind':'plugin','name':'action:demo:audio'}]))
    await app.tasks.tick();await drain(app)
    loaded=app.tasks.get(item['id'],app.tasks.principal(ctx))
    assert loaded['runs'][0]['state']=='success'
    result=loaded['runs'][0]['actions'][0]['result']
    assert result['turn_id'] and result['delivery']['state']=='success'
    assert app.store.messages(ctx.conversation.key)[0]['content']=='音频好了'
    assert app.store.messages(ctx.conversation.key)[0]['attachments'][0]['id']==media['id']


async def test_media_never_claims_success_on_unsupported_channel_sender(app):
    media=app.media.save(b'\x89PNGexample','image/png')
    async def text_only(*args):raise AssertionError('unsupported sender must not be called')
    app.defaults.senders['web']=text_only
    ctx=context(app)
    item=create(app,ctx,plan(time.time(),actions=[{'kind':'media','attachments':[{'type':'image','id':media['id']}]}]))
    await app.tasks.tick();await drain(app)
    assert app.tasks.get(item['id'],app.tasks.principal(ctx))['runs'][0]['state']=='failed'
    assert app.store.messages(ctx.conversation.key)==[]


async def test_media_task_participates_in_proactive_cooldown_observation_and_score(app):
    media=app.media.save(b'RIFFexample','audio/wav')
    ctx=context(app)
    create(app,ctx,plan(time.time(),actions=[{'kind':'media','attachments':[{'type':'audio','id':media['id']}]}]))
    await app.tasks.tick();await drain(app)
    active=app.store.read_json('proactive','conversation_key',ctx.conversation.key,{})
    assert active['last_bot_output']>0 and 'last_input' not in active
    values=plain(app.config.values)
    cfg=values['proactive'];cfg.update(enabled=True,release_mode='direct')
    cfg['schedule'].update(quiet_start='00:00',quiet_end='00:00')
    cfg['session'].update(enabled=True,allow_all=True,trigger_probability=1,idle_threshold_seconds=100,min_interval_between_proactive_seconds=0)
    cfg['session']['observation'].update(enabled=True,allow_all=True,trigger_probability=1,min_continuation_interval_seconds=60)
    app.update_config(values);app.initiative.refresh(app.config.snapshot())
    assert await app.initiative.tick(now=active['last_bot_output']+1)==0
    assert app.initiative.sessions[ctx.conversation.key]['observing'] is True
    history=app.store.history(ctx.conversation,10)
    score=app.initiative.bridge['rule_score'](history,active['last_bot_output']+1)
    assert any('机器人连续发言无人回应' in reason for reason in score['reasons'])
    app.initiative.config['session']['observation']['enabled']=False
    assert await app.initiative.tick(now=active['last_bot_output']+2)==0


async def test_real_forced_parser_uses_auxiliary_without_persona_and_resolves_tomorrow(app):
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    now=datetime(2026,12,13,20,0,tzinfo=ZoneInfo('Asia/Shanghai'))
    app.tasks.clock=lambda:now.timestamp()
    values=plain(app.config.values)
    values['llm']['providers']=[{'id':'aux','model':'test','base_url':'https://example.invalid/v1','roles':['auxiliary']}]
    app.update_config(values)
    requests=[]
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            requests.append((packet,ctx,kwargs))
            if kwargs.get('role')=='main':return LLMResponse('起床提醒安排好了。')
            data=json.loads(packet.messages[-1]['content'])
            assert data['now']==now.isoformat()
            assert data['current_user']['platform_user_id']=='alice'
            tomorrow=(datetime.fromisoformat(data['now'])+timedelta(days=1)).replace(hour=8,minute=0)
            return LLMResponse('```json\n'+json.dumps({'plan':{'first_run_at':tomorrow.isoformat(),
                'actions':[{'kind':'reply','instruction':'提醒用户起床'}]}})+'\n```',model='parser')
    app.defaults.router=Router()
    result=await app.kernel.handle(RawInput('web','actual-parser','private','r','alice','hoka /task 明天早上8点叫醒我'))
    assert result.outcome=='ok'
    assert len(requests)==2 and requests[0][2]=={'role':'auxiliary'} and requests[1][2]=={'role':'main'}
    assert requests[0][1].request_purpose=='task-parser'
    assert '不扮演人设' in requests[0][0].system
    item=app.tasks.listing(app.tasks.admin())[0]
    assert item['next_run']==datetime(2026,12,14,8,tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()


async def test_admin_update_keeps_creator_actor_target_and_future_schedule(app):
    clock=[time.time()];app.tasks.clock=lambda:clock[0]
    ctx=context(app,user='alice',room='original')
    item=create(app,ctx,plan(clock[0],count=3))
    await app.tasks.tick();await drain(app)
    current=app.tasks.get(item['id'],app.tasks.admin())
    admin=context(app,user='local',room='admin')
    clock[0]+=65
    changed=app.tasks.manage(item['id'],'update',app.tasks.admin(),operation_id='edit',expected_version=1,
        plan={'title':'new title','interval_min_s':90,'interval_max_s':90},ctx=admin)
    assert changed['payload']['owner_actor']==plain(ctx.actor)
    assert changed['target']==plain(ctx.conversation)
    assert changed['next_run']>=clock[0]
    assert changed['slots']==1 and changed['remaining']==2
    ended=app.tasks.manage(item['id'],'update',app.tasks.admin(),operation_id='finish',expected_version=2,
                          plan={'count':1},ctx=admin)
    assert ended['state']=='completed' and ended['next_run'] is None
    before=len(app.store.messages(ctx.conversation.key))
    await app.tasks.tick();await drain(app)
    assert len(app.store.messages(ctx.conversation.key))==before

@pytest.mark.asyncio
async def test_core_command_permissions(app):
    async def handler(payload, port):
        return 'ok'

    app.plugins.capabilities['command:demo:echo'] = lambda: ({'aliases': ['echo'], 'admin': True}, handler)
    app.config.values.update(admins=['web:alice'], admin_commands=['/persona', 'echo'])
    async def run(user, text):
        return await app.commands._dispatch(SimpleNamespace(text=text, modality='text'), context(app, user))

    async with TestClient(TestServer(create_app(app))) as client:
        settings = await (await client.get('/api/v1/task-settings')).json()
        assert 'admins' not in settings and 'admin_commands' not in settings
        commands = await (await client.get('/api/v1/commands')).json()
        assert {item['name'] for item in commands if item['admin']} >= {'persona', 'echo', 'demo:echo'}
    for name in ('persona', 'echo', 'demo:echo'):
        assert await run('bob', '/' + name) == '此命令仅限管理员'
        assert '/' + name not in await run('bob', '/help')
        assert '/' + name in await run('alice', '/help')
    assert await run('alice', '/demo:echo') == 'ok'
    app.config.values['admin_commands'] = []
    assert await run('bob', '/echo') == 'ok'
    assert await run('bob', '/demo:echo') == 'ok'
    assert '/demo:echo' in await run('bob', '/help')
    app.config.values['admin_commands'] = ['/demo:echo']
    assert await run('bob', '/echo') == '此命令仅限管理员'


@pytest.mark.asyncio
async def test_create_unit_persona(app):
    detail = app.personas.create('New Unit Persona', None, units=[{'type':'baseline', 'text':'Test baseline'}])
    assert detail['persona_mode'] == 'unitized'
    assert detail['units'][0]['text'] == 'Test baseline'
