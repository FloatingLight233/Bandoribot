import pytest
from core.contracts import ConversationKey
from test_proactive_plugin import app, host
from conftest import raw


@pytest.mark.asyncio
async def test_response_gates_and_random_quote(app,caplog):
    import logging
    caplog.set_level(logging.INFO,logger='bandoribot.proactive_reply')
    host(app, {'dialogue':{'group_reply_enabled':True,'allow_all':True,'group_probability':1,'quote_random':True}})
    async def allow(message): return {'action':'send'}
    app.plugins.capabilities['expression:proactive_planner']()['judge']=allow
    quotes=[]
    original=app.defaults.senders['cli']
    async def sender(part, ctx, index):
        quotes.append(part.quote)
        return await original(part,ctx,index)
    app.defaults.senders['cli']=sender
    incoming=raw('ordinary message',kind='group')
    result=await app.kernel.handle(incoming)
    assert result.outcome=='ok', app.store.trace(result.turn_id)
    conv=ConversationKey('default','cli','group','group:one')
    rows=app.store.messages(conv.key)
    assert rows[-1]['role']=='assistant'
    assert quotes and quotes[0]==incoming.message_id
    logs=[r.getMessage() for r in caplog.records if r.name=='bandoribot.proactive_reply']
    assert any('群聊概率接话' in r and '触发回复' in r and '\033[31m' in r for r in logs)
    assert any('回复结果' in r for r in logs)
    host(app, {'dialogue':{'private_enabled':False}})
    result=await app.kernel.handle(raw('/persona list'))
    assert result.outcome=='ok'


@pytest.mark.asyncio
async def test_weak_and_commands(app):
    host(app, {'dialogue':{'weak_enabled':True,'weak_users':['alice'],'weak_probability':0}})
    assert (await app.kernel.handle(raw('hello'))).outcome!='ok'
    assert (await app.kernel.handle(raw('/persona list'))).outcome=='ok'


@pytest.mark.asyncio
async def test_filter_and_context(app):
    host(app, {'dialogue':{'group_probability':0,'filter_enabled':True,'sensitive_words':'secret=masked'}})
    assert (await app.kernel.handle(raw('bystander',kind='group',uid='bob'))).outcome!='ok'
    # Explicit trigger using a prefix from core policy.
    app.config.values['trigger']['prefixes']=['!']
    result=await app.kernel.handle(raw('!secret',kind='group'))
    assert result.outcome=='ok', app.store.trace(result.turn_id)
    rows=app.store.messages(ConversationKey('default','cli','group','group:one').key)
    assert 'masked' in rows[-1]['content']
    assert 'secret' in next(r['content'] for r in reversed(rows) if r['role']=='user')


@pytest.mark.asyncio
async def test_explicit_wake_cannot_bypass_weak_gate(app):
    from core.contracts import TurnDecision
    from core.sdk import Hook
    host(app, {'dialogue':{'weak_enabled':True,'weak_users':['alice'],'weak_probability':0}})
    async def explicit(decision, frame): return TurnDecision('respond','adapter.explicit',1,'mention')
    app.plugins.hooks=tuple(sorted((*app.plugins.hooks,Hook('adapter','trigger','transform',explicit,'post',100)),key=lambda h:(h.phase,h.priority,h.plugin_id)))
    result=await app.kernel.handle(raw('ordinary',kind='group'))
    assert result.outcome!='ok'


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled,whitelist,action,expected',[
    (False,[], 'send',False),(True,['group:other'],'send',False),
    (True,['group:one'],'wait',False),(True,['group:one'],'send',True)])
async def test_group_reply_independent_planner(app,enabled,whitelist,action,expected):
    host(app, {'dialogue':{'group_reply_enabled':enabled,'group_probability':1,'whitelist':whitelist}})
    async def judge(message): return {'action':action}
    app.plugins.capabilities['expression:proactive_planner']()['judge']=judge
    result=await app.kernel.handle(raw('ordinary',kind='group'))
    assert (result.outcome=='ok') is expected


@pytest.mark.asyncio
@pytest.mark.parametrize('blocked', [False,True])
async def test_observation_ignores_cold_switch(app,blocked):
    import json
    await app.kernel.handle(raw())
    row=app.store.db.execute('SELECT * FROM proactive').fetchone()
    state=json.loads(row['payload']); state.update(enabled=True,last_input=1)
    app.store.commit_job('enable-independent',[{'op':'proactive','key':row['conversation_key'],'value':state}])
    cid=json.loads(row['conversation_key'])[3]
    h=host(app, {'private':{'enabled':False,'blacklist':[cid],'observation':{'enabled':True,'allow_all':True,'trigger_probability':1,'blacklist':[cid] if blocked else []}}})
    app.config.values['proactive'].update(enabled=True,quiet_hours=['00:00','00:00'])
    calls=[]
    async def judge(*args): calls.append(args); return {'action':'wait'}
    h.judge=judge
    assert await h.tick(10000)==0
    assert bool(calls) is (not blocked)
    if calls: assert calls[0][-1] is True


@pytest.mark.asyncio
async def test_legacy_response_switches_no_longer_gate_core_trigger(app):
    host(app, {'dialogue':{'group_enabled':False,'private_enabled':False,'group_reply_enabled':False}})
    assert (await app.kernel.handle(raw('hello'))).outcome=='ok'
    assert (await app.kernel.handle(raw('!hello',kind='group'))).outcome=='ok'
    assert (await app.kernel.handle(raw('ordinary',kind='group'))).outcome!='ok'


@pytest.mark.asyncio
async def test_planner_can_take_more_than_five_seconds(app):
    import asyncio
    from core.contracts import ConversationKey
    h=host(app,{'dialogue':{'group_reply_enabled':True,'allow_all':True,'group_probability':1}})
    async def slow(*args):
        await asyncio.sleep(5.1)
        return {'action':'send','reason':'合适接话'}
    app.aux.run=slow
    app.plugins.capabilities['expression:proactive_planner']()['judge']=h.judge_dialogue
    result=await app.kernel.handle(raw('ordinary',kind='group'))
    assert result.outcome=='ok'
    assert not any(t['event']=='plugin.error' for t in app.store.trace(result.turn_id))


@pytest.mark.asyncio
async def test_empty_group_reply_whitelist_never_calls_planner(app):
    host(app,{'dialogue':{'group_reply_enabled':True,'group_probability':1}})
    calls=[]
    async def judge(message): calls.append(message); return {'action':'send'}
    app.plugins.capabilities['expression:proactive_planner']()['judge']=judge
    assert (await app.kernel.handle(raw('ordinary',kind='group'))).outcome!='ok'
    assert not calls
