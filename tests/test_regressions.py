import asyncio
import copy
from dataclasses import replace
import json
import pytest
from core.contracts import *
from core.contracts.validation import validate_contract, schema_for
from core.sdk import Hook
from core.bootstrap import Application
from core.services.llm import ModelRouter, ProviderError, OpenAICompatibleProvider
from conftest import raw


async def test_stage_schema_rejects_malformed_fields(app):
    async def malformed(packet, frame):
        return LLMResponse(text=123)
    app.plugins.hooks=(Hook('bad','llm.invoke','replace',malformed),)
    result=await app.kernel.handle(raw())
    assert result.outcome=='error'
    assert result.error=='ContractViolation'


async def test_cross_conversation_context_rejected(app):
    async def bad(snapshot,frame):
        alien=Message('alien',ConversationKey('default','cli','private','private:alien'),ActorKey('default','cli','someone'),'private')
        return replace(snapshot,history=(alien,))
    app.plugins.hooks=(Hook('bad','context','transform',bad,'post'),)
    assert (await app.kernel.handle(raw())).outcome=='error'


async def test_timeout_circuit_and_reload(app):
    calls=[]
    async def slow(payload,frame):
        calls.append(1)
        await asyncio.sleep(1)
        return payload
    app.plugins.hooks=(Hook('slow','normalize','transform',slow,timeout=.001),)
    for _ in range(4):
        assert (await app.kernel.handle(raw())).outcome=='ok'
    assert len(calls)==3
    app.plugins.generation+=1
    assert (await app.kernel.handle(raw())).outcome=='ok'
    assert len(calls)==4


async def test_around_failure_after_send_does_not_repeat(app):
    sent=[]
    async def sender(part,ctx,index):
        sent.append(index)
        return Receipt('cli','receipt', 'delivered',1)
    async def around(plan,next_call,frame):
        await next_call(plan)
        raise RuntimeError('post-send failure')
    app.defaults.senders['cli']=sender
    app.plugins.hooks=(Hook('around','send','around',around),)
    assert (await app.kernel.handle(raw())).outcome=='ok'
    assert sent==[0]


async def test_restart_reads_history_and_dedupe(app):
    message=raw(mid='persist')
    result=await app.kernel.handle(message)
    assert result.outcome=='ok'
    second=Application(app.root)
    try:
        assert (await second.kernel.handle(message)).outcome=='skipped'
        assert len(second.store.messages(conversation_of(message).key))==2
    finally:
        second.close()


async def test_cancel_during_send_keeps_unknown_receipt(app):
    entered=asyncio.Event()
    async def sender(part,ctx,index):
        entered.set()
        await asyncio.sleep(10)
    app.defaults.senders['cli']=sender
    task=asyncio.create_task(app.kernel.handle(raw()))
    await entered.wait()
    task.cancel()
    result=await task
    assert result.outcome=='interrupted'
    assert result.committed.receipts[0].status=='unknown'


async def test_persona_scope_group_ignores_person_binding(app):
    # Distinct separate-mode PersonKey values can be inspected through the public derivation inputs.
    one, two=conversation_of(raw(cid='a')),conversation_of(raw(cid='b'))
    assert digest([one.key,'alice'])!=digest([two.key,'alice'])
    registry=app.personas
    person=PersonKey('default','shared')
    app.store.bind('person',person.person_id,registry.resolve('mashiro'))
    assert registry.select(app.store,conversation_of(raw(kind='group')),person,'mashiro').id=='mashiro'


async def test_plugin_snapshot_old_turn_keeps_old_hooks(app):
    app.config.values['llm']['fake_delay']=.08
    old=asyncio.create_task(app.kernel.handle(raw()))
    await asyncio.sleep(.02)
    values=copy.deepcopy(app.config.values)
    values['plugins']={'example.llm':{'enabled':True,'config':{}}}
    app.update_config(values)
    assert '演示模式' in (await old).committed.accepted.text
    assert '替换 S6' in (await app.kernel.handle(raw())).committed.accepted.text


async def test_router_fails_explicitly_and_never_uses_fake(app):
    class Broken:
        def __init__(self):self.calls=0
        async def generate(self,*args):
            self.calls+=1
            raise ProviderError('missing_key',False)
    provider=Broken()
    app.defaults.router.real=provider
    app.config.values['llm']['providers']=[{'id':'real','model':'m','base_url':'https://unused/v1','key_env':'MISSING_KEY'}]
    result=await app.kernel.handle(raw())
    assert result.outcome=='error'
    assert not result.committed.receipts
    assert provider.calls==1


def test_invalid_config_never_overwrites_previous(app):
    initial=copy.deepcopy(app.config.values)
    app.update_config(initial)
    before=app.config.path.read_bytes()
    bad=copy.deepcopy(initial);bad['llm']['providers']=[{'id':'p','model':'m','base_url':'https://host/v1','key_env':'raw-key-not-an-env!'}]
    with pytest.raises(Exception):app.update_config(bad)
    assert app.config.path.read_bytes()==before
    assert app.config.values==initial


async def test_golden_wait_trace_path(app):
    result=await app.kernel.handle(raw(kind='group'))
    stages=[e['stage'] for e in app.store.trace(result.turn_id) if e['event']=='stage']
    assert stages==['ingress','normalize','session','trigger','commit']


async def test_history_keeps_whole_turn_with_multiple_segments(app):
    async def generate(packet,frame):
        return LLMResponse('a<split>b<split>c')
    app.plugins.hooks=(Hook('split','llm.invoke','replace',generate),)
    await app.kernel.handle(raw('first'))
    await app.kernel.handle(raw('second'))
    history=app.store.history(conversation_of(raw()),1)
    assert [m.text for m in history]==['second','a','b','c']
    assert len({m.turn_id for m in history})==1


async def test_private_context_cannot_enter_group(app):
    async def bad(snapshot,frame):
        return replace(snapshot,blocks=(ContextBlock('memory','private','hidden',evidence=('test',)),))
    app.plugins.hooks=(Hook('leak','context','transform',bad,'post'),)
    result=await app.kernel.handle(raw('!hi',kind='group'))
    assert result.outcome=='error'


async def test_capability_channel_adapter(app):
    async def sender(part,ctx,index):
        return Receipt('future', 'external-1', 'delivered', 1)
    app.plugins.capabilities['channel:future']=lambda:sender
    result=await app.kernel.handle(raw(channel='future'))
    assert result.outcome=='ok'
    assert result.committed.receipts[0].message_id=='external-1'


async def test_openai_response_usage_details_and_request(monkeypatch):
    import httpx
    captured=[]
    class Response:
        status_code=200
        def json(self):
            return {'choices':[{'message':{'content':'hello'},'finish_reason':'stop'}],
                    'usage':{'prompt_tokens':10,'completion_tokens':2,'total_tokens':12,
                             'prompt_tokens_details':{'cached_tokens':5}}}
    class Client:
        def __init__(self,**kwargs):pass
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def post(self,url,**kwargs):
            captured.append((url,kwargs));return Response()
    monkeypatch.setattr(httpx,'AsyncClient',Client)
    monkeypatch.setenv('PROVIDER_TEST_KEY','testing-key')
    endpoint={'base_url':'https://unused/v1','key_env':'PROVIDER_TEST_KEY','model':'test'}
    response=await OpenAICompatibleProvider().generate(LLMRequest('test',({'role':'user','content':'hi'},)),endpoint,120)
    validate_contract(response)
    assert response.usage['total_tokens']==12
    assert captured[0][0]=='https://unused/v1/chat/completions'
    assert captured[0][1]['json']['stream'] is False
    assert captured[0][1]['headers']['Authorization']=='Bearer testing-key'
