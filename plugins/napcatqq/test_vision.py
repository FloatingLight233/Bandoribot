import importlib.util
from pathlib import Path
from types import SimpleNamespace

import httpx
import json
import pytest
from core.contracts import RawInput, Attachment, ContextSnapshot, BudgetPlan, StageSpec, TurnDecision, Message, ActorKey, conversation_of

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
async def test_interleaved_media_annotations_return_to_source_messages(monkeypatch):
    app,bot,ctx,decision=setup('vision')
    app.config.values['plugins']['napcatqq']['config'].update(parse_voice=True)
    conv=conversation_of(ctx.raw);actor=ActorKey('default','napcatqq','789')
    entries=[('a','文字A'),('b','[图片]'),('c','文字C'),('d','[语音]')]
    messages=tuple(Message(mid,conv,actor,text,metadata={'message_id':mid,'time':i+1,'types':['image' if mid=='b' else 'record' if mid=='d' else 'text']}) for i,(mid,text) in enumerate(entries))
    async def original(decision,ctx):return ContextSnapshot(messages,(),BudgetPlan(10000,1000,{}))
    app.defaults.context=original
    host.install_vision(app,bot)
    bot.image_windows[('group','123')]=[Attachment('image','id','https://example.com/image.png')]
    bot.latest_image_ids[('group','123')]='b'
    bot.message_info[('group','123','b')]={'time':2,'speaker_id':'789','types':['image']}
    ctx.raw=RawInput('napcatqq','e','group','123','789','比较图片和语音',raw_meta={'qq_voice_transcripts':[
        {'message_id':'d','text':'语音D转写','user_id':'789','origin':'napcat_user_message','at':4}]})
    real=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'choices':[{'message':{'content':'图片B描述'}}]})),**kw))
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    assert [m.metadata['message_id'] for m in snapshot.history]==['a','b','c','d']
    assert '图片B描述' in snapshot.history[1].text
    assert '语音D转写' in snapshot.history[3].text
    assert '图片B描述' not in snapshot.history[2].text


@pytest.mark.asyncio
async def test_voice_transcript_reaches_context_with_images_disabled():
    app,bot,ctx,decision=setup('')
    app.config.values['plugins']['napcatqq']['config'].update(parse_images=False,parse_voice=True)
    ctx.raw=RawInput('napcatqq','question','group','123','789','刚才说了什么',
                     raw_meta={'qq_voice_transcripts':[{'message_id':'voice-1','text':'我喜欢音乐','user_id':'789','origin':'napcat_user_message'}]})
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    assert any(b.source=='napcat.voice' and '我喜欢音乐' in b.text for b in snapshot.blocks)


@pytest.mark.asyncio
async def test_own_or_unverified_voice_metadata_is_not_injected():
    app,bot,ctx,decision=setup('')
    app.config.values['plugins']['napcatqq']['config'].update(parse_images=False,parse_voice=True)
    bot.sent_voice_ids['own-gsv']=None
    ctx.raw=RawInput('napcatqq','question','group','123','789','上一条语音',raw_meta={'qq_voice_transcripts':[
        {'message_id':'old','text':'无来源的旧转写'},
        {'message_id':'own-gsv','text':'机器人语音','origin':'napcat_user_message','user_id':'789'},
        {'message_id':'other','text':'其他用户','origin':'napcat_user_message','user_id':'456'},
    ]})
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    assert not any(b.source=='napcat.voice' for b in snapshot.blocks)


@pytest.mark.asyncio
@pytest.mark.parametrize('ignore_all',[True,False])
async def test_self_voice_mode_excludes_all_or_latest(ignore_all):
    app,bot,ctx,decision=setup('')
    app.config.values['plugins']['napcatqq']['config'].update(parse_images=False,parse_voice=True,
                                                            ignore_all_self_voice=ignore_all,voice_limit=2)
    bot.own_voice[('group','123')]=[
        {'message_id':'old-own','text':'较早自身语音','origin':'napcat_bot_voice','at':1},
        {'message_id':'latest-own','text':'最新自身语音','origin':'napcat_bot_voice','at':2},
    ]
    ctx.raw=RawInput('napcatqq','question','group','123','789','上一条语音')
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    records='\n'.join(b.text for b in snapshot.blocks if b.source=='napcat.voice')
    assert 'latest-own' not in records
    assert ('old-own' in records)==(not ignore_all)
    assert any(b.source=='napcat.voice.policy' and '文字历史' in b.text for b in snapshot.blocks)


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
async def test_reasoning_exhausted_budget_retries_once_and_accepts_text_blocks(monkeypatch,caplog):
    app,bot,ctx,decision=setup('vision');requests=[]
    real=httpx.AsyncClient
    def response(request):
        requests.append(json.loads(request.content))
        if len(requests)==1:
            return httpx.Response(200,json={'choices':[{'finish_reason':'length','message':{'content':None,'reasoning_content':'thinking'}}]})
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':[{'type':'text','text':'有效图片描述'}]}}]})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(response),**kw))
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    assert [r['max_tokens'] for r in requests]==[4096,8192]
    assert any('有效图片描述' in b.text for b in snapshot.blocks)
    assert 'finish_reason=length' in caplog.text


@pytest.mark.asyncio
async def test_proactive_observation_reuses_only_matching_planner_description(monkeypatch):
    from dataclasses import replace
    app,bot,ctx,decision=setup('vision')
    ctx.raw=replace(ctx.raw,source='proactive',text='没有合适内容时只输出 NO_SPEAK。')
    conv=conversation_of(ctx.raw)
    image=ctx.raw.attachments[0]
    key=(conv.key,((image.id,image.url),),'vision','test')
    app._napcat_vision_descriptions={key:'planner 识别的图片对象'}
    async def forbidden(*args):raise AssertionError('Should reuse same image')
    monkeypatch.setattr(bot,'describe_images',forbidden)
    snapshot=await app.kernel.stages[0].default(decision,ctx)
    assert any('planner 识别的图片对象' in b.text for b in snapshot.blocks)


@pytest.mark.asyncio
async def test_proactive_vision_does_not_receive_chat_decision_instruction(monkeypatch):
    from dataclasses import replace
    app,bot,ctx,decision=setup('vision')
    ctx.raw=replace(ctx.raw,source='proactive',text='结合当前对话自然简短地开口；没有合适内容时只输出 NO_SPEAK。')
    captured=[]
    async def describe(endpoint,key,content,turn):captured.append(content);return '可见对象'
    monkeypatch.setattr(bot,'describe_images',describe)
    await app.kernel.stages[0].default(decision,ctx)
    assert 'NO_SPEAK' not in str(captured)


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
