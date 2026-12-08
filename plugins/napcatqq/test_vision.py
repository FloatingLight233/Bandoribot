import importlib.util
from pathlib import Path
from types import SimpleNamespace

import httpx
import json
import pytest
from core.contracts import RawInput, Attachment, ContextSnapshot, BudgetPlan, StageSpec, TurnDecision

spec = importlib.util.spec_from_file_location('napcat_vision_test_host', Path(__file__).with_name('host.py'))
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


def setup(provider=''):
    values = {'plugins':{'napcatqq':{'enabled':True,'config':{'vision_provider':provider,'trigger_words':['wake']}}},
              'llm':{'providers':[{'id':'vision','model':'test','base_url':'https://example.com/v1','api_key':'dummy'}]},
              'budget':{'dynamic':3000}}
    async def original(decision,ctx):
        return ContextSnapshot((),(),BudgetPlan(10000,1000,{}))
    app=SimpleNamespace(config=SimpleNamespace(values=values),defaults=SimpleNamespace(context=original),
                        kernel=SimpleNamespace(stages=(StageSpec('context',object,object,True,(),original),)))
    bot=host.NapCat(app)
    host.install_vision(app,bot)
    raw=RawInput('napcatqq','image-message','group','123','789','看图',
                 attachments=(Attachment('image','image-id','https://example.com/image.png'),))
    ctx=SimpleNamespace(raw=raw,config=app.config,turn_id='image-turn')
    decision=TurnDecision('respond','name',policy_id='name')
    return app,bot,ctx,decision


@pytest.mark.asyncio
async def test_image_switch_skips_reference_fetch_and_vision(caplog):
    app,bot,ctx,decision=setup('')
    app.config.values['plugins']['napcatqq']['config']['parse_images']=False
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    assert not snapshot.blocks and not caplog.records


@pytest.mark.asyncio
async def test_voice_transcript_reaches_context_with_images_disabled():
    app,bot,ctx,decision=setup('')
    app.config.values['plugins']['napcatqq']['config'].update(parse_images=False,parse_voice=True)
    ctx.raw=RawInput('napcatqq','question','group','123','789','刚才说了什么',
                     raw_meta={'qq_voice_transcripts':[{'message_id':'voice-1','text':'我喜欢音乐'}]})
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    assert any(b.source=='napcat.voice' and '我喜欢音乐' in b.text for b in snapshot.blocks)


@pytest.mark.asyncio
@pytest.mark.parametrize('provider,code',[('','vision_provider_missing'),('bad','vision_provider_unknown')])
async def test_bad_vision_configuration_has_explicit_status(provider,code,caplog):
    app,bot,ctx,decision=setup(provider)
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    assert code in caplog.text
    assert any('已收到图片' in b.text or '提供商 ID 不存在' in b.text for b in snapshot.blocks)
    assert any('不要声称用户没有上传图片' in b.text for b in snapshot.blocks)


@pytest.mark.asyncio
async def test_image_followup_survives_new_wake_and_host_reload(monkeypatch):
    requests=[]
    def response(request):
        requests.append(request)
        return httpx.Response(200,json={'choices':[{'message':{'content':'画面中的动漫角色有蓝色头发。'}}]})
    real=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(response),**kw))
    app,bot,ctx,decision=setup('vision')
    first=await app.kernel.stages[0].default(decision,ctx)
    assert any('蓝色头发' in b.text for b in first.blocks)
    # A settings reload creates another host instance; it shares application cache.
    new=host.NapCat(app)
    host.install_vision(app,new)
    ctx.raw=new.decode({'post_type':'message','self_id':100,'user_id':789,'group_id':123,'message_id':2,'message':'wake 上一张图片呢'})
    second=await app.kernel.stages[0].default(decision,ctx)
    assert any('蓝色头发' in b.text for b in second.blocks) and len(requests)==2
    ctx.raw=RawInput('napcatqq','other-group','group','456','789','上一张图片呢')
    isolated=await app.kernel.stages[0].default(decision,ctx)
    assert not isolated.blocks and len(requests)==2


@pytest.mark.asyncio
async def test_vision_http_failure_is_explicit(monkeypatch,caplog):
    real=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(lambda r:httpx.Response(400)),**kw))
    app,bot,ctx,decision=setup('vision')
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    assert 'vision_http_error' in caplog.text and 'HTTP 400' in caplog.text
    assert any('不要声称用户没有上传图片' in b.text for b in snapshot.blocks)


@pytest.mark.asyncio
async def test_standalone_images_then_question_selects_latest_message(monkeypatch):
    selected=[]
    real=httpx.AsyncClient
    def response(request):
        selected.append(json.loads(request.content)['messages'][0]['content'][1]['image_url']['url'])
        return httpx.Response(200,json={'choices':[{'message':{'content':'图片内容'}}]})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(response),**kw))
    app,bot,ctx,decision=setup('vision')
    def incoming(mid,message):
        return bot.decode({'post_type':'message','self_id':100,'user_id':789,'group_id':123,'message_id':mid,'message':message})
    incoming(1,[{'type':'image','data':{'url':'https://example.com/first.png'}}])
    ctx.raw=incoming(2,'wake 上一张图片是什么')
    await app.kernel.stages[0].default(decision,ctx)
    incoming(3,'[CQ:image,url=https://example.com/new.png]')
    ctx.raw=incoming(4,'wake 这张图片呢')
    await app.kernel.stages[0].default(decision,ctx)
    assert selected==['https://example.com/first.png','https://example.com/new.png']
    # Quoting an older image must override the latest image in the conversation.
    ctx.raw=incoming(5,'[CQ:reply,id=1]wake 看引用的图片')
    await app.kernel.stages[0].default(decision,ctx)
    assert selected[-1]=='https://example.com/first.png'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['group','private'])
async def test_uncached_reply_fetches_image_with_scope_validation(kind):
    app,bot,ctx,decision=setup('vision')
    calls=[]
    async def call(action,params):
        calls.append((action,params))
        return {'message_id':42,'message_type':kind, 'group_id':123 if kind=='group' else None,
                'user_id':789,'message':'[CQ:image,url=https://example.com/reply.png]'}
    bot.call=call
    raw=RawInput('napcatqq','question',kind,'123' if kind=='group' else '789','789','wake',reply_to='42')
    images,source=await bot.resolve_images(raw)
    assert images[0].url=='https://example.com/reply.png' and source=='reply:42'
    assert calls==[('get_msg',{'message_id':42})]


@pytest.mark.asyncio
async def test_reply_cannot_leak_other_group_or_silently_use_recent():
    app,bot,ctx,decision=setup('vision')
    bot.image_windows[('group','123')]=[Attachment('image','old','https://example.com/old.png')]
    async def call(action,params):
        return {'group_id':999,'message':[{'type':'image','data':{'url':'https://example.com/private.png'}}]}
    bot.call=call
    raw=RawInput('napcatqq','question','group','123','789','wake',reply_to='42')
    with pytest.raises(host.VisionError,match='不属于当前会话'):
        await bot.resolve_images(raw)
    async def unavailable(action,params):raise ConnectionError()
    bot.call=unavailable
    ctx.raw=raw
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    assert any(b.source=='napcat.images.status' for b in snapshot.blocks)
