import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location('napcat_host', HERE / 'host.py')
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


@pytest.fixture(autouse=True)
def isolated_personas(tmp_path, monkeypatch):
    # Integration tests must not depend on the user's editable persona files.
    from core.services.persona import PersonaRegistry
    import core.bootstrap
    default = yaml.safe_load((host.ROOT / 'config.example.yaml').read_text('utf-8'))['persona']['default']
    root = tmp_path / 'personas'
    for pid in {default, 'tomori'}:
        folder = root / pid
        folder.mkdir(parents=True)
        (folder / 'persona.yaml').write_text(yaml.safe_dump({'id':pid,'name':pid,'version':'1','aliases':[],'trigger_names':[pid]}), 'utf-8')
        (folder / 'A_test.md').write_text('保持简短自然回复。', 'utf-8')
        (folder / 'soul.md').write_text('', 'utf-8')
    monkeypatch.setattr(core.bootstrap, 'PersonaRegistry', lambda ignored: PersonaRegistry(root))


def adapter(config=None):
    app = SimpleNamespace(config=SimpleNamespace(values={'plugins': {'napcatqq': {
        'enabled': True, 'config': config or {}}}}))
    return host.NapCat(app)


def event(mid=1, message=None, **kw):
    return dict(post_type='message', self_id=100, user_id=200, group_id=300,
                message_id=mid, message=message or [], **kw)


def test_triggers_and_duplicates():
    bot = adapter({'trigger_words': ['真白']})
    assert bot.decode(event(message=[{'type':'text','data':{'text':'真白你好'}}])).raw_meta['napcat_wake']
    assert bot.decode(event()) is None
    raw = bot.decode(event(2, '[CQ:at,qq=100]你好[CQ:image,file=a,url=https://example.com/a.png]'))
    assert raw.raw_meta['napcat_wake'] and len(raw.attachments) == 1
    assert bot.decode(event(3, '[CQ:at,qq=999]')).raw_meta['napcat_wake'] is False
    assert bot.decode(event(4, user='unused', message=[{'type':'text','data':{'text':'hi'}}]))


def test_qq_conversation_names_and_stable_keys():
    from core.contracts import conversation_of
    bot = adapter()
    first = bot.decode(dict(event(),group_name='测试群'))
    second = bot.decode(dict(event(2),group_name='测试群',user_id=201))
    assert conversation_of(first) == conversation_of(second)
    assert first.raw_meta['conversation_title'] == 'QQ · 群聊 测试群（300）'
    private = bot.decode(dict(event(3),group_id=None,sender={'nickname':'测试用户'}))
    assert private.raw_meta['conversation_title'] == 'QQ · 私聊 测试用户（200）'
    assert conversation_of(private) != conversation_of(first)


def test_sender_identity_cache_and_group_isolation():
    bot = adapter({'poke_cooldown':0})
    bot.decode(event(message='我叫什么',sender={'nickname':'FloatingLight233','card':'群内名片'},group_name='测试群'))
    poke = dict(post_type='notice',sub_type='poke',self_id=100,user_id=200,target_id=100,group_id=300)
    raw = bot.decode(poke)
    assert raw.raw_meta['qq_sender']['display_name'] == '群内名片'
    assert raw.raw_meta['qq_sender']['nickname'] == 'FloatingLight233'
    assert raw.raw_meta['qq_sender']['group_name'] == '测试群'
    assert bot.decode(dict(poke,group_id=301)).raw_meta['qq_sender']['display_name'] == '未知昵称'
    bot.decode(event(2,'你好',sender={'nickname':'新昵称','card':''}))
    assert bot.decode(poke).raw_meta['qq_sender']['display_name'] == '新昵称'


@pytest.mark.asyncio
async def test_poke_without_cached_name_uses_member_api():
    bot = adapter()
    calls = []
    async def call(action, params):
        calls.append((action,params))
        return {'nickname':'平台昵称','card':'群名片'}
    bot.call = call
    poke = dict(post_type='notice',sub_type='poke',self_id=100,user_id=200,target_id=100,group_id=300)
    await bot.enrich_poke(poke)
    assert calls == [('get_group_member_info',{'user_id':200,'group_id':300})]
    assert bot.decode(poke).raw_meta['qq_sender']['display_name'] == '群名片'


def test_poke_target_and_cooldown():
    bot = adapter()
    e = dict(post_type='notice', sub_type='poke', self_id=100, user_id=200, target_id=999, group_id=300)
    assert bot.decode(e) is None
    e['target_id'] = 100
    assert bot.decode(e).raw_meta['poke']
    assert bot.decode(e) is None


def test_whitelist_text_and_legacy():
    assert host.whitelist('300\r\n 301\n\n') == ['300', '301']
    assert host.whitelist(['300', '301']) == ['300', '301']
    bot = adapter({'groups':'300\n301', 'users':'200\n201'})
    assert bot.decode(event()) is not None
    assert bot.decode(dict(event(2), group_id=999)) is None
    assert bot.decode(dict(event(3), group_id=None, user_id=201)) is not None
    assert bot.decode(dict(event(4), group_id=None, user_id=999)) is None
    bot = adapter({'trigger_words':'真白\n小白'})
    assert bot.decode(event(message='小白你好')).raw_meta['napcat_wake']
    assert not bot.decode(event(2, '白')).raw_meta['napcat_wake']


def test_receive_logging(caplog):
    bot = adapter()
    with caplog.at_level('INFO', logger='napcatqq'):
        bot.log_received(dict(event(message='你好\n世界[CQ:image,file=secret-url]'),
                              sender={'card':'小明'}, group_name='测试群'))
    assert all(s in caplog.text for s in ('接收', '300', '200', '小明', '测试群', '你好', '[image]'))
    assert 'secret-url' not in caplog.text


def test_token_sources(monkeypatch, caplog):
    monkeypatch.setenv('NAPCAT_TEST_TOKEN', 'from-environment')
    assert adapter({'token_env':'NAPCAT_TEST_TOKEN'}).token() == 'from-environment'
    assert adapter({'access_token':'direct-value','token_env':'NAPCAT_TEST_TOKEN'}).token() == 'direct-value'
    assert adapter({'token_env':'legacy~value'}).token() == 'legacy~value'
    assert 'legacy~value' not in caplog.text
    assert '已兼容使用' in caplog.text


@pytest.mark.asyncio
async def test_auth_rejection_is_logged(caplog):
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    async def reject(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({'status':'failed','retcode':1403,'message':'authentication failed'})
        await ws.close(code=1008)
        return ws
    server = web.Application()
    server.router.add_get('/', reject)
    async with TestServer(server) as endpoint:
        bot = adapter({'ws_url':str(endpoint.make_url('/')).replace('http://','ws://'), 'access_token':'test-value'})
        task = asyncio.create_task(bot.connect())
        try:
            async with asyncio.timeout(3):
                while '连接被拒绝' not in caplog.text:
                    await asyncio.sleep(.01)
            assert '1403' in caplog.text and 'test-value' not in caplog.text
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_sender_and_media(caplog):
    caplog.set_level('INFO', logger='napcatqq')
    bot = adapter({'at_reply': True, 'poke_reply': True})
    calls = []
    async def call(action, params):
        calls.append((action, params))
        return {'message_id': 987}
    bot.call = call
    raw = bot.decode(event(message=[{'type':'at','data':{'qq':'100'}}]))
    ctx = SimpleNamespace(raw=raw)
    result = await bot.sender(SimpleNamespace(text='[CQ:at,qq=999]', quote=None), ctx, 0)
    assert result.status == 'delivered'
    assert [p['type'] for p in calls[0][1]['message']] == ['reply', 'at', 'text']
    assert calls[1][0] == 'group_poke'
    assert 'NapCatQQ 发送' in caplog.text and '300' in caplog.text and '999' in caplog.text
    await bot.send_media('private', '200', 'base64://abc', kind='record')
    assert calls[-1][1]['message'][0]['type'] == 'record'
    await bot.send_media('group', '300', 'a.gif', emoji=True)
    assert calls[-1][1]['message'][0]['data']['sub_type'] == 1
    async def timeout(*args):
        raise TimeoutError()
    bot.call = timeout
    assert (await bot.sender(SimpleNamespace(text='hi',quote=None),ctx,0)).status == 'unknown'


@pytest.mark.asyncio
async def test_ws_echo_routing():
    bot = adapter()
    class Socket:
        closed = False
        async def send_json(self, value):
            bot.pending[value['echo']].set_result({'status':'ok','retcode':0,'data':{'message_id':7}})
    bot.ws = Socket()
    assert (await bot.call('send_private_msg', {}))['message_id'] == 7
    assert not bot.pending


@pytest.mark.asyncio
async def test_kernel_end_to_end(tmp_path, monkeypatch):
    # Isolated DB/config; never touches the user's database or configuration.
    from core.bootstrap import Application
    from core.contracts import TrustedInvocation, conversation_of
    config = yaml.safe_load((host.ROOT / 'config.example.yaml').read_text('utf-8'))
    config['plugins'] = {'napcatqq': {'enabled': True, 'config': {'at_reply': True, 'vision_provider': 'vision'}}}
    config['llm']['providers'] = [{'id':'vision','model':'vision-test','base_url':'https://example.com/v1', 'key_env':'NAPCAT_TEST_KEY'}]
    monkeypatch.setenv('NAPCAT_TEST_KEY', 'test-only')
    config['trigger']['random_probability'] = 0
    path = tmp_path / 'config.yaml'
    path.write_text(yaml.safe_dump(config, allow_unicode=True), 'utf-8')
    from core.contracts import LLMResponse
    packets = []
    personas = []
    class Router:
        async def generate(self, packet, ctx, **kw):
            packets.append(packet)
            personas.append(ctx.persona.id)
            return LLMResponse('你好，图片里是一只猫。', model='fake')
    import httpx
    requests = []
    def respond(request):
        requests.append(__import__('json').loads(request.content))
        return httpx.Response(200, json={'choices':[{'message':{'content':'一只猫'}}]})
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    app = Application(host.ROOT, config_path=path, db_path=tmp_path / 'test.sqlite3', router=Router())
    async def manual_adapter():
        pass
    monkeypatch.setattr(app.hosts, 'start', manual_adapter)
    bot = host.NapCat(app)
    host.install_persona(app, bot)
    app.defaults.senders['napcatqq'] = bot.sender
    host.install_vision(app, bot)
    sent = []
    async def call(action, params):
        sent.append((action, params))
        return {'message_id': len(sent)}
    bot.call = call
    try:
        raw = bot.decode(event(message=[{'type':'at','data':{'qq':'100'}}, {'type':'text','data':{'text':'你好'}},
            {'type':'image','data':{'url':'https://example.com/cat.png'}},
            {'type':'image','data':{'url':'https://example.com/dog.png'}}],sender={'nickname':'FloatingLight233','card':'测试名片'},group_name='测试群'))
        result = await app.kernel.handle(raw, invocation=TrustedInvocation('user','deny'))
        assert result.outcome == 'ok', result.error
        assert sent and sent[0][0] == 'send_group_msg'
        assert result.committed
        stored_history=app.store.history(conversation_of(raw),10)
        assert stored_history[0].metadata['message_id']==raw.message_id
        assert 'image' in stored_history[0].metadata['types']
        assert len(requests[0]['messages'][0]['content']) == 2  # text + default 1 image
        assert any('一只猫' in str(m['content']) for m in packets[0].messages)
        assert any('FloatingLight233' in str(m['content']) and '测试名片' in str(m['content']) for m in packets[0].messages)
        assert personas[-1] == app.config.values['persona']['default']
        from aiohttp.test_utils import TestClient, TestServer
        async with TestClient(TestServer(host.create_web_app(app))) as client:
            response = await client.get('/api/v1/plugins')
            items = await response.json()
            item = next(i for i in items if i['id'] == 'napcatqq')
            props = item['config_schema']['properties']
            for key in ('trigger_words','groups','users'):
                assert props[key]['x-line-separated'] is True and props[key]['maxLength'] > 200
            assert '默认人格' in props['persona']['enum'] and 'tomori' in props['persona']['enum']
            saved = dict(item['config'], groups='300\n301', users='200\n201', trigger_words='真白\n小白', persona='tomori')
            response = await client.put('/api/v1/plugins', json={'id':'napcatqq','enabled':True,'config':saved})
            assert response.status == 200, await response.text()
        poke = bot.decode(dict(post_type='notice',sub_type='poke',self_id=100,user_id=200,target_id=100,group_id=300))
        result = await app.kernel.handle(poke, invocation=TrustedInvocation('user','deny'))
        assert result.outcome == 'ok', result.error
        assert personas[-1] == 'tomori'
        assert any('FloatingLight233' in str(m['content']) for m in packets[-1].messages)
        assert any('[QQ 发言者' in str(m['content']) for m in packets[-1].messages)
    finally:
        await app.stop()
        app.close()


@pytest.mark.asyncio
async def test_core_http_websocket_lifecycle(tmp_path, caplog):
    import copy
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from core.bootstrap import Application
    from core.http import create_app
    from core.contracts import LLMResponse
    caplog.set_level('INFO', logger='napcatqq')
    sockets, requests = [], asyncio.Queue()
    async def websocket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        sockets.append(ws)
        async for msg in ws:
            data = __import__('json').loads(msg.data)
            await requests.put(data)
            await ws.send_json({'status':'ok','retcode':0,'echo':data['echo'],'data':{'message_id':900}})
        return ws
    mock = web.Application()
    mock.router.add_get('/', websocket)
    async with TestServer(mock) as napcat:
        config = yaml.safe_load((host.ROOT / 'config.example.yaml').read_text('utf-8'))
        config['plugins'] = {'napcatqq': {'enabled':False,'config':{
            'ws_url':str(napcat.make_url('/')).replace('http://','ws://'), 'trigger_words':'测试词'}}}
        config['llm']['providers'] = []
        config['memory']['enabled'] = False
        path = tmp_path / 'config.yaml'
        path.write_text(yaml.safe_dump(config, allow_unicode=True), 'utf-8')
        class Router:
            async def generate(self, packet, ctx, **kw):
                return LLMResponse('测试回复', model='fake')
        app = Application(host.ROOT, config_path=path, db_path=tmp_path / 'db.sqlite3', router=Router())
        async def until(predicate):
            async with asyncio.timeout(5):
                while not predicate():
                    await asyncio.sleep(.02)
        try:
            async with TestClient(TestServer(create_app(app))):
                assert not sockets
                values = copy.deepcopy(app.config.values)
                values['plugins']['napcatqq']['enabled'] = True
                app.update_config(values)
                await until(lambda: len(sockets) == 1)
                await sockets[-1].send_json(event(message='测试词你好'))
                request = await asyncio.wait_for(requests.get(), 5)
                assert request['action'] == 'send_group_msg'
                assert request['params']['group_id'] == 300
                assert request['params']['message'][-1]['data']['text'] == '测试回复'
                await sockets[-1].send_json(event(2, '[CQ:at,qq=100]你好'))
                await asyncio.wait_for(requests.get(), 5)
                values = copy.deepcopy(app.config.values)
                values['plugins']['napcatqq']['enabled'] = False
                app.update_config(values)
                await until(lambda: not app.hosts.instances)
                assert 'napcatqq' not in app.defaults.senders
                values['plugins']['napcatqq']['enabled'] = True
                app.update_config(values)
                await until(lambda: len(sockets) == 2)
            assert not app.hosts.instances and app.hosts.task is None
            assert all(s in caplog.text for s in ('已连接','接收','300','200','测试词你好','测试回复'))
        finally:
            await app.stop()
            app.close()
