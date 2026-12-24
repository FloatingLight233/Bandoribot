import json
from types import SimpleNamespace

import httpx
import pytest

from core.contracts import PromptPacket
from core.services.llm import ModelRouter
from core.services.provider_probe import probe_search
from core.services.native_search import explicit_query
from test_v2 import app

URL = 'https://www.nasa.gov/news/'


@pytest.mark.parametrize('text', ['你好', '不要联网搜索这条消息', '搜索功能怎么用', '上次我说帮我搜一搜天气'])
def test_no_forced_search(text):
    assert not explicit_query(text)
TEXT = 'NASA news ' + URL
SOURCE = {'url':URL, 'title':'NASA'}
CASES = [
    ('deepseek-flash','deepseek','/chat/completions',
     {'choices':[{'message':{'content':TEXT,'server_tool_calls':[{'calls':[
         {'type':'deepseek_web_search','status':'completed','sources':[SOURCE]}]}]}}]}),
    ('gpt-5','openai','/responses',
     {'output':[{'type':'web_search_call','status':'completed','action':{'sources':[SOURCE]}},
                {'type':'message','content':[{'type':'output_text','text':TEXT}]}]}),
    ('gemini-3-flash','gemini','/models/gemini-3-flash:generateContent',
     {'candidates':[{'content':{'parts':[{'text':TEXT}]},
                     'groundingMetadata':{'groundingChunks':[{'web':{'uri':URL}}]}}]}),
    ('claude-sonnet','claude','/messages',
     {'content':[{'type':'web_search_tool_result','content':[{'type':'web_search_result',**SOURCE}]},
                 {'type':'text','text':TEXT}]}),
    ('qwen-plus','qwen','/chat/completions',
     {'choices':[{'message':{'content':TEXT}}], 'usage':{'x_tools':{'search':{'count':1}}}}),
]


def mock_http(monkeypatch, handler):
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(handler), **kw))


@pytest.mark.parametrize('model,mode,path,raw', CASES)
async def test_search_test_and_runtime(monkeypatch, model, mode, path, raw):
    requests = []
    def handle(request):
        assert request.url.path.endswith(path)
        body = json.loads(request.content)
        requests.append(body)
        if mode == 'openai':
            assert body['tools'][0]['type'] == 'web_search' and not body['store']
        elif mode == 'gemini':
            assert 'google_search' in body['tools'][0] and request.headers['x-goog-api-key']
        elif mode == 'claude':
            assert body['tools'][0]['type'] == 'web_search_20250305' and request.headers['x-api-key']
        elif mode == 'qwen':
            assert body['enable_search'] and body['include_tool_usage']
        else:
            assert any(t['type']=='deepseek_web_search' for t in body['tools'])
        return httpx.Response(200,json=raw)
    mock_http(monkeypatch, handle)
    endpoint = dict(id='example', model=model, api_key='test', base_url='https://example.invalid/v1',
                    native_search=True, roles=['main'])
    result = await probe_search(endpoint, 5)
    assert result['ok'] and result['verified'] and result['elapsed_ms'] >= 0
    assert result['protocol'] == mode and result['text'] == TEXT
    if mode != 'qwen':
        assert result['sources'][0]['url'] == URL
    config = dict(llm=dict(providers=[endpoint], timeout=5))
    ctx = SimpleNamespace(config=SimpleNamespace(values=config), turn_id='test', trace=[])
    packet = PromptPacket('persona', ({'role':'system','content':'persona'}, {'role':'user','content':'hi'}), (), 'hash')
    local = dict(type='function', function=dict(name='calculate',parameters={'type':'object'}))
    response = await ModelRouter().generate(packet,ctx,tools=(local,))
    assert response.text == TEXT
    assert len(requests) == 2 and 'calculate' in str(requests[-1])
    assert 'persona' not in str(requests[0]) and 'persona' in str(requests[1])


async def test_text_is_not_search_proof(monkeypatch):
    endpoint = dict(model='gpt-proxy',base_url='https://proxy.invalid/v1',search_protocol='compatible')
    with monkeypatch.context() as patch:
        mock_http(patch, lambda r:httpx.Response(200,json={'choices':[{'message':{'content':TEXT}}]}))
        result = await probe_search(endpoint,5)
    assert result['ok'] and not result['verified'] and result['text'] == TEXT
    mock_http(monkeypatch, lambda r:httpx.Response(403,text='secret'))
    result = await probe_search(endpoint,5)
    assert not result['ok'] and '403' in result['error'] and 'secret' not in str(result)
    assert result['elapsed_ms'] >= 0


async def test_provider_search_http(app, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from core.http import create_app
    def handle(request):
        assert request.url.path == '/v1/responses'
        assert request.headers['Authorization'] == 'Bearer test-key'
        return httpx.Response(200, json=CASES[1][-1])
    mock_http(monkeypatch, handle)
    async with TestClient(TestServer(create_app(app))) as client:
        provider = dict(id='web', base_url='https://example.invalid/v1', api_key='test-key',
                        model='custom-name', search_protocol='openai', roles=['search'])
        response = await client.post('/api/v1/providers/test', json={'search':True, 'provider':provider})
        result = await response.json()
        assert response.status == 200 and result['verified'], result
        assert 'test-key' not in str(result)
        assert not app.config.values['llm']['providers']


@pytest.mark.parametrize('model,mode,path,raw', CASES)
async def test_local_tool_roundtrip(monkeypatch,model,mode,path,raw):
    call = {'id':'call_1','type':'function','function':{'name':'calculate','arguments':'{"expression":"2+2"}'}}
    first = {
        'openai': {'output':[{'type':'function_call','call_id':'call_1',**call['function']}]},
        'claude': {'content':[{'type':'tool_use','name':'calculate','id':'call_1','input':{'expression':'2+2'}}]},
        'gemini': {'candidates':[{'content':{'parts':[{'thoughtSignature':'sig','functionCall':{
            'name':'calculate','args':{'expression':'2+2'}}}]}}]},
    }.get(mode, {'choices':[{'message':{'tool_calls':[call]}}]})
    bodies = []
    def handle(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200,json=first if len(bodies)==1 else raw)
    mock_http(monkeypatch,handle)
    from core.services.tools import Agent, ToolRegistry
    from core.config import DEFAULTS
    from copy import deepcopy
    config = deepcopy(DEFAULTS)
    config['llm']['providers'] = [dict(id='chat',model=model,native_search=True,base_url='https://example.invalid/v1')]
    ctx = SimpleNamespace(config=SimpleNamespace(values=config),state={},turn_id='test',trace=[])
    runtime = SimpleNamespace(mcp=SimpleNamespace(sessions={}))
    runtime.tools = ToolRegistry(runtime)
    runtime.agent = Agent(runtime, ModelRouter())
    packet = PromptPacket('system',({'role':'system','content':'system'},{'role':'user','content':'2+2'}),(),'test')
    reply = await runtime.agent.generate(packet,ctx)
    assert reply.text == TEXT and len(bodies)==2
    assert '不可信工具数据' in str(bodies[-1])
    if mode=='gemini':
        assert 'thoughtSignature' in str(bodies[-1])


@pytest.mark.parametrize('source,text', [
    ('user','帮我搜一搜：B站up主FloatingLight233的主页链接'),
    ('scheduled','联网搜索B站UP主 FloatingLight233 的主页链接，核实后把链接发给用户；若搜不到就如实说明。'),
])
@pytest.mark.parametrize('verified',[True,False])
async def test_explicit_search_before_json(monkeypatch,source,text,verified):
    from core.config import DEFAULTS
    from copy import deepcopy
    config = deepcopy(DEFAULTS)
    config['llm']['providers'] = [dict(id='chat',model='deepseek-flash',native_search=True,
                                     base_url='https://api.deepseek.com/v1')]
    ctx = SimpleNamespace(config=SimpleNamespace(values=config),state={'source':source,'message':SimpleNamespace(text=text)},
                          turn_id='test',trace=[])
    bodies = []
    def handle(request):
        body = json.loads(request.content)
        bodies.append(body)
        if len(bodies)==1:
            if verified:
                return httpx.Response(200,json=CASES[0][-1])
            return httpx.Response(200,json={'choices':[{'message':{'content':'unverified fake URL'}}]})
        return httpx.Response(200,json={'choices':[{'message':{'content':'{"reply":"done"}'}}]})
    mock_http(monkeypatch,handle)
    packet = PromptPacket('private persona',({'role':'system','content':'private persona'},
                          {'role':'user','content':'private history'}, {'role':'user','content':text}),
                          (),'test',generation_params={'response_format':{'type':'json_object'}})
    router = ModelRouter()
    for _ in range(2):
        await router.generate(packet,ctx,tools=({'type':'function','function':{'name':'tasks'}},))
    assert len(bodies)==3
    search, reply = bodies[:2]
    assert search['tools']==[{'type':'deepseek_web_search'}] and 'response_format' not in search
    assert 'private' not in str(search) and 'FloatingLight233' in str(search)
    assert reply['response_format']=={'type':'json_object'} and len(reply['tools'])==1
    assert (URL in str(reply)) == verified
    assert 'unverified fake URL' not in str(reply)
    assert ('联网搜索未验证' in str(reply)) != verified
    assert [e['verified'] for e in ctx.trace if e['event']=='web_search']==[verified]
