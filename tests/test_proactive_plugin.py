import importlib.util
from pathlib import Path
import json
import pytest
from conftest import raw
import shutil
from core.bootstrap import Application


@pytest.fixture
def app(tmp_path):
    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root/'personas', tmp_path/'personas')
    shutil.copytree(root/'plugins/proactive_reply', tmp_path/'plugins/proactive_reply')
    instance = Application(tmp_path)
    instance.config.values['budget']['total'] = 100000
    yield instance
    instance.close()



def host(app, config=None):
    values = app.config.values.copy()
    values['plugins'] = {**values['plugins'], 'proactive_reply': {'enabled': True, 'config': config or {}}}
    app.update_config(values)
    path = Path(__file__).resolve().parents[1]/'plugins/proactive_reply/host.py'
    spec = importlib.util.spec_from_file_location('proactive_test_host', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module.Host(app)


@pytest.mark.asyncio
async def test_takeover(app):
    host(app)
    assert await app.initiative.tick() == 0


def test_wait_validation(app):
    with pytest.raises(ValueError):
        host(app, {'group': {'observation': {'min_wait_seconds': 100}}})


@pytest.mark.asyncio
async def test_filters_and_send(app):
    await app.kernel.handle(raw())
    row = app.store.db.execute('SELECT * FROM proactive').fetchone()
    state = json.loads(row['payload']); state.update(enabled=True, last_input=1)
    app.store.commit_job('enable-test', [{'op':'proactive','key':row['conversation_key'],'value':state}])
    h = host(app, {'private': {'enabled':True, 'allow_all':True, 'trigger_probability':1, 'idle_threshold_seconds':0, 'min_interval_between_proactive_seconds':0, 'observation':{'enabled':False}}})
    app.config.values['proactive'].update(enabled=True,quiet_hours=['00:00','00:00'])
    calls=[]
    async def judge(*args): calls.append(args); return {'action':'send'}
    h.judge=judge
    h.config['private']['blacklist']=[json.loads(row['conversation_key'])[3]]
    assert await h.tick() == 0
    assert not calls
    h.config['private']['blacklist']=[]
    assert await h.tick() == 1
    assert len(calls)==1
    h.config['private']['max_consecutive_bot_messages']=1
    assert await h.tick() == 0


@pytest.mark.asyncio
async def test_model_selection_is_snapshot_only(app):
    h = host(app, {'judge_model_id':'judge-id'})
    app.config.values['llm']['providers'] = [{'id':'judge-id'}]
    seen=[]
    async def run(kind, data, ctx):
        seen.append(ctx.config.values['aux']['planner'])
        return {'action':'wait','wait_seconds':20}
    app.aux.run=run
    from core.contracts import ConversationKey
    decision=await h.judge(ConversationKey('default','cli','private','one'),{},[],100,True)
    assert decision['action']=='wait' and seen==['judge-id']
    assert app.config.values['aux']['planner']==''


@pytest.mark.asyncio
async def test_disabled_plugin_restores_core(app):
    host(app)
    values=app.config.values.copy()
    values['plugins']={}
    app.update_config(values)
    assert not any(i['id']=='proactive_reply' and i['state']=='enabled' for i in app.plugins.items)
    assert await app.initiative.tick()==0


@pytest.mark.asyncio
async def test_observation_wait_and_activity_change(app):
    await app.kernel.handle(raw())
    row=app.store.db.execute('SELECT * FROM proactive').fetchone()
    key=row['conversation_key']; state=json.loads(row['payload'])
    state.update(enabled=True,last_input=1)
    app.store.commit_job('observe-enable',[{'op':'proactive','key':key,'value':state}])
    h=host(app, {'private':{'enabled':True,'allow_all':True,'trigger_probability':0,'observation':{'enabled':True,'allow_all':True,'trigger_probability':1}}})
    app.config.values['proactive'].update(enabled=True,quiet_hours=['00:00','00:00'])
    calls=[]
    async def wait(*args): calls.append(args); return {'action':'wait','wait_seconds':120}
    h.judge=wait
    assert await h.tick(10000)==0
    assert len(calls)==1 and calls[0][-1] is True
    assert h.sessions[key]['next']==10120
    assert await h.tick(10010)==0 and len(calls)==1
    async def changed(*args):
        app.store.commit_job('new-activity',[{'op':'proactive','key':key,'value':dict(state,last_input=10120)}])
        return {'action':'send'}
    h.judge=changed
    assert await h.tick(10120)==0


@pytest.mark.asyncio
async def test_generic_service_owner_and_restore(app):
    from core.plugins import PluginManager
    from core.services.proactive import InitiativeScheduler
    from types import SimpleNamespace
    root=app.root/'plugins'
    for pid in ('custom_scheduler', 'another_scheduler'):
        path=root/pid; path.mkdir()
        (path/'manifest.yaml').write_text(f"id: {pid}\nversion: '1.0'\napi_version: 1\nentry: plugin.py:register\nhost_entry: host.py:create_host\nreplaces_services: [proactive]\n",encoding='utf-8')
        (path/'plugin.py').write_text('def register(ctx): pass',encoding='utf-8')
        (path/'host.py').write_text('def create_host(app): pass',encoding='utf-8')
    registry=PluginManager(root)
    registry.reload({'custom_scheduler':{'enabled':True}})
    assert registry.service_owners=={'proactive':'custom_scheduler'}
    scheduler=InitiativeScheduler(SimpleNamespace(plugins=registry, store=None, config=app.config))
    assert await scheduler.tick()==0
    with pytest.raises(ValueError,match='Conflicting service'):
        registry.reload({pid:{'enabled':True} for pid in ('custom_scheduler','another_scheduler')})
    assert registry.service_owners=={'proactive':'custom_scheduler'}
    registry.reload({})
    assert registry.service_owners=={}


def test_service_declarations_rejected(app):
    from core.plugins import PluginManager
    path=app.root/'plugins/bad'; path.mkdir()
    (path/'plugin.py').write_text('def register(ctx): pass',encoding='utf-8')
    for declaration in ('replaces_services: [unknown]','replaces_services: proactive','replaces_services: [proactive]'):
        (path/'manifest.yaml').write_text("id: bad\nversion: '1.0'\napi_version: 1\n"+declaration,encoding='utf-8')
        with pytest.raises(ValueError): PluginManager(app.root/'plugins').reload({})


@pytest.mark.asyncio
@pytest.mark.parametrize('source,observing', [('冷场主动回复',False),('发言后观察',True),('群聊概率接话',False)])
async def test_planner_console_logs_are_red_and_redacted(app,caplog,source,observing):
    import logging
    from core.contracts import ConversationKey
    from core.observability import register_secrets
    h=host(app)
    register_secrets(['test-planner-secret-value'])
    async def run(*args): return {'action':'wait','reason':'等待 test-planner-secret-value\n用户接话','wait_seconds':25}
    app.aux.run=run
    with caplog.at_level(logging.INFO,logger='bandoribot.proactive_reply'):
        await h.judge(ConversationKey('default','web','group','group:one'),{},[],100,observing,source=source)
    records=[r.getMessage() for r in caplog.records if r.name=='bandoribot.proactive_reply']
    assert len(records)==2 and all(r.startswith('\033[31m') and r.endswith('\033[0m') for r in records)
    assert all(source in r for r in records)
    assert 'planner 开始规划' in records[0] and 'planner 规划结果' in records[1]
    assert 'wait' in records[1] and '25' in records[1]
    assert 'test-planner-secret-value' not in ''.join(records)
    assert '[REDACTED]' in records[1]
    assert '\n' not in records[1]


@pytest.mark.asyncio
async def test_planner_failure_has_console_result(app,caplog):
    import logging
    from core.contracts import ConversationKey
    h=host(app,{'judge_model_id':'removed-provider'})
    with caplog.at_level(logging.INFO,logger='bandoribot.proactive_reply'):
        with pytest.raises(ValueError):
            await h.judge(ConversationKey('default','web','private','private:one'),{},[],100,False)
    assert any('planner 规划失败' in r.getMessage() and 'removed-provider' in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_planner_own_deadline_is_reported_as_timeout(app,caplog):
    import asyncio, logging
    from core.contracts import ConversationKey
    h=host(app,{'planner_timeout_s':1})
    async def slow(*args):
        await asyncio.sleep(10)
        return {'action':'send'}
    app.aux.run=slow
    with caplog.at_level(logging.INFO,logger='bandoribot.proactive_reply'):
        with pytest.raises(TimeoutError):
            await h.judge(ConversationKey('default','web','group','group:one'),{},[],100,False)
    records=[r.getMessage() for r in caplog.records]
    assert any('planner 规划超时' in r for r in records)
    assert not any('planner 规划结果' in r or 'planner 规划取消' in r for r in records)


@pytest.mark.asyncio
async def test_planner_latest_image_interest_and_history_limit(app,monkeypatch):
    import httpx
    from dataclasses import replace
    from core.contracts import Attachment, conversation_of
    h=host(app,{'judge_model_id':'judge','planner_vision_provider':'vision','planner_interest':.9})
    first=replace(raw('old image',kind='group'),attachments=(Attachment('image','old','https://example.com/old.png'),))
    newest=replace(raw('new image',kind='group'),attachments=(Attachment('image','new','https://example.com/new.png'),))
    other=replace(raw('other image',kind='group',cid='other'),attachments=(Attachment('image','other','https://example.com/other.png'),))
    for message in (first,newest,other): await app.kernel.handle(message)
    app.config.values['llm']['providers']=[{'id':'judge','model':'text'}, {'id':'vision','model':'vision','base_url':'https://example.com/v1','api_key':'dummy-image-key'}]
    requests=[]
    def respond(request):
        import json
        requests.append(json.loads(request.content))
        return httpx.Response(200,json={'choices':[{'message':{'content':'图片中一只猫正在睡觉'}}]})
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs: original(transport=httpx.MockTransport(respond),**kwargs))
    captured=[]
    async def run(kind,data,ctx): captured.append(data); return {'action':'wait','reason':'观察'}
    app.aux.run=run
    conv=conversation_of(newest)
    from core.contracts import Message, ActorKey
    history=[Message(str(i),conv,ActorKey('default','cli','alice'),'x'*2500) for i in range(40)]
    for _ in range(2): await h.judge(conv,{},history,100,False)
    assert len(requests)==1
    content=requests[0]['messages'][0]['content']
    assert len([part for part in content if part['type']=='image_url'])==1
    assert content[-1]['image_url']['url']=='https://example.com/new.png'
    assert captured[0]['latest_image']['status']=='described'
    assert '猫' in captured[0]['latest_image']['description']
    assert captured[0]['reply_interest']==.9
    assert len(captured[0]['history'])==30 and all(len(m['text'])==2000 for m in captured[0]['history'])
    h.config['planner_images']=False
    assert (await h.describe_latest_image(conv,app.config.values,'judge'))['status']=='disabled'
    assert len(requests)==1


@pytest.mark.asyncio
async def test_planner_image_failure_is_explicit(app):
    from core.contracts import ConversationKey, Attachment
    h=host(app)
    conv=ConversationKey('default','web','private','private:one')
    app.plugins.capabilities['expression:proactive_planner']()['images'][conv.key]=('image-id',Attachment('image','one','https://example.com/image.png'))
    result=await h.describe_latest_image(conv,app.config.values,'missing')
    assert result['status']=='unavailable' and '不要编造' in result['note']


@pytest.mark.asyncio
@pytest.mark.parametrize('observing', [False,True])
@pytest.mark.parametrize('core_permission', [None,False])
async def test_plugin_ignores_core_switches_and_uses_own_limits(app,observing,core_permission,caplog):
    import logging
    await app.kernel.handle(raw())
    row=app.store.db.execute('SELECT * FROM proactive').fetchone()
    state=json.loads(row['payload']); state.update(last_input=1)
    if core_permission is not None: state['enabled']=core_permission
    app.store.commit_job('independent-switch',[{'op':'proactive','key':row['conversation_key'],'value':state}])
    h=host(app,{'private':{'enabled':not observing,'allow_all':True,'trigger_probability':1,'idle_threshold_seconds':0,'min_interval_between_proactive_seconds':0,'observation':{'enabled':observing,'allow_all':True,'trigger_probability':1}},'schedule':{'quiet_start':'00:00','quiet_end':'00:00','timezone':'UTC','daily_cap':1}})
    app.config.values['proactive'].update(enabled=False,quiet_hours=['00:00','23:59'],daily_cap=1)
    calls=[]
    async def judge(*args): calls.append(args); return {'action':'send'}
    h.judge=judge
    import time
    now=time.time()
    assert await h.tick(now)==1
    assert calls[0][-1] is observing
    with caplog.at_level(logging.INFO,logger='bandoribot.proactive_reply'):
        assert await h.tick(now+2)==0
    assert any('达到每日主动上限' in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_plugin_quiet_hours_and_timezone_validation(app,caplog):
    import logging
    await app.kernel.handle(raw())
    h=host(app,{'private':{'enabled':True,'allow_all':True},'schedule':{'quiet_start':'23:00','quiet_end':'09:00','timezone':'UTC'}})
    from datetime import datetime,timezone
    now=datetime(2026,12,9,1,tzinfo=timezone.utc).timestamp()
    with caplog.at_level(logging.INFO,logger='bandoribot.proactive_reply'):
        assert await h.tick(now)==0
        assert await h.tick(now+1)==0
    assert sum('处于静默时段' in r.getMessage() for r in caplog.records)==1
    with pytest.raises(Exception): host(app,{'schedule':{'timezone':'No/Such_Zone'}})


@pytest.mark.asyncio
@pytest.mark.parametrize('observing', [False,True])
@pytest.mark.parametrize('channel,whitelist,allow_all,blacklist,expected',[
    ('web',[],False,[],False),
    ('web',['1084876401'],False,[],False),
    ('web',['private:1084876401'],False,[],True),
    ('web',[],True,[],True),
    ('web',[],True,['private:1084876401'],False),
    ('napcatqq',['1084876401'],False,[],True),
])
async def test_strict_background_lists_before_planner(app,observing,channel,whitelist,allow_all,blacklist,expected):
    app.defaults.senders['napcatqq']=app.defaults.senders['cli']
    await app.kernel.handle(raw('hello',cid='1084876401',channel=channel))
    policy={'enabled':True,'trigger_probability':1,'whitelist':whitelist,'blacklist':blacklist,'allow_all':allow_all}
    cfg={'enabled':False,'observation':policy} if observing else dict(policy,idle_threshold_seconds=0,observation={'enabled':False})
    h=host(app,{'private':cfg,'schedule':{'quiet_start':'00:00','quiet_end':'00:00'}})
    calls=[]
    async def judge(*args): calls.append(args); return {'action':'wait'}
    h.judge=judge
    import time
    assert await h.tick(time.time()+100)==0
    assert bool(calls) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize('repeated', ['新曲练习，比聊天更让人开心哦♪','新曲的练习，比聊天更让人开心哦！'])
@pytest.mark.parametrize('deduplicate',[False,True])
async def test_repeated_proactive_reply_stops_before_delivery_and_pauses(app,repeated,deduplicate):
    from core.contracts import LLMResponse
    from core.sdk import Hook
    import time
    h=host(app,{'deduplicate_replies':deduplicate,'private':{'enabled':True,'allow_all':True,'idle_threshold_seconds':0,'trigger_probability':1,'min_interval_between_proactive_seconds':0,'observation':{'enabled':False}},'schedule':{'quiet_start':'00:00','quiet_end':'00:00'}})
    app.plugins.capabilities['expression:proactive_planner']()['recent_replies']=h.recent_replies
    text=['新曲练习，比聊天更让人开心哦♪']
    async def respond(packet,frame): return LLMResponse(text[0])
    delivered=[]
    async def delivery(plan,frame): delivered.append(frame.turn_id)
    app.plugins.hooks=(*app.plugins.hooks,Hook('test','llm.invoke','replace',respond),Hook('test','delivery','observe',delivery,'post',9999))
    assert (await app.kernel.handle(raw('hello'))).outcome=='ok'
    delivered.clear();text[0]=repeated
    calls=[]
    async def judge(*args): calls.append(args);return {'action':'send'}
    h.judge=judge
    if not deduplicate:
        assert await h.tick(time.time()+100)==1
        assert delivered
        return
    assert await h.tick(time.time()+100)==0
    assert not delivered
    assert await h.tick(time.time()+1000)==0
    assert len(calls)==1
    assert any('duplicate_activity' in session for session in h.sessions.values())


@pytest.mark.asyncio
async def test_normal_user_can_request_same_text(app):
    from core.contracts import LLMResponse
    from core.sdk import Hook
    h=host(app)
    app.plugins.capabilities['expression:proactive_planner']()['recent_replies']=h.recent_replies
    async def respond(packet,frame): return LLMResponse('用户要求的重复内容')
    app.plugins.hooks=(*app.plugins.hooks,Hook('test','llm.invoke','replace',respond))
    assert (await app.kernel.handle(raw('first'))).outcome=='ok'
    assert (await app.kernel.handle(raw('repeat'))).outcome=='ok'
