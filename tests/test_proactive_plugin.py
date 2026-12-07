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
    h = host(app, {'private': {'enabled':True, 'trigger_probability':1, 'idle_threshold_seconds':0, 'min_interval_between_proactive_seconds':0, 'observation':{'enabled':False}}})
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
    h=host(app, {'private':{'enabled':True,'trigger_probability':0,'observation':{'enabled':True,'trigger_probability':1}}})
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
