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
