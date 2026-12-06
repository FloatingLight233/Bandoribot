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


def test_receive_logging(caplog):
    bot = adapter()
    with caplog.at_level('INFO', logger='napcatqq'):
        bot.log_received(dict(event(message='你好\n世界[CQ:image,file=secret-url]'),
                              sender={'card':'小明'}, group_name='测试群'))
    assert all(s in caplog.text for s in ('接收', '300', '200', '小明', '测试群', '你好', '[image]'))
    assert 'secret-url' not in caplog.text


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
    from core.contracts import TrustedInvocation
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
            {'type':'image','data':{'url':'https://example.com/dog.png'}}]))
        result = await app.kernel.handle(raw, invocation=TrustedInvocation('user','deny'))
        assert result.outcome == 'ok', result.error
        assert sent and sent[0][0] == 'send_group_msg'
        assert result.committed
        assert len(requests[0]['messages'][0]['content']) == 2  # text + default 1 image
        assert any('一只猫' in str(m['content']) for m in packets[0].messages)
        assert personas[-1] == app.config.values['persona']['default']
        from aiohttp.test_utils import TestClient, TestServer
        async with TestClient(TestServer(host.create_web_app(app))) as client:
            response = await client.get('/api/v1/plugins')
            items = await response.json()
            item = next(i for i in items if i['id'] == 'napcatqq')
            props = item['config_schema']['properties']
            assert props['groups']['type'] == 'string' and props['groups']['maxLength'] > 200
            assert '默认人格' in props['persona']['enum'] and 'tomori' in props['persona']['enum']
            saved = dict(item['config'], groups='300\n301', users='200\n201', persona='tomori')
            response = await client.put('/api/v1/plugins', json={'id':'napcatqq','enabled':True,'config':saved})
            assert response.status == 200, await response.text()
        poke = bot.decode(dict(post_type='notice',sub_type='poke',self_id=100,user_id=200,target_id=100,group_id=300))
        result = await app.kernel.handle(poke, invocation=TrustedInvocation('user','deny'))
        assert result.outcome == 'ok', result.error
        assert personas[-1] == 'tomori'
    finally:
        await app.stop()
        app.close()
