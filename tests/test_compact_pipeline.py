from dataclasses import replace
from types import SimpleNamespace
import pytest
from core.config import DEFAULTS
from core.contracts import MemoryItem, LLMResponse, PromptPacket, RawInput
from core.services.retrieval import score, vectors
from core.services.memory import BuiltinMemory
from core.sdk.reply_protocol import ReplyProtocol
from test_v2 import app


def test_compact_is_independent_and_filters_before_matching(app):
    registry = app.personas
    before = registry.details('hoka')['unit_sets']['unitized']
    units = [
        dict(id='identity',type='baseline',text='鼓手'),
        dict(id='friend',type='resident',text='凪是同班同学',loading='always'),
        dict(id='story',type='event',text='参加了音乐节'),
        dict(id='hidden',type='trait',text='音乐节',known_by=['owner'],loading='always'),
        dict(id='group',type='state',text='仅群聊',scope='scene:group')]
    registry.save('hoka',persona_mode='compact',units=units)
    p = registry.resolve('hoka')
    assert registry.render(p,scene='private',query='你好').unit_ids==('identity','friend')
    r = registry.render(p,scene='group',query='音乐节',budget=1)
    assert 'group' in r.unit_ids and 'story' in r.truncated and 'hidden' not in r.unit_ids
    registry.save('hoka',persona_mode='unitized')
    assert registry.details('hoka')['unit_sets']['unitized']==before
    registry.save('hoka',persona_mode='compact')
    assert len(registry.resolve('hoka').units)==5


@pytest.mark.parametrize('mode',['bigram','bm25','embedding','hybrid'])
def test_match_names_and_fallback(mode,monkeypatch):
    docs={'n':'琴平凪是同班同学','b':'她去过公园'}
    def offline(*a):
        raise ConnectionError()
    monkeypatch.setattr(vectors,'similarities',offline)
    assert score('凪',docs,mode,{'model':'test'})['n']==1
    assert score('她呢',docs,mode,{'model':'test'},previous='琴平凪')['n']>.3
    assert score('我有很长的话要说'*20+'琴平凪',docs,mode,{'model':'test'})['n']>.3


def test_embedding_cache_scope_and_prefix(tmp_path,monkeypatch):
    monkeypatch.setenv('BANDORIBOT_VECTOR_CACHE',str(tmp_path))
    seen=[]
    def encode(texts,cfg,rev):
        seen.extend(texts)
        return [[1.,0.] if '无关' not in t else [0.,1.] for t in texts]
    monkeypatch.setattr(vectors,'encode',encode)
    cfg = DEFAULTS['persona']['embedding']
    for scope in ['a','a','b']:
        result=score('日语',{'a':'日本語','b':'无关'},'embedding',cfg,scope)
        assert result['a']>result['b']
    assert seen.count('passage: 日本語')==2
    assert 'query: 日语' in seen


async def test_confirmation_keeps_identity_and_is_idempotent(app):
    backend = BuiltinMemory(app.store)
    first = MemoryItem('a','t','world',content='喜欢音游',created_at=20,evidence=('m1',))
    update = replace(first,id='b',content='喜欢音乐节奏游戏。',created_at=50,evidence=('m2',))
    for item in [first,update,replace(update,created_at=90)]:
        await backend.upsert(item)
    record, = app.store.memory_list()
    assert record == replace(first,last_confirmed_at=50,evidence=('m1','m2'))
    await backend.upsert(replace(update,id='c',content='不再喜欢音游'))
    assert len(app.store.memory_list())==2


def test_protocol_without_adapter_and_conflicts():
    p = ReplyProtocol()
    p.request_field('x','mood','语气',example='')
    with pytest.raises(ValueError):
        p.request_field('x','mood','重复')
    with pytest.raises(ValueError):
        p.request_field('x','reply','覆盖')
    ctx=SimpleNamespace(turn_id='x')
    packet=PromptPacket('role',({'role':'system','content':'role'},{'role':'user','content':'hi'}),(),'hash')
    assert p.prepare(packet,ctx).messages[-1]==packet.messages[-1]
    assert p.extract(LLMResponse('{"reply":"hi","mood":"happy","extra":42}'),ctx).text=='hi'
    assert p.result('x')=={'reply':'hi','mood':'happy'}
    assert p.result('y') is None


async def test_chat_keeps_task_entry_without_inline_catalog(app):
    result=await app.kernel.handle(RawInput('web','one','private','room','alice','明天八点提醒我'))
    packet=app.kernel.live_prompts[result.turn_id]
    assert '注册插件动作' not in packet['system']
    assert packet['messages'][-1]['content'].endswith('明天八点提醒我')
    if app.config.values['tools']['enabled']:
        tools={d['function']['name']:d['function'] for d in packet['tools']}
        assert 'catalog' in tools['tasks']['parameters']['properties']['operation']['enum']


async def test_import_review_and_conflict(app):
    from aiohttp.test_utils import TestClient, TestServer
    from core.http import create_app
    app.config.values['llm']['providers']=[{'id':'stub','model':'stub','base_url':'https://example.invalid'}]
    async def transcribe(kind,data,ctx):
        assert kind=='transcribe_units' and data['compact'] and data['text']
        return {'units':[{'type':'baseline','text':'提炼后的身份'}]}
    app.aux.run=transcribe
    path='/api/v1/personas/hoka'
    async with TestClient(TestServer(create_app(app))) as client:
        detail=await (await client.get(path)).json()
        for source in ('legacy','unitized'):
            res=await client.post(path+'/transcribe',json={'source':source,'target':'compact','source_version':detail['source_version']})
            assert res.status==200,await res.text()
            units=(await res.json())['units']
            assert app.personas.resolve('hoka').persona_mode==detail['persona_mode']
        body={'persona_mode':'compact','units':units,'source_version':detail['source_version']}
        assert (await client.put(path,json=body)).status==200
        assert (await client.put(path,json=body)).status in (400,409)
        assert app.personas.resolve('hoka').persona_mode=='compact'


def test_remote_embeddings_synthetic(monkeypatch,tmp_path):
    import httpx
    monkeypatch.setenv('BANDORIBOT_VECTOR_CACHE',str(tmp_path))
    def post(url,headers,json,timeout):
        assert url=='https://example.invalid/v1/embeddings'
        assert json['input']==['query: 中文','passage: 日本語']
        return httpx.Response(200,request=httpx.Request('POST',url),json={'data':[
            {'index':1,'embedding':[1,0]},{'index':0,'embedding':[1,0]}]})
    monkeypatch.setattr(httpx,'post',post)
    cfg=dict(DEFAULTS['persona']['embedding'],provider='remote',endpoint='https://example.invalid/v1')
    assert vectors.similarities('中文',{'a':'日本語'},cfg,'isolated')=={'a':1.}


def test_write_fact_boundaries():
    from core.services.memory_confirmation import confirmation
    m = MemoryItem('a','tenant','world',content='用户喜欢打网球',created_at=1,evidence=('a',))
    n = replace(m,id='n',content='用户喜爱打网球。',created_at=10,evidence=('b',))
    assert confirmation(m,n).last_confirmed_at==10
    for different in [replace(n,content='用户不喜欢打网球'),replace(n,tenant_id='elsewhere'),
                      replace(n,content='用户喜欢每周打两次网球'),replace(n,kind='favorite')]:
        assert confirmation(m,different) is None


def test_two_turn_followup_and_plugin_migration():
    from core.sdk import PluginContext
    ctx=PluginContext('old_plugin',{},[],{})
    with pytest.raises(RuntimeError,match='core:reply'):
        ctx.capability('expression:reply_json')
    assert score('然后呢',{'n':'凪是同学'},previous='凪\n她呢')['n']==1


def test_reply_defaults_are_typed_and_scoped():
    broker = ReplyProtocol()
    f = SimpleNamespace(turn_id='sample')
    broker.request_field('sample','tag','tag',example='',default='')
    broker.request_field('sample','target','target',example='',validator=lambda v:v=='U1')
    broker.extract(LLMResponse('{"reply":"ok","target":"U5"}'),f)
    result=broker.result('sample')
    assert result=={'reply':'ok','tag':''}
    result['tag']='invalid'
    assert broker.result('sample')['tag']==''


async def test_repeated_memory_does_not_revive_deleted_row(app):
    m=MemoryItem('same','tenant','world',content='喜欢天气晴朗',evidence=('e1',))
    backend=BuiltinMemory(app.store)
    await backend.upsert(m)
    await backend.delete(m.id)
    await backend.upsert(replace(m,evidence=('e2',)))
    assert not app.store.memory_list()


async def test_persona_two_editors_save_together(app):
    from aiohttp.test_utils import TestClient, TestServer
    from core.http import create_app
    path = '/api/v1/personas/hoka'
    async with TestClient(TestServer(create_app(app))) as client:
        detail = await (await client.get(path)).json()
        sets = detail['unit_sets']
        sets['compact'] = [dict(type='baseline', text='鼓手')]
        sets['unitized'][0]['text'] = '普通身份'
        body = dict(unit_sets=sets, persona_mode='compact', source_version=detail['source_version'])
        res = await client.put(path, json=body)
        assert res.status == 200, await res.text()
        saved = await res.json()
        assert saved['unit_sets']['unitized'][0]['text'] == '普通身份'
        assert saved['unit_sets']['compact'][0]['text'] == '鼓手'
        assert saved['persona_mode'] == 'compact'
        sets['unitized'][0]['text'] = '不应写入'
        sets['compact'] = []
        with pytest.raises(ValueError):
            app.personas.save('hoka', unit_sets=sets)
        assert app.personas.details('hoka')['unit_sets'] == saved['unit_sets']


def test_independent_embedding_and_retrieval_settings(app, monkeypatch):
    from copy import deepcopy
    cfg = deepcopy(DEFAULTS)
    assert cfg['memory']['embedding'] is None
    cfg['memory']['embedding'] = dict(cfg['persona']['embedding'], provider='remote', endpoint='https://example.invalid/v1')
    cfg['memory']['retrieval'].update(algorithm='embedding', vector_limit=1)
    checked = app.config.validate(cfg)
    assert checked['persona']['embedding']['provider'] == 'local'
    assert checked['persona']['retrieval']['vector_limit'] == 8
    monkeypatch.setattr(vectors, 'similarities', lambda *args: {'a': .92, 'b': .91})
    docs = {'a': '琴', 'b': '鼓'}
    scores = score('乐器', docs, 'embedding', cfg['memory']['embedding'], options=cfg['memory']['retrieval'])
    assert scores['a'] and not scores['b']
    cfg['memory']['embedding']['endpoint'] = ''
    with pytest.raises(ValueError):
        app.config.validate(cfg)


def test_compact_resident_overflow_and_relevance(app, monkeypatch):
    registry = app.personas
    rows = [
        dict(id='base', type='baseline', text='鼓手'),
        dict(id='hard', type='boundary', text='尊重隐私'),
        dict(id='pin', type='trait', text='温和', loading='always'),
        dict(id='weak', type='event', text='旅行', priority=1000),
        dict(id='strong', type='speech', text='说话很慢', priority=-1000)]
    registry.save('hoka', persona_mode='compact', units=rows)
    p = registry.resolve('hoka')
    assert set(registry.render(p, resident_tokens=0).unit_ids) == {'base','hard','pin'}
    monkeypatch.setattr('core.services.retrieval.score', lambda *args: {'weak': .4, 'strong': .9})
    result = registry.render(p, query='语速', resident_tokens=0, retrieval={'max_matches':1})
    assert 'strong' in result.unit_ids and 'weak' in result.truncated
    assert 'strong' in registry.render(p, resident_tokens=500).unit_ids


async def test_compact_transcription_limits_and_preview(app):
    from aiohttp.test_utils import TestClient, TestServer
    from core.http import create_app
    app.config.values['llm']['providers']=[{'id':'stub','model':'stub','base_url':'https://example.invalid'}]
    cfg = app.config.values['persona']
    cfg['compact'].update(unit_tokens=12, total_tokens=50, compression_percent=50, resident_tokens=0)
    calls = []
    async def transcribe(kind, data, ctx):
        calls.append(data)
        return {'units':[{'type':'baseline','text':'鼓手' if len(calls)==2 else '鼓手'*10}]}
    app.aux.run = transcribe
    path = '/api/v1/personas/hoka'
    async with TestClient(TestServer(create_app(app))) as client:
        body = {'text':'鼓'*40, 'target':'compact'}
        res = await client.post(path+'/transcribe',json=body)
        assert res.status == 200, await res.text()
        assert len(calls)==2 and calls[0]['total_tokens']==30 and 'feedback' in calls[1]
        res = await client.post(path+'/transcribe',json=body)
        assert res.status in (400,409) and len(calls)==4
        body['target'] = 'unitized'
        assert (await client.post(path+'/transcribe',json=body)).status == 200
        assert 'unit_tokens' not in calls[-1]
        rows = [dict(id='base',type='baseline',text='身份'),dict(id='voice',type='speech',text='慢')]
        for mode, expected in [('compact',['base']),('unitized',['base','voice'])]:
            res = await client.post(path+'/preview',json={'persona_mode':mode,'units':rows})
            assert (await res.json())['render']['unit_ids']==expected
