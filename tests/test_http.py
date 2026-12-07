import asyncio
import copy
from urllib.parse import quote
import pytest
from aiohttp.test_utils import TestClient, TestServer
from core.http import create_app


@pytest.fixture
async def client(app):
    client = TestClient(TestServer(create_app(app)))
    await client.start_server()
    yield client
    await client.close()


async def test_web_chat_config_and_trace(client, app):
    assert (await client.get('/')).status == 200
    for name in ('app.css','app.js'):
        assert (await client.get('/static/'+name)).status == 200
    cfg = await (await client.get('/api/v1/config')).json()
    invalid=copy.deepcopy(cfg['values']);invalid['budget']['total']=0
    assert (await client.put('/api/v1/config',json=invalid)).status==400
    assert app.config.values['budget']['total']==14000
    assert (await client.put('/api/v1/config',json=cfg['values'])).status==200
    conversation = await (await client.post('/api/v1/conversations',json={'title':'Test'})).json()
    cid=conversation['key']
    submitted=await (await client.post('/api/v1/turns',json={'conversation_key':cid,'text':'你好'})).json()
    for _ in range(100):
        result=await (await client.get('/api/v1/turns/'+submitted['turn_id'])).json()
        if result['outcome']!='running': break
        await asyncio.sleep(.005)
    assert result['outcome']=='ok'
    messages=await (await client.get('/api/v1/messages',params={'conversation_key':cid})).json()
    assert len(messages)==2
    assert (await client.get('/api/v1/traces/'+submitted['turn_id'])).status==200
    assert (await client.put('/api/v1/personas/binding',json={'conversation_key':cid,'persona':'真白'})).status==200
    assert (await client.put('/api/v1/plugins',json={'id':'example.llm','enabled':True,'config':{}})).status==200
    assert (await client.post('/api/v1/plugins/reload',json={})).status==200


async def test_origin_and_form_protection(client):
    assert (await client.post('/api/v1/conversations',json={},headers={'Origin':'https://evil.example'})).status==403
    assert (await client.post('/api/v1/conversations',data='title=x')).status==415
    assert (await client.get('/api/v1/status',headers={'Host':'evil.example'})).status==403


async def test_provider_key_error_explains_env_without_echoing_secret(client, app):
    values=copy.deepcopy(app.config.values)
    fake_secret='sk-test-not-a-real-credential'
    values['llm']['providers']=[{'id':'test','model':'test','base_url':'https://unused.example/v1','key_env':fake_secret}]
    response=await client.put('/api/v1/config',json=values)
    assert response.status==400
    body=await response.json()
    assert '第 1 个模型提供商' in body['error']
    assert 'DEEPSEEK_API_KEY' in body['error']
    assert '不能填写 API Key 正文' in body['error']
    assert fake_secret not in str(body)
    assert not app.config.values['llm']['providers']


async def test_numeric_config_error_names_field(client, app):
    values=copy.deepcopy(app.config.values)
    values['budget']['total']=0
    response=await client.put('/api/v1/config',json=values)
    assert response.status==400
    assert '总 token 预算' in (await response.json())['error']


async def test_direct_key_write_only_preserve_replace_clear_and_restart(client,app,monkeypatch):
    from core.config import ConfigManager
    from core.contracts import LLMRequest
    from core.services.llm import OpenAICompatibleProvider
    import httpx
    values=copy.deepcopy(app.config.values)
    first='direct-fake-credential-one'
    second='direct-fake-credential-two'
    values['llm']['providers']=[{'id':'p','model':'m','base_url':'https://unused.example/v1','api_key':first}]
    assert (await client.put('/api/v1/config',json=values)).status==200
    public=await (await client.get('/api/v1/config')).json()
    assert first not in str(public)
    assert public['values']['llm']['providers'][0]['api_key_configured'] is True
    assert 'api_key' not in public['values']['llm']['providers'][0]
    # Saving the masked GET representation or an empty password must preserve the secret.
    public['values']['llm']['providers'][0]['api_key']=''
    assert (await client.put('/api/v1/config',json=public['values'])).status==200
    assert ConfigManager(app.config.path).values['llm']['providers'][0]['api_key']==first
    old=app.config.snapshot()
    public['values']['llm']['providers'][0]['api_key']=second
    assert (await client.put('/api/v1/config',json=public['values'])).status==200
    assert old.values['llm']['providers'][0]['api_key']==first
    assert app.config.values['llm']['providers'][0]['api_key']==second

    authorization=[]
    class Response:
        status_code=200
        def json(self):return {'choices':[{'message':{'content':'ok'}}]}
    class Client:
        def __init__(self,**kwargs):pass
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def post(self,url,**kwargs):
            authorization.append(kwargs['headers']['Authorization']);return Response()
    monkeypatch.setattr(httpx,'AsyncClient',Client)
    monkeypatch.setenv('TEST_KEY_ENV','env-fake-credential')
    endpoint={**app.config.values['llm']['providers'][0],'key_env':'TEST_KEY_ENV'}
    await OpenAICompatibleProvider(endpoint).generate(LLMRequest('m',({'role':'user','content':'hi'},)))
    assert authorization==['Bearer '+second]

    public['values']['llm']['providers'][0].pop('api_key')
    public['values']['llm']['providers'][0]['clear_api_key']=True
    assert (await client.put('/api/v1/config',json=public['values'])).status==200
    assert not app.config.values['llm']['providers'][0].get('api_key')
    assert second not in app.config.path.read_text('utf-8')


async def test_invalid_key_request_never_echoes_credential(client,app):
    values=copy.deepcopy(app.config.values)
    secret='fake-direct-key-with-invalid-newline\n'
    values['llm']['providers']=[{'id':'p','model':'m','base_url':'https://unused.example/v1','api_key':secret}]
    response=await client.put('/api/v1/config',json=values)
    assert response.status==400
    assert 'fake-direct-key' not in await response.text()


async def test_cancel_and_restart_history(client,app):
    app.config.values['llm']['fake_delay']=.2
    cid=(await (await client.post('/api/v1/conversations',json={})).json())['key']
    tid=(await (await client.post('/api/v1/turns',json={'conversation_key':cid,'text':'stop'})).json())['turn_id']
    await asyncio.sleep(.02)
    assert (await client.post('/api/v1/turns/'+tid+'/cancel',json={})).status==200
    await asyncio.sleep(.03)
    result=await (await client.get('/api/v1/turns/'+tid)).json()
    assert result['outcome']=='interrupted'


async def test_persona_default_details_and_edit(client,app):
    listing=await (await client.get('/api/v1/personas')).json()
    tomori=next(p for p in listing if p['id']=='tomori')
    assert set(tomori['trigger_names'])=={'灯','高松灯','tomori'}

    detail=await (await client.get('/api/v1/personas/tomori')).json()
    assert [f['name'] for f in detail['files']]==['A_高松灯.md','soul.md','user.md']
    files={f['name']:f['text'] for f in detail['files']}
    files['user.md']='测试用户设定'
    saved=await client.put('/api/v1/personas/tomori',json={'files':files,'trigger_names':['灯','测试']})
    assert saved.status==200
    body=await saved.json()
    assert body['trigger_names']==['灯','测试']
    assert app.personas.resolve('tomori').user=='测试用户设定'

    changed=await client.put('/api/v1/personas/default',json={'persona':'tomori'})
    assert changed.status==200
    assert app.config.values['persona']['default']=='tomori'
    assert (await (await client.get('/api/v1/personas/default')).json())['default']=='tomori'

    invalid=await client.put('/api/v1/personas/tomori',json={'files':{'../escape.md':'x'}})
    assert invalid.status==400


async def test_create_persona_import_http_and_length_warning(client,app):
    content='测试人格'*4000
    response=await client.post('/api/v1/personas',json={'id':'import_demo','name':'导入测试人格','trigger_names':['导入测试'],
        'files':{'设定.md':content,'user.md':'u'*3000}})
    assert response.status==201
    detail=await response.json()
    assert detail['over_recommended'] and detail['max_user_chars'] is None
    assert app.personas.resolve('import_demo').text==content
    assert len(app.personas.resolve('import_demo').user)==3000
    assert (await client.post('/api/v1/personas',json={'id':'import_demo','name':'重复','files':{'a.md':'duplicate'}})).status==400
    assert (await client.post('/api/v1/personas',json={'name':'恶意路径','files':{'../../escape.md':'x'}})).status==400
    assert app.personas.resolve('import_demo').text==content


async def test_plugin_schema_flow_usage_and_trace_overview(client,app):
    plugins=await (await client.get('/api/v1/plugins')).json()
    prompt=next(p for p in plugins if p['id']=='example.prompt')
    assert prompt['config_schema']['properties']['tone']['enum']==['soft','neutral']
    assert prompt['config']['tone']=='soft'
    assert prompt['attach'][0]['stage']=='prompt.compile'
    invalid=await client.put('/api/v1/plugins',json={'id':'example.prompt','enabled':False,
                                                      'config':{'tone':'loud','enabled':True,'addition':'x'}})
    assert invalid.status==400

    # Produce one Fake-provider turn so the usage summary has real token counts.
    stats_cid=(await (await client.post('/api/v1/conversations',json={'title':'统计会话'})).json())['key']
    stats_tid=(await (await client.post('/api/v1/turns',json={'conversation_key':stats_cid,'text':'统计'})).json())['turn_id']
    for _ in range(120):
        stats_result=await (await client.get('/api/v1/turns/'+stats_tid)).json()
        if stats_result['outcome']!='running': break
        await asyncio.sleep(.01)
    assert stats_result['outcome']=='ok'

    response=await client.put('/api/v1/plugins',json={
        'id':'example.llm','enabled':True,
        'config':{'model':'demo-model','reply':'自定义插件回复'}})
    assert response.status==200
    flow=await (await client.get('/api/v1/flow')).json()
    assert len(flow['stages'])==11
    enabled=next(p for p in flow['plugins'] if p['id']=='example.llm')
    assert enabled['state']=='enabled' and enabled['attach'][0]['stage']=='llm.invoke'

    cid=(await (await client.post('/api/v1/conversations',json={'title':'观测测试'})).json())['key']
    tid=(await (await client.post('/api/v1/turns',json={'conversation_key':cid,'text':'你好'})).json())['turn_id']
    for _ in range(120):
        result=await (await client.get('/api/v1/turns/'+tid)).json()
        if result['outcome']!='running': break
        await asyncio.sleep(.01)
    assert result['outcome']=='ok'
    assert result['committed']['accepted']['text']=='自定义插件回复'

    usage=await (await client.get('/api/v1/usage')).json()
    assert usage['total']['total']>0
    assert any(row['conversation_key']==stats_cid for row in usage['by_conversation'])
    assert any(call['turn_id']==stats_tid for call in usage['calls'])

    traces=await (await client.get('/api/v1/traces')).json()
    row=next(t for t in traces if t['turn_id']==tid)
    assert row['user_text']=='你好'
    assert row['conversation_title']=='观测测试'
    assert 'prompt.compile' in row['stages']
    stats_row=next(t for t in traces if t['turn_id']==stats_tid)
    assert stats_row['tokens']['total']>0
    detail=await (await client.get('/api/v1/traces/'+tid)).json()
    assert any(e.get('event')=='plugin' for e in detail)


async def test_persona_save_preserves_unchanged_bytes(client,app):
    path=app.root/'personas/mashiro/A_仓田真白.md'
    before=path.read_bytes()
    detail=await (await client.get('/api/v1/personas/mashiro')).json()
    files={f['name']:f['text'] for f in detail['files']}
    response=await client.put('/api/v1/personas/mashiro',json={'files':files,'trigger_names':detail['trigger_names']})
    assert response.status==200
    assert path.read_bytes()==before


async def test_conversation_rename_and_delete(client,app):
    cid=(await (await client.post('/api/v1/conversations',json={'title':'旧标题'})).json())['key']
    renamed=await client.put('/api/v1/conversations/'+quote(cid,safe=''),json={'title':'新标题'})
    assert renamed.status==200
    assert (await (await client.get('/api/v1/conversations')).json())[0]['title']=='新标题'

    tid=(await (await client.post('/api/v1/turns',json={'conversation_key':cid,'text':'你好'})).json())['turn_id']
    for _ in range(100):
        result=await (await client.get('/api/v1/turns/'+tid)).json()
        if result['outcome']!='running':
            break
        await asyncio.sleep(.005)
    assert result['outcome']=='ok'
    assert len(app.store.messages(cid))==2

    deleted=await client.delete('/api/v1/conversations/'+quote(cid,safe=''),json={})
    assert deleted.status==200
    assert not app.store.messages(cid)
    assert (await client.get('/api/v1/messages',params={'conversation_key':cid})).status==404
