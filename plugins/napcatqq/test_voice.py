import asyncio
import base64
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from core.contracts import RawInput, conversation_of, DeliveryPlan, DeliveryPart

spec = importlib.util.spec_from_file_location('napcat_voice_host',Path(__file__).with_name('host.py'))
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


@pytest.mark.asyncio
@pytest.mark.parametrize('state',['disabled','service_not_started','ready','off'])
async def test_audio_configuration_warnings_delegated_to_gsv(caplog,state):
    calls=[]
    class NotStarted(Exception):
        code='service_not_started'
    class Provider:
        async def wait_audio(self,turn_id,timeout):
            calls.append(turn_id)
            if state=='service_not_started':raise NotStarted()
            return None
    app=SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':{'send_gsv_audio':state!='off'}}}}),
                        plugins=SimpleNamespace(capabilities={} if state=='disabled' else {'expression:gsv_audio':lambda:Provider()}))
    await host.NapCat(app).check_gsv_audio()
    if state=='disabled':
        assert 'gsv_plugin_unavailable' in caplog.text and not calls
    elif state=='service_not_started':
        assert 'code="service_not_started"' in caplog.text and 'GSV 服务未启动' in caplog.text
    else:
        assert not caplog.records
    if state=='off':assert not calls


@pytest.mark.asyncio
async def test_service_not_started_during_reply_warns_and_discards(caplog):
    discarded=[]
    class NotStarted(Exception):code='service_not_started'
    class Provider:
        async def wait_audio(self,*args):raise NotStarted()
        def discard_audio(self,turn):discarded.append(turn)
    bot=host.NapCat(SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':{'send_gsv_audio':True}}}})))
    await bot.deliver_gsv_audio(Provider(),{'turn_id':'reply-turn'},'text-id')
    assert 'code="service_not_started"' in caplog.text and '文本已发送' in caplog.text
    assert discarded==['reply-turn']


@pytest.mark.asyncio
@pytest.mark.parametrize('quote',[True,False])
async def test_text_first_interleaved_audio_matches_exact_reply_and_cleanup(tmp_path,quote):
    app = SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':{'send_gsv_audio':True,'quote_reply':quote}}}}))
    bot = host.NapCat(app)
    class Provider:
        settings = SimpleNamespace(audio_dir=tmp_path)
        def __init__(self): self.jobs={};self.cleaned=[]
        async def wait_audio(self,turn_id,timeout): return await asyncio.shield(self.jobs[turn_id])
        def release_audio(self,record):
            Path(record['absolute_file']).unlink()
            self.cleaned.append(record['turn_id'])
        def discard_audio(self,turn_id): pass
    provider = Provider()
    calls=[]
    async def call(action,params):
        calls.append((action,params))
        return {'message_id':len(calls)}
    bot.call=call
    contexts=[]
    records=[]
    for turn,cid,kind,text in [('a','123','group','第一条'),('b','456','private','第二条')]:
        raw=RawInput('napcatqq','input-'+turn,kind,cid,'789',text)
        plan=DeliveryPlan((DeliveryPart(text,'napcatqq'),))
        ctx=SimpleNamespace(raw=raw,turn_id=turn,conversation=conversation_of(raw),plan=plan,receipts=(),
                            state={'capabilities':{'expression:gsv_audio':lambda:provider}})
        provider.jobs[turn]=asyncio.get_running_loop().create_future()
        path=tmp_path/(turn+'.wav');path.write_bytes(turn.encode())
        records.append(dict(turn_id=turn,core_conversation_key=ctx.conversation.key,user_id='789',channel='napcatqq',text=text,absolute_file=str(path)))
        contexts.append(ctx)
        assert (await bot.sender(plan.parts[0],ctx,0)).status=='delivered'
    assert len(calls)==2  # No waiting for slow synthesis in text sender.
    provider.jobs['b'].set_result(records[1])
    async with asyncio.timeout(2):
        while len(calls)<3: await asyncio.sleep(.01)
    provider.jobs['a'].set_result(records[0])
    await asyncio.gather(*list(bot.audio_tasks))
    assert calls[2][0]=='send_private_msg' and calls[2][1]['user_id']==456
    assert calls[3][0]=='send_group_msg' and calls[3][1]['group_id']==123
    assert all(any(p['type']=='reply' for p in params['message']) == quote for _,params in calls)
    if quote:
        assert calls[2][1]['message'][0]['data']['id']=='2'
        assert calls[3][1]['message'][0]['data']['id']=='1'
    assert calls[2][1]['message'][-1]['data']['file']=='base64://'+base64.b64encode(b'b').decode()
    assert sorted(provider.cleaned)==['a','b'] and not list(tmp_path.glob('*.wav'))


@pytest.mark.asyncio
async def test_mismatched_record_not_sent_or_deleted(tmp_path):
    bot=host.NapCat(SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':{'send_gsv_audio':True}}}})))
    abandoned=[]
    class Provider:
        async def wait_audio(self,*args):return {'turn_id':'some-other-turn'}
        def discard_audio(self,turn):abandoned.append(turn)
        def release_audio(self,record):raise AssertionError('Must not delete another reply audio')
    await bot.deliver_gsv_audio(Provider(),{'turn_id':'wanted','conversation_key':'session'},'123')
    assert abandoned==['wanted']


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['send_timeout','switch_off','generation_timeout'])
async def test_failed_or_disabled_audio_is_cleaned_without_retry(tmp_path,mode):
    settings={'send_gsv_audio':mode!='switch_off'}
    bot=host.NapCat(SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':settings}}})))
    path=tmp_path/'audio.wav';path.write_bytes(b'audio')
    cleaned=[];abandoned=[];calls=[]
    record={'turn_id':'turn','core_conversation_key':'session','channel':'napcatqq','user_id':'789','text':'reply','absolute_file':str(path)}
    class Provider:
        settings=SimpleNamespace(audio_dir=tmp_path)
        async def wait_audio(self,*args):
            if mode=='generation_timeout':raise TimeoutError()
            return record
        def release_audio(self,value):path.unlink();cleaned.append(value['turn_id'])
        def discard_audio(self,turn):abandoned.append(turn)
    async def call(*args):calls.append(args);raise TimeoutError()
    bot.call=call
    await bot.deliver_gsv_audio(Provider(),dict(turn_id='turn',conversation_key='session',user_id='789',text='reply',conversation_type='group',conversation_id='123'),'text-id')
    assert len(calls)==(1 if mode=='send_timeout' else 0)
    if mode=='generation_timeout':assert abandoned==['turn']
    else:assert cleaned==['turn'] and not path.exists()


@pytest.mark.asyncio
async def test_switch_off_skips_waiting_and_cancel_before_start_discards_job():
    config={'send_gsv_audio':False}
    bot=host.NapCat(SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':config}}})))
    discarded=[]
    class Provider:
        def discard_audio(self,turn):discarded.append(turn)
        async def wait_audio(self,*args):await asyncio.Event().wait()
    provider=Provider()
    raw=RawInput('napcatqq','input','private','123','789','text')
    ctx=SimpleNamespace(raw=raw,turn_id='turn',conversation=conversation_of(raw),plan=DeliveryPlan((DeliveryPart('reply','napcatqq'),)),receipts=(),state={'capabilities':{'expression:gsv_audio':lambda:provider}})
    bot.queue_gsv_audio(ctx,0,'text-id')
    assert not bot.audio_tasks
    config['send_gsv_audio']=True
    bot.queue_gsv_audio(ctx,0,'text-id')
    await bot.stop_audio()
    assert 'turn' in discarded and not bot.audio_tasks

@pytest.mark.asyncio
async def test_proactive_text_does_not_quote_or_ping_synthetic_input():
    app=SimpleNamespace(config=SimpleNamespace(values={'plugins':{'napcatqq':{'enabled':True,'config':{'quote_reply':True,'at_reply':True,'poke_reply':True}}}}))
    bot=host.NapCat(app)
    sent=[]
    async def send(kind,cid,parts): sent.extend(parts);return {'message_id':123}
    bot.send_segments=send
    bot.queue_gsv_audio=lambda *args: None
    raw=RawInput('napcatqq','synthetic-not-on-qq','group','123','42','internal',source='proactive')
    receipt=await bot.sender(DeliveryPart('主动发言','napcatqq'),SimpleNamespace(raw=raw,turn_id='proactive'),0)
    assert receipt.status=='delivered'
    assert [part['type'] for part in sent]==['text']
