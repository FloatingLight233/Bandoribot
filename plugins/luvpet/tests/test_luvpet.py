import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS
import pytest
from plugins.luvpet import plugin as m
from plugins.luvpet import importer


def test_import_costumes_and_filter(tmp_path, monkeypatch):
    # Exercise the same graph loader as LuvPet with real resource files.
    (tmp_path/'a.moc').write_bytes(b'moc')
    (tmp_path/'a.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    (tmp_path/'wave.mtn').write_text('motion')
    (tmp_path/'smile.exp.json').write_text('{"type":"Live2D Expression","params":[]}')
    model={'model':'a.moc','textures':['a.png'],'motions':{'motion':[{'file':'wave.mtn'}], 'tap':[{'file':'wave.mtn'}]}, 'expressions':[{'name':'smile','file':'smile.exp.json'}]}
    source=tmp_path/'a.model.json'; source.write_text(json.dumps(model))
    result=importer.parse({'source_path':str(source)})
    costume=result['costumes']['1']
    resources=m.catalog(costume['model_path'])
    assert list(resources['motions']) == ['motion:wave.mtn']
    assert resources['expressions'] == {'smile':0}
    motion = resources['motions']['motion:wave.mtn']
    assert motion == {'type':0,'mtn':'motion:wave.mtn'}
    exported=json.loads(Path(costume['model_path']).read_text())
    assert 'tap' not in exported['motions']
    assert (Path(costume['model_path']).parent/exported['model']).is_file()


def test_profile_isolation():
    cfg={'profiles':{'a':{'costumes':{'1':{'mappings':{'happy':{'motion':'one'}}},'2':{'mappings':{'happy':{'motion':'two'}}}}}},'active_profile':'a','active_costume':'2'}
    bridge=m.Bridge(NS(get_plugin_config=lambda k,d=None:cfg.get(k,d)),load_model=False)
    frame=NS(accepted=NS(emotion='happy',actions=[]))
    assert bridge.selection(frame)=={'motion':'two'}


def test_error_ack():
    class Socket:
        async def receive_json(self):return {'msgId':1,'error':'missing model'}
    with pytest.raises(m.ExConnectionError,match='missing model'):
        asyncio.run(m.acknowledge(Socket(),1))


def test_plugin_loads():
    from core.plugins import PluginManager
    manager=PluginManager(Path(__file__).parents[2])
    manager.reload({'luvpet':{'enabled':True,'config':{}}})
    assert 'expression:luvpet_bridge' in manager.capabilities
    assert 'luvpet' in manager.editor_specs
    hooks = [h for h in manager.hooks if h.plugin_id == 'luvpet']
    assert {h.stage for h in hooks} == {'ingress','validate','delivery','send','commit.audit'}
    assert all(h.op == 'observe' for h in hooks)


@pytest.mark.parametrize('modern', [False, True])
def test_motion_test_sends_name_without_json_path(tmp_path, modern):
    file = tmp_path / ('wave.motion3.json' if modern else 'wave.mtn')
    file.write_text('{}' if modern else 'motion')
    refs = {'Motions': {'ui_motion_body': [{'Name':'wave', 'File':file.name}]}} if modern else {
        'motions': {'ui_motion_body': [{'name':'wave', 'file':file.name}]}}
    model = tmp_path/'costume.json'
    model.write_text(json.dumps({'FileReferences':refs} if modern else refs))
    bridge = m.Bridge(NS(get_plugin_config=lambda k,d=None:d), load_model=False)
    sent = []
    async def send(msg, payload):
        sent.append((msg, payload))
        return {'sent':True}
    bridge.send_test = send
    asyncio.run(bridge.editor('test', {'model_path':str(model), 'kind':'motion', 'name':'ui_motion_body:wave'}))
    assert sent == [(13200, {'id':0, 'type':0, 'mtn':'ui_motion_body:wave'})]


@pytest.mark.asyncio
async def test_resource_test_does_not_load_model(tmp_path, monkeypatch):
    import aiohttp
    received=[]
    class Socket:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def send_json(self,value):received.append(value)
        async def receive_json(self):return {'msgId':received[-1]['msgId']}
    class Session(Socket):
        def ws_connect(self,*args,**kwargs):return Socket()
    monkeypatch.setattr(aiohttp,'ClientSession',Session)
    bridge=m.Bridge(NS(get_plugin_config=lambda k,d=None:d),load_model=False)
    await bridge.send_test(13300,{'id':0,'expId':2})
    assert [item['msg'] for item in received] == [13300]


@pytest.mark.asyncio
async def test_speech_sends_text_then_audio_without_model_load(tmp_path):
    import base64
    audio=tmp_path/'speech.wav'
    contents=b'RIFF'+bytes(4)+b'WAVE'+b'test'
    audio.write_bytes(contents)
    bridge=m.Bridge(NS(get_plugin_config=lambda k,d=None:d),load_model=False)
    sent=[]
    async def send(msg,payload):
        sent.append((msg,payload))
        return {'sent':True}
    bridge.send_test=send
    await bridge.editor('test_speech',{'text':'hello','audio_path':str(audio)})
    assert [msg for msg,_ in sent]==[11000,13500]
    assert sent[0][1]['text']=='hello'
    assert sent[1][1]['type']==1 and sent[1][1]['loop'] is False
    assert base64.b64decode(sent[1][1]['sound'])==contents


@pytest.mark.asyncio
async def test_speech_rejects_invalid_audio_before_sending(tmp_path):
    audio=tmp_path/'wrong.wav';audio.write_bytes(b'not audio')
    bridge=m.Bridge(NS(get_plugin_config=lambda k,d=None:d),load_model=False)
    async def send(*args):pytest.fail('invalid audio must not send any commands')
    bridge.send_test=send
    with pytest.raises(m.ExConnectionError,match='WAV'):
        await bridge.editor('test_speech',{'text':'hello','audio_path':str(audio)})


@pytest.mark.asyncio
async def test_original_motion_and_expression_wire_formats(tmp_path):
    model=tmp_path/'model.json'
    model.write_text(json.dumps({'FileReferences':{
        'Motions':{'ui_motion_body':[{'Name':'motion_008','File':'motion.motion3.json'}]},
        'Expressions':[{'Name':'exp_angry01','File':'angry.exp3.json'}]}}))
    before=model.read_bytes()
    bridge=m.Bridge(NS(get_plugin_config=lambda k,d=None:d),load_model=False)
    sent=[]
    async def send(msg,payload):sent.append((msg,payload));return {'sent':True}
    bridge.send_test=send
    await bridge.editor('test',{'model_path':str(model),'kind':'motion','name':'ui_motion_body:motion_008'})
    await bridge.editor('test',{'model_path':str(model),'kind':'expression','name':'exp_angry01'})
    assert sent==[(13200,{'id':0,'type':0,'mtn':'ui_motion_body:motion_008'}),
                  (13300,{'id':0,'expId':0})]
    assert model.read_bytes()==before


def test_import_preserves_source_motion_names(tmp_path):
    (tmp_path/'a.moc').write_bytes(b'moc')
    (tmp_path/'a.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    (tmp_path/'wave.mtn').write_text('motion')
    source=tmp_path/'a.model.json'
    source.write_text(json.dumps({'model':'a.moc','textures':['a.png'],
        'motions':{'ui_motion_body':[{'name':'motion_000','file':'wave.mtn'},
                                     {'name':'motion_008','file':'wave.mtn'}]}}))
    original=source.read_bytes()
    costume=importer.parse({'source_path':str(source)})['costumes']['1']
    resources=m.catalog(costume['model_path'])
    assert resources['motions']=={
        'ui_motion_body:motion_000':{'type':0,'mtn':'ui_motion_body:motion_000'},
        'ui_motion_body:motion_008':{'type':0,'mtn':'ui_motion_body:motion_008'}}
    exported=json.loads(Path(costume['model_path']).read_text())
    assert [r['name'] for r in exported['motions']['ui_motion_body']]==['motion_000','motion_008']
    assert source.read_bytes()==original

@pytest.mark.asyncio
@pytest.mark.parametrize(('audio_setting','capability'), [
    ('send_audio','expression:gsv_audio'),
    ('send_irodori_audio','expression:irodori_audio'),
])
async def test_web_mirroring_uses_real_sdk_frame(tmp_path,monkeypatch,audio_setting,capability):
    import aiohttp
    from core.plugins import PluginManager
    from core.contracts import Frame, conversation_of
    model=tmp_path/'model.json'
    model.write_text(json.dumps({'FileReferences':{'Motions':{'ui_motion_body':[{'Name':'motion_000','File':'m.motion3.json'}]},'Expressions':[{'Name':'smile'}]}}))
    config={'channels':'web',audio_setting:True,'active_profile':'a','active_costume':'1',
        'profiles':{'a':{'costumes':{'1':{'model_path':str(model),'mappings':{'happy':{'motion':'ui_motion_body:motion_000','expression':'smile'}}}}}}}
    manager=PluginManager(Path(__file__).parents[2]);manager.reload({'luvpet':{'enabled':True,'config':config}})
    bridge=manager.capabilities['expression:luvpet_bridge']();bridge.active=True
    hooks={h.stage:h.fn for h in manager.hooks if h.plugin_id=='luvpet' and h.op=='observe'}
    raw=NS(channel='web',tenant_id='default',conversation_type='private',conversation_id='test',thread_id=None)
    conversation=conversation_of(raw)
    audio=tmp_path/'reply.wav';audio.write_bytes(b'RIFFtest')
    released=[]
    class Provider:
        settings=NS(audio_dir=tmp_path)
        async def wait_audio(self,tid,timeout):return {'turn_id':tid,'text':'hello','core_conversation_key':conversation.key,'absolute_file':str(audio)}
        def release_audio(self,record):released.append(record)
    manager.capabilities[capability]=lambda:Provider()
    sent=[]
    class Socket:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def send_json(self,v):sent.append(v)
        async def receive_json(self):return {'msgId':sent[-1]['msgId']}
    class Session(Socket):
        def ws_connect(self,*args,**kwargs):return Socket()
    monkeypatch.setattr(aiohttp,'ClientSession',Session)
    frame=lambda stage:Frame('trace','turn',stage,'luvpet')
    await hooks['ingress'](raw,frame('ingress'))
    await hooks['validate'](NS(outcome='ok',text='hello',emotion='happy',actions=()),frame('validate'))
    await hooks['delivery'](NS(parts=(NS(text='hello'),)),frame('delivery'))
    await hooks['send']((NS(status='delivered'),),frame('send'))
    await asyncio.gather(*bridge.tasks)
    assert [v['msg'] for v in sent]==[13200,13300,11000,13500]
    assert sent[0]['data']['mtn']=='ui_motion_body:motion_000'
    assert sent[2]['data']['text']=='hello'
    assert released
    # A disallowed input channel must not schedule a mirror.
    raw.channel='napcatqq'
    await hooks['ingress'](raw,frame('ingress'))
    await hooks['validate'](NS(outcome='ok',text='hello',emotion='happy',actions=()),frame('validate'))
    await hooks['delivery'](NS(parts=(NS(text='hello'),)),frame('delivery'))
    await hooks['send']((NS(status='delivered'),),frame('send'))
    assert not bridge.tasks

@pytest.mark.asyncio
@pytest.mark.parametrize('selected', ['', 'cheap', 'missing'])
async def test_auxiliary_provider_selection_is_isolated(selected):
    from plugins.luvpet.host import Host, EditorError
    providers=[{'id':'chat','model':'chat-model','roles':['auxiliary']}, {'id':'cheap','model':'qwen-flash','roles':['auxiliary']}]
    values={'llm':{'providers':providers,'timeout':60,'attempts':1}}
    captured=[]
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            assert kwargs == {'role':'auxiliary', 'plugin_id':'luvpet', 'purpose':'live2d-compose'}
            assert packet.generation_params == {'response_format':{'type':'json_object'}}
            captured.append(ctx.config.values['llm']['providers'])
            return NS(text='{}', usage={'prompt_tokens':3,'completion_tokens':2}, usage_id='luvpet-call')
    app=NS(config=NS(snapshot=lambda:NS(values=values)),
        plugins=NS(items=[{'id':'luvpet','config':{'llm_provider_id':selected}}]),
        services=NS(invoke=Router().generate), store=NS(record_auxiliary=lambda *a, **kw: None))
    host=Host(app)
    if selected=='missing':
        with pytest.raises(EditorError,match='不存在'):await host.generate_json('select',{})
        assert not captured
    else:
        result = await host.generate_json('select',{})
        assert result == {}
        assert result.usage == {'prompt_tokens':3, 'completion_tokens':2}
        assert result.usage_id == 'luvpet-call'
        assert [p['id'] for p in captured[0]]==(['cheap'] if selected else ['chat','cheap'])
    assert values['llm']['providers'] is providers
    assert len(providers)==2

@pytest.mark.asyncio
async def test_asr_duration_fallback_pause_before_send_and_resume_after_delay():
    import io,wave,time
    buf=io.BytesIO()
    with wave.open(buf,'wb') as wav:
        wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(1000);wav.writeframes(bytes(100))
    audio=buf.getvalue() # 0.05 seconds
    events=[];tokens=set()
    class Voice:
        async def pause(self,owner,reason):
            token=str(len(events));tokens.add(token);events.append(('pause',token));return token
        async def resume(self,token):tokens.remove(token);events.append(('resume',token))
    voice=Voice();cfg={'use_asr':True,'asr_playback_wait':0.02,'asr_resume_delay':0.03}
    bridge=m.Bridge(NS(get_plugin_config=lambda k,d=None:cfg.get(k,d)),load_model=False)
    start=time.monotonic()
    async with bridge.playback_guard(audio,'test',lambda:voice):
        assert len(tokens)==1
        events.append(('send',None))
    assert len(tokens)==1 # neither send nor ACK releases the token
    await asyncio.gather(*bridge.playback_tasks)
    assert time.monotonic()-start>=0.1
    assert [v[0] for v in events]==['pause','send','resume']
    assert not tokens


@pytest.mark.asyncio
async def test_asr_partial_delivery_uses_duration_fallback_and_off_switch():
    import io,wave
    buf=io.BytesIO()
    with wave.open(buf,'wb') as wav:
        wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(1000);wav.writeframes(bytes(20))
    events=[]
    class Voice:
        async def pause(self,*args):events.append('pause');return 'own'
        async def resume(self,token):assert token=='own';events.append('resume')
    bridge=m.Bridge(NS(get_plugin_config=lambda k,d=None:{'use_asr':True,'asr_playback_wait':0,'asr_resume_delay':0}.get(k,d)),load_model=False)
    with pytest.raises(OSError):
        async with bridge.playback_guard(buf.getvalue(),'test',lambda:Voice()):raise OSError('send failed')
    assert events==['pause']
    await asyncio.gather(*bridge.playback_tasks)
    assert events==['pause','resume']
    off=m.Bridge(NS(get_plugin_config=lambda k,d=None:d),load_model=False)
    async with off.playback_guard(b'not wav','off',lambda:pytest.fail('ASR off')):pass


@pytest.mark.asyncio
async def test_asr_enabled_without_host_does_not_send_audio():
    bridge=m.Bridge(NS(get_plugin_config=lambda k,d=None:True if k=='use_asr' else d),load_model=False)
    with pytest.raises(m.ExConnectionError,match='ASR'):
        async with bridge.playback_guard(b'audio','test'):
            pytest.fail('must not send without ASR pause')

@pytest.mark.asyncio
async def test_v2_core_turn_mirrors_without_modifying_main_reply(tmp_path,monkeypatch):
    import aiohttp,shutil
    from core.bootstrap import Application
    from core.contracts import RawInput
    from plugins.luvpet.host import Host
    root=Path(__file__).resolve().parents[3]
    shutil.copytree(root/'personas',tmp_path/'personas')
    shutil.copytree(root/'plugins/luvpet',tmp_path/'plugins/luvpet',ignore=shutil.ignore_patterns('tests','__pycache__'))
    app=Application(tmp_path)
    host=Host(app)
    sent=[]
    class Socket:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def send_json(self,value):sent.append(value)
        async def receive_json(self):return {'msgId':sent[-1]['msgId']}
    class Session(Socket):
        def ws_connect(self,*args,**kwargs):return Socket()
    monkeypatch.setattr(aiohttp,'ClientSession',Session)
    try:
        app.config.values['plugins']={'luvpet':{'enabled':True,'config':{'channels':'web','clear_expression':False}}}
        app.plugins.reload(app.config.values['plugins'])
        await host.start()
        result=await app.kernel.handle(RawInput('web','mirror','private','room','alice','hello'))
        assert result.outcome=='ok'
        await asyncio.gather(*host.bridge.tasks)
        assert [value['msg'] for value in sent]==[11000]
        assert sent[0]['data']['text']==result.committed.accepted.text
        assert len(app.plugins.hooks)==5
    finally:
        await host.stop();app.close()

@pytest.mark.asyncio
async def test_v2_rejects_selected_main_only_provider():
    from plugins.luvpet.host import Host,EditorError
    values={'llm':{'providers':[{'id':'main','roles':['main']}]}}
    app=NS(config=NS(snapshot=lambda:NS(values=values)),plugins=NS(items=[{'id':'luvpet','config':{'llm_provider_id':'main'}}]))
    with pytest.raises(EditorError,match='辅助用途'):
        await Host(app).generate_json('test',{})
    assert values['llm']['providers'][0]['roles']==['main']

@pytest.mark.asyncio
async def test_v2_host_shutdown_cancels_work():
    from plugins.luvpet.host import Host
    bridge=m.Bridge(NS(get_plugin_config=lambda k,d=None:d),load_model=False)
    app=NS(plugins=NS(capabilities={'expression:luvpet_bridge':lambda:bridge}))
    host=Host(app);await host.start()
    job=asyncio.create_task(asyncio.sleep(3600));timer=asyncio.create_task(asyncio.sleep(3600))
    bridge.tasks.add(job);bridge.playback_tasks.add(timer)
    await host.stop()
    assert not bridge.active and job.cancelled() and timer.cancelled()
