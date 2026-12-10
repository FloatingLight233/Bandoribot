import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest

spec=importlib.util.spec_from_file_location('napcat_asr_test_host',Path(__file__).with_name('host.py'))
host=importlib.util.module_from_spec(spec);spec.loader.exec_module(host)


@pytest.mark.asyncio
async def test_asr_recent_count_identity_and_cache():
    calls=[]
    class ASR:
        async def transcribe(self,audio,**kw):
            calls.append((audio,kw));return {'status':'ok','text':'wake 我喜欢音乐'}
    app=SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':{'parse_voice':True,'voice_limit':1,'trigger_words':'wake'}}}}),plugins=SimpleNamespace(capabilities={'expression:asr':lambda:ASR()}))
    bot=host.NapCat(app)
    def event(mid,user=200,group=300,message=None):
        return bot.decode({'post_type':'message','self_id':100,'user_id':user,'group_id':group,'message_id':mid,'message':message or '[CQ:record,file=base64://YQ==]'})
    event(1);event(2,201);event(3,200,301)
    result=await bot.transcribe_recent(event(4))
    assert result.text=='wake 我喜欢音乐' and result.raw_meta['napcat_wake']
    assert len(calls)==1 and calls[0][1]['request_id']=='napcat:4'
    question=event(5,message='上一条语音说了什么')
    result=await bot.transcribe_recent(question)
    assert result.text==question.text and not result.raw_meta['napcat_wake']
    assert result.raw_meta['qq_voice_transcripts'][0]['message_id']=='4' and len(calls)==1
    app.config.values['plugins']['napcatqq']['config']['voice_limit']=2
    result=await bot.transcribe_recent(question)
    assert [v['message_id'] for v in result.raw_meta['qq_voice_transcripts']]==['1','4'] and len(calls)==2


@pytest.mark.asyncio
async def test_asr_switch_and_missing_provider(caplog):
    config={'parse_voice':False}
    app=SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':config}}}),plugins=SimpleNamespace(capabilities={}))
    bot=host.NapCat(app)
    raw=bot.decode({'post_type':'message','self_id':100,'user_id':200,'message_id':1,'message':'[CQ:record,file=base64://YQ==]'})
    assert await bot.transcribe_recent(raw) is raw and not caplog.records
    config['parse_voice']=True
    result=await bot.transcribe_recent(raw)
    assert 'asr_unavailable' in caplog.text and 'ASR 插件未启用' in result.text


@pytest.mark.asyncio
@pytest.mark.parametrize('group',[300,None])
async def test_gsv_self_voice_is_excluded_before_recent_count_and_after_reload(group):
    calls=[]
    class ASR:
        async def transcribe(self,audio,**kwargs):
            calls.append(kwargs['request_id']);return {'status':'ok','text':'用户语音'}
    app=SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':{'parse_voice':True}}}}),
                        plugins=SimpleNamespace(capabilities={'expression:asr':lambda:ASR()}))
    bot=host.NapCat(app)
    def event(mid,uid=200,**kw):
        return dict(post_type='message',self_id=100,user_id=uid,group_id=group,message_id=mid,message='[CQ:record,file=base64://YQ==]',**kw)
    bot.decode(event(1))
    assert bot.decode(event(2,100)) is None
    assert bot.decode(dict(event(3),post_type='message_sent')) is None
    assert bot.decode(event(4,sender={'user_id':100})) is None
    question=bot.decode(dict(event(5),message='刚才用户说了什么'))
    result=await bot.transcribe_recent(question)
    assert calls==['napcat:1']
    assert result.raw_meta['qq_voice_transcripts'][0]['message_id']=='1'
    # Host reload retains account identity even before its next lifecycle event.
    new=host.NapCat(app)
    missing_id=event(6,100);missing_id.pop('self_id')
    assert new.decode(missing_id) is None


@pytest.mark.asyncio
async def test_sent_record_id_blocks_echo_even_if_author_is_incorrect():
    app=SimpleNamespace(config=SimpleNamespace(values={'plugins':{}}))
    bot=host.NapCat(app)
    async def call(*args):return {'message_id':90}
    bot.call=call
    await bot.send_segments('group','300',[{'type':'record','data':{'file':'base64://YQ=='}}])
    assert bot.decode({'post_type':'message','self_id':100,'user_id':200,'group_id':300,'message_id':90,'message':'[CQ:record,file=base64://YQ==]'}) is None
    assert not bot.voice_messages


@pytest.mark.asyncio
async def test_legacy_or_forged_sender_cache_is_not_transcribed():
    calls=[]
    class ASR:
        async def transcribe(self,*args,**kwargs):calls.append(args);raise AssertionError('Unverified audio must not reach ASR')
    app=SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':{'parse_voice':True}}}}),plugins=SimpleNamespace(capabilities={'expression:asr':lambda:ASR()}))
    bot=host.NapCat(app)
    question=bot.decode({'post_type':'message','self_id':100,'user_id':200,'group_id':300,'message_id':9,'message':'刚才语音说什么'})
    key=('group','300','200')
    bot.voice_messages[key]=[
        {'message_id':'old','file':'base64://YQ==','text':'这是旧的机器人语音'},
        {'message_id':'own','origin':'napcat_user_message','user_id':'200','sender_id':'100','bot_id':'100','file':'base64://YQ=='},
    ]
    result=await bot.transcribe_recent(question)
    assert result is question and not calls and bot.voice_messages[key]==[]
