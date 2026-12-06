import asyncio
from dataclasses import replace
from datetime import datetime
import json
import time
from zoneinfo import ZoneInfo
import pytest
from core.contracts import *
from core.sdk import Hook
from conftest import raw


@pytest.mark.parametrize('mode,expected',[('off','wait'),('shadow','wait'),('on','ok')])
async def test_judge_modes_and_explicit_triggers(app,mode,expected):
    calls=[]
    async def judge(kind,data,ctx):calls.append(kind);return {'action':'respond','reason':'test'}
    app.aux.run=judge;app.config.values['trigger']['judge']['mode']=mode
    assert (await app.kernel.handle(raw('general',kind='group'))).outcome==expected
    assert len(calls)==int(mode!='off')
    calls.clear()
    assert (await app.kernel.handle(raw('!explicit',kind='group'))).outcome=='ok'
    assert not calls


async def test_proactive_optin_quiet_cooldown_and_no_speak(app):
    await app.kernel.handle(raw('hello'))
    conv=conversation_of(raw());state=app.store.read_json('proactive','conversation_key',conv.key,{})
    state.update(enabled=True,idle_seconds=1,last_input=time.time()-2000)
    app.store.commit_job('optin',[{'op':'proactive','key':conv.key,'value':state}])
    now=datetime(2026,12,6,12,0,tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
    settings=app.config.values['proactive'];settings['enabled']=True
    state['last_input']=now-2000
    assert app.initiative.eligible(conv,state,settings,now)
    assert not app.initiative.eligible(conv,{**state,'enabled':False},settings,now)
    quiet=datetime(2026,12,6,2,0,tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
    assert not app.initiative.eligible(conv,state,settings,quiet)
    assert not app.initiative.eligible(conv,{**state,'last_send':now-10},settings,now)
    assert not app.initiative.eligible(conv,{**state,'day':'2026-12-06','count':8},settings,now)
    app.store.commit_job('clock',[{'op':'proactive','key':conv.key,'value':state}])
    calls=[]
    async def no_speak(packet,frame):calls.append(1);return LLMResponse('NO_SPEAK')
    app.plugins.hooks=(Hook('none','llm.invoke','replace',no_speak),)
    before=len(app.store.messages(conv.key))
    assert await app.initiative.tick(now)==0
    assert len(calls)==1
    assert len(app.store.messages(conv.key))==before
    current=app.store.read_json('proactive','conversation_key',conv.key,{})
    assert current.get('count',0)==0 and not current.get('last_send')
    assert current['next_check']==now+settings['backoff_s']


async def test_proactive_source_requires_adapter_and_writes_no_user(app):
    message=replace(raw('主动问候'),source='proactive')
    with pytest.raises(ValueError):await app.kernel.handle(message)
    result=await app.kernel.handle(message,invocation=TrustedInvocation('proactive'))
    assert result.outcome=='ok'
    messages=app.store.messages(conversation_of(message).key)
    assert len(messages)==1 and messages[0]['role']=='assistant' and messages[0]['source']=='proactive'
    stages=[s['stage'] for s in app.store.trace(result.turn_id) if s['event']=='stage']
    assert stages==['context','prompt.compile','llm.invoke','validate','delivery','send','commit']


async def test_proactive_planner_wait_does_not_generate_reply(app):
    conv=conversation_of(raw());app.store.create_conversation(conv)
    now=datetime(2026,12,6,12,0,tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
    app.store.commit_job('state',[{'op':'proactive','key':conv.key,'value':{'enabled':True,'idle_seconds':1,'last_input':now-2000,'actor':'alice'}}])
    app.config.values['proactive'].update(enabled=True,mode='planner')
    calls=[]
    async def planner(kind,data,ctx):calls.append(kind);return {'action':'wait','reason':'not now','wait_seconds':600}
    app.aux.run=planner
    assert await app.initiative.tick(now)==0
    assert calls==['planner']
    assert not app.store.messages(conv.key)


async def test_background_retry_and_restart_recovery(app):
    conv=conversation_of(raw());app.store.create_conversation(conv)
    context=app.management.context(conv.key,'alice')
    with app.store.transaction():jid=app.store.enqueue('extract',app.management.payload(context))
    async def fail(*args):raise RuntimeError('private provider internals')
    app.aux.run=fail
    await app.worker.tick()
    assert next(j for j in app.store.jobs() if j['id']==jid)['attempts']==1
    app.store.db.execute("UPDATE jobs SET state='running' WHERE id=?",(jid,))
    app.worker.start()
    await app.worker.stop()
    assert next(j for j in app.store.jobs() if j['id']==jid)['state']=='pending'


async def test_aux_override_routes_and_records_usage(app):
    providers=[{'id':pid,'model':pid,'base_url':'https://unused.example/v1','key_env':'UNUSED'} for pid in ('main','helper')]
    app.config.values['llm']['providers']=providers;app.config.values['aux']['judge']='helper'
    captured=[]
    class FakeReal:
        async def generate(self,request,endpoint,timeout):
            captured.append(endpoint['id']);return LLMResponse('{"action":"wait"}',usage={'total_tokens':12})
    app.defaults.router.real=FakeReal()
    context=app.management.context((await _conversation(app)).key)
    assert (await app.aux.run('judge',{'text':'hi'},context))['action']=='wait'
    assert captured==['helper']
    assert context.trace[-1]['usage']['total_tokens']==12


async def _conversation(app):
    conv=conversation_of(raw());app.store.create_conversation(conv);return conv


async def test_noncooperative_old_model_cannot_send_after_interrupt(app):
    app.config.values['llm']['providers']=[{'id':'test','model':'test','base_url':'https://unused.example/v1','key_env':'UNUSED'}]
    entered=asyncio.Event()
    class Resistant:
        def __init__(self):self.calls=0
        async def generate(self,*args):
            self.calls+=1
            if self.calls==1:
                entered.set()
                try:await asyncio.sleep(100)
                except asyncio.CancelledError:return LLMResponse('stale output')
            return LLMResponse('new output')
    app.defaults.router.real=Resistant()
    old=asyncio.create_task(app.kernel.handle(raw('old')))
    await entered.wait()
    newer=asyncio.create_task(app.kernel.handle(raw('new')))
    assert (await old).outcome=='interrupted'
    assert (await newer).outcome=='ok'
    messages=app.store.messages(conversation_of(raw()).key)
    assert all(m['content']!='stale output' for m in messages)


async def test_shared_relation_updates_are_not_lost_between_conversations(app):
    app.config.values['identity']['link_mode']='same'
    entered=0;release=asyncio.Event()
    async def sender(part,ctx,index):
        nonlocal entered
        entered+=1
        if entered==2:release.set()
        await release.wait()
        return Receipt('cli',ctx.turn_id,'delivered',1)
    app.defaults.senders['cli']=sender
    results=await asyncio.gather(app.kernel.handle(raw(cid='one')),app.kernel.handle(raw(cid='two')))
    assert all(r.outcome=='ok' for r in results)
    state=app.relationships.current(app.management.context(conversation_of(raw(cid='one')).key,'alice'))
    assert state.familiarity==2


async def test_proactive_limits_are_per_conversation(app):
    now=datetime(2026,12,6,12,0,tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
    for cid,enabled in (('a',True),('b',False)):
        conv=conversation_of(raw(cid=cid));app.store.create_conversation(conv)
        app.store.commit_job(cid,[{'op':'proactive','key':conv.key,'value':{'enabled':enabled,'last_input':now-2000,'idle_seconds':1,'actor':'alice'}}])
    app.config.values['proactive']['enabled']=True
    async def greet(packet,frame):return LLMResponse('你好')
    app.plugins.hooks=(Hook('greet','llm.invoke','replace',greet),)
    assert await app.initiative.tick(now)==1
    assert len(app.store.messages(conversation_of(raw(cid='a')).key))==1
    assert not app.store.messages(conversation_of(raw(cid='b')).key)


async def test_rules_proactive_generation_does_not_advertise_tools(app):
    requests=[]
    class Capture:
        async def generate(self,request,*args):requests.append(request);return LLMResponse('主动问候')
    app.config.values['llm']['providers']=[{'id':'test','model':'test','base_url':'https://unused.example/v1','key_env':'UNUSED'}]
    app.defaults.router.real=Capture()
    result=await app.kernel.handle(replace(raw(),source='proactive'),invocation=TrustedInvocation('proactive'))
    assert result.outcome=='ok' and len(requests)==1 and not requests[0].tools


async def test_scheduler_shutdown_during_proactive_turn_finishes(app):
    conv=conversation_of(raw());app.store.create_conversation(conv)
    app.store.commit_job('shutdown-state',[{'op':'proactive','key':conv.key,'value':{'enabled':True,'last_input':time.time()-2000,'idle_seconds':1,'actor':'alice'}}])
    app.config.values['proactive'].update(enabled=True,quiet_hours=['00:00','00:00'])
    entered=asyncio.Event()
    async def slow(packet,frame):entered.set();await asyncio.sleep(100);return LLMResponse('late')
    app.plugins.hooks=(Hook('slow','llm.invoke','replace',slow,timeout=120),)
    app.initiative.start()
    async with asyncio.timeout(2):await entered.wait()
    async with asyncio.timeout(2):await app.initiative.stop()
    assert not app.store.messages(conv.key)
    assert not app.kernel.active


async def test_commit_substep_transforms_apply_real_bounded_effects(app):
    async def relation(payload,frame):
        return freeze({**plain(payload),'items':[{'affection':5,'trust':3,'familiarity':3}]})
    async def jobs(payload,frame):
        return freeze({**plain(payload),'items':[{**item,'enabled':False} for item in plain(payload)['items']]})
    app.plugins.hooks=(Hook('relation','commit.relation','transform',relation),Hook('jobs','commit.memory','transform',jobs))
    result=await app.kernel.handle(raw())
    assert result.outcome=='ok'
    state=app.relationships.current(app.management.context(conversation_of(raw()).key,'alice'))
    assert (state.affection,state.trust,state.familiarity)==(5,3,3)
    assert not app.store.jobs()
