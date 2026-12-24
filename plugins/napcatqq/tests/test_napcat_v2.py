import asyncio
from dataclasses import replace
import base64
import importlib.util
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
import pytest
from core.sdk.reply_protocol import ReplyProtocol
from core.bootstrap import Application
from core.contracts import RawInput, LLMResponse, Frame, PromptPacket, DeliveryPart, DeliveryPlan, ConversationKey, TrustedInvocation

ROOT=Path(__file__).resolve().parents[1]

def load(name, path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module

HOST=load('napcat_host_test',ROOT/'host.py')
PLUGIN=load('napcat_plugin_test',ROOT/'plugin.py')

@pytest.fixture
def app(tmp_path):
    shutil.copytree(ROOT,tmp_path/'plugins/napcatqq',ignore=shutil.ignore_patterns('tests','__pycache__'))
    shutil.copytree(ROOT.parent/'gptsovits_voice',tmp_path/'plugins/gptsovits_voice',ignore=shutil.ignore_patterns('tests','__pycache__'))
    shutil.copytree(ROOT.parents[1]/'personas',tmp_path/'personas')
    runtime=Application(tmp_path)
    runtime.config.values['plugins']={'napcatqq':{'enabled':True,'config':{'groups':'123','users':'42','poke_cooldown':0,'send_poke':True}}}
    runtime.plugins.reload(runtime.config.values['plugins'])
    yield runtime
    runtime.close()

def event(**kwargs):
    return dict(post_type='message',self_id=99,user_id=42,group_id=123,message_id='m1',message=[{'type':'text','data':{'text':'hello'}}],**kwargs)

async def test_strict_whitelist_decode_and_notifications(app):
    bot=HOST.NapCat(app)
    assert bot.decode(event()).text=='hello'
    assert bot.decode(event()) is None
    e=event();e['group_id']=999
    assert bot.decode(e) is None
    app.config.values['plugins']['napcatqq']['config']['groups']=''
    assert bot.decode(event()) is None
    e=event();e.pop('group_id');e['message_id']='private'
    assert bot.decode(e).conversation_type=='private'
    e['user_id']=43
    assert bot.decode(e) is None
    app.config.values['plugins']['napcatqq']['config']['groups']='123'
    e=event();e.update(post_type='notice',sub_type='poke',target_id=99)
    assert bot.decode(e).raw_meta['poke'] is True
    e['target_id']=12
    assert bot.decode(e) is None
    e=event();e['message_id']='mention';e['message']=[{'type':'at','data':{'qq':'99'}}]
    assert bot.decode(e).raw_meta['napcat_wake'] is True
    e['user_id']=99
    assert bot.decode(e) is None

async def test_media_only_transfer_not_parse(app):
    bot=HOST.NapCat(app)
    async def forbidden(*args,**kwargs):raise AssertionError('No parsing in NapCat')
    app.media.parse=forbidden
    e=event();e['message']=[{'type':'image','data':{'file':'base64://'+base64.b64encode(b'\x89PNGtest').decode()}},
        {'type':'record','data':{'file':'base64://'+base64.b64encode(b'RIFFxxxxWAVE').decode()}},
        {'type':'video','data':{'url':'https://example.invalid/video'}}]
    raw=await bot.materialize(bot.decode(e))
    assert [a.type for a in raw.attachments]==['image','audio','video']
    assert app.media.read(raw.attachments[0].id)==b'\x89PNGtest'
    assert app.media.result(raw.attachments[1].id)['status']=='unparsed'
    assert raw.attachments[2].url=='https://example.invalid/video'

@pytest.mark.parametrize('gsv,translate,json_actions',[(False,False,True),(True,False,True),(True,True,True),(True,True,False),(False,False,False)])
@pytest.mark.parametrize('scheduled',[False,True])
async def test_full_turn_json_and_gsv_matrix(app,gsv,translate,json_actions,scheduled):
    cfg=app.config.values['plugins']
    cfg['napcatqq']['config']['json_actions']=json_actions
    cfg['gptsovits_voice']={'enabled':gsv,'config':{'auto_start_gsv':False,'translate_enabled':translate,
        'channels':'napcatqq','conversation_whitelist':'napcatqq:group:123','output_dir':str(app.root/'data/voice')}}
    app.plugins.reload(cfg)
    for item in app.plugins.items:
        assert item['state'] in ('enabled','disabled'), item
    calls=[]
    bot=HOST.NapCat(app)
    async def call(action,params):
        calls.append((action,params));return {'message_id':str(len(calls))}
    bot.call=call
    app.plugins.capabilities['channel:napcatqq']().adapter=bot
    speech=[]
    if gsv:
        voice=app.plugins.capabilities['expression:gsv_audio']()
        voice._schedule=lambda meta,text:speech.append((dict(meta),text))
    envelopes=[]
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            envelopes.append(packet)
            if packet.generation_params.get('response_format'):
                text=json.dumps({'reply':'你好','voice_translation':'こんにちは','napcat':{'quote':True,'at':True,'poke':True}})
            else:text='你好'
            return LLMResponse(text,model='test')
    app.defaults.router=Router()
    app.agent.router=app.defaults.router
    incoming=event()
    incoming['message'].append({'type':'at','data':{'qq':'99'}})
    raw=bot.decode(incoming)
    result=await app.kernel.handle(replace(raw,source='scheduled') if scheduled else raw,
        invocation=TrustedInvocation(source='scheduled') if scheduled else None)
    assert result.outcome=='ok',result
    text_parts=calls[0][1]['message']
    assert text_parts[-1]=={'type':'text','data':{'text':'你好'}}
    assert sum(action=='group_poke' for action,_ in calls)==int(json_actions)
    if gsv:
        assert speech[0][1]=='你好'
        assert speech[0][0].get('core_voice_text')==('こんにちは' if translate else None)
    assert bool(envelopes[0].generation_params.get('response_format'))==(json_actions or (gsv and translate))
    if json_actions and gsv and translate:
        system=envelopes[0].system
        assert 'voice_translation' in system and 'napcat' in system
        assert system.count('[共享 JSON 回复协议]')==1

async def test_join_welcome(app):
    cfg=app.config.values['plugins']['napcatqq']['config']
    bot=HOST.NapCat(app)
    notice=dict(post_type='notice',notice_type='group_increase',self_id=99,group_id=123,user_id=42,time=100)
    assert bot.decode(notice) is None
    cfg.update(welcome_mode='固定文案',welcome_text='你好，[nickname]！')
    assert bot.decode(dict(notice,user_id=99)) is None
    assert bot.decode(dict(notice,group_id=321)) is None
    sent=[]
    async def call(action,params):
        if action=='get_group_member_info':
            assert params=={'group_id':123,'user_id':42}
            return {'nickname':'小花','card':'名片'}
        sent.append(params['message'])
        return {'message_id':'1234'}
    bot.call=call
    assert await bot.welcome(notice,bot.decode(notice)) is None
    assert bot.decode(notice) is None
    assert sent==[[{'type':'text','data':{'text':'你好，小花！'}}]]
    cfg.update(welcome_mode='主回复')
    plugins=app.config.values['plugins']
    plugins['gptsovits_voice']={'enabled':True,'config':{'auto_start_gsv':False,'translate_enabled':False,
        'channels':'napcatqq','conversation_whitelist':'napcatqq:group:123','output_dir':str(app.root/'data/voice')}}
    app.plugins.reload(plugins)
    speech=[]
    app.plugins.capabilities['expression:gsv_audio']()._schedule=lambda meta,text:speech.append(text)
    app.plugins.capabilities['channel:napcatqq']().adapter=bot
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            return LLMResponse(json.dumps({'reply':'欢迎！','napcat':{'quote':True,'at':True}}),model='test')
    app.defaults.router=app.agent.router=Router()
    notice['time']=200
    raw=await bot.welcome(notice,bot.decode(notice))
    assert raw.raw_meta['message_context']['speaker_name']=='小花'
    result=await app.kernel.handle(raw,invocation=TrustedInvocation('user','deny'))
    assert result.outcome=='ok',result
    assert sent[1:]==[[{'type':'text','data':{'text':'欢迎！'}}]]
    assert speech==['欢迎！']

async def test_channel_capabilities_and_whitelist_on_send(app):
    bot=HOST.NapCat(app);calls=[]
    async def call(action,params):calls.append((action,params));return {'message_id':'sent'}
    bot.call=call
    channel=app.plugins.capabilities['channel:napcatqq']();channel.adapter=bot
    await channel.send_user('42','hi')
    await channel.send_conversation('group','group:123','hi group')
    await channel.poke('group','123','42')
    with pytest.raises(ValueError):await channel.send_user('43','blocked')
    await channel.poke('private','42','43')
    assert [x[0] for x in calls]==['send_private_msg','send_group_msg','group_poke','friend_poke']


async def test_scheduled_poke_uses_registered_plugin_action(app):
    import time
    bot=HOST.NapCat(app);calls=[]
    async def call(action,params):calls.append((action,params));return {}
    bot.call=call
    app.plugins.capabilities['channel:napcatqq']().adapter=bot
    ctx=SimpleNamespace(conversation=ConversationKey('default','napcatqq','group','group:123'),
        actor=__import__('core.contracts',fromlist=['ActorKey']).ActorKey('default','napcatqq','42'),
        state={},trace=[],turn_id='poke-task',outcome='ok')
    preview=app.tasks.prepare(ctx,'create',operation_id='poke',plan={'first_run_at':time.time(),'count':3,
        'interval_min_s':5,'actions':[{'kind':'plugin','name':'action:napcatqq:poke','arguments':{'user_id':'43'}}]})
    with app.store.transaction():app.tasks.commit(ctx)
    clock=[time.time()];app.tasks.clock=lambda:clock[0]
    for i in range(3):
        await app.tasks.tick()
        await asyncio.gather(*app.tasks.running.values())
        await asyncio.sleep(0)
        clock[0]+=5
    assert [a for a,_ in calls]==['group_poke']*3
    assert app.tasks.get(preview['id'],app.tasks.principal(ctx))['state']=='completed'
    assert app.store.messages(ctx.conversation.key)==[]


async def test_scheduled_media_does_not_quote_synthetic_task_message(app):
    import time
    bot=HOST.NapCat(app);calls=[]
    async def call(action,params):calls.append((action,params));return {'message_id':'media'}
    bot.call=call;app.plugins.capabilities['channel:napcatqq']().adapter=bot
    media=app.media.save(b'\x89PNGexample','image/png')
    ctx=SimpleNamespace(conversation=ConversationKey('default','napcatqq','group','group:123'),
        actor=__import__('core.contracts',fromlist=['ActorKey']).ActorKey('default','napcatqq','42'),state={},trace=[],turn_id='media-task',outcome='ok')
    p=app.tasks.prepare(ctx,'create',operation_id='media',plan={'first_run_at':time.time(),
        'actions':[{'kind':'media','attachments':[{'type':'image','id':media['id']}]}]})
    with app.store.transaction():app.tasks.commit(ctx)
    await app.tasks.tick();await asyncio.gather(*app.tasks.running.values())
    assert [part['type'] for part in calls[0][1]['message']]==['image']
    assert calls[0][1]['message'][0]['data']['file'].startswith('base64://')
    assert app.tasks.get(p['id'],app.tasks.principal(ctx))['runs'][0]['state']=='success'


@pytest.mark.parametrize('message', [
    [{'type':'at','data':{'qq':'99'}}, {'type':'text','data':{'text':' ， /help'}}],
    '[CQ:at,qq=99]\u3000！： /help',
])
async def test_mention_space_and_punctuation_before_help(app, message):
    bot = HOST.NapCat(app)
    async def call(action, params):
        return {'message_id':'reply'}
    bot.call = call
    app.plugins.capabilities['channel:napcatqq']().adapter = bot
    incoming = event()
    incoming['message'] = message
    result = await app.kernel.handle(bot.decode(incoming))
    assert result.outcome == 'ok'
    assert any(e['event'] == 'command' and e['name'] == 'help' for e in app.store.trace(result.turn_id))


async def test_command_persona_expression_cannot_trigger_extra_poke(app):
    import time
    calls=[]
    bot=HOST.NapCat(app)
    async def call(action,params):calls.append(action);return {'message_id':'reply'}
    bot.call=call;app.plugins.capabilities['channel:napcatqq']().adapter=bot
    async def parse(description,ctx):
        assert ctx.persona.text==''
        return {'plan':{'first_run_at':time.time()+3600,'actions':[{'kind':'plugin','name':'action:napcatqq:poke','arguments':{'user_id':'42'}}]}}
    app.tasks.parse=parse
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            assert app.tasks.listing(app.tasks.admin())
            return LLMResponse(json.dumps({'reply':'才不想帮你呢','napcat':{'poke':True,'poke_user_id':'42','at':False,'quote':False}}),model='test')
    app.defaults.router=Router()
    incoming=event();incoming['message']=[{'type':'text','data':{'text':'hoka /task 明天戳我'}}]
    result=await app.kernel.handle(bot.decode(incoming))
    assert result.outcome=='ok'
    assert calls==['send_group_msg']
    assert len(app.tasks.listing(app.tasks.admin()))==1

async def test_malformed_json_never_executes_actions():
    broker=ReplyProtocol();frame=Frame('t','t','llm.invoke')
    broker.request_field('t','napcat','actions')
    result=broker.extract(LLMResponse('{"reply":"恢复正文","napcat":{"poke":true',model='test'),frame)
    assert result.text=='恢复正文'
    assert broker.result('t') is None

async def test_host_shutdown_cancels_tasks_and_unbinds(app):
    host=HOST.create_adapter(app)
    async def idle():await asyncio.sleep(3600)
    host.adapter.connect=idle;host.adapter.consume=idle
    await host.start();tasks=list(host.tasks)
    assert host.channel.adapter is host.adapter
    await host.stop()
    assert all(t.cancelled() for t in tasks)
    assert host.channel.adapter is None

async def test_gsv_audio_matches_turn_and_releases_file(app,tmp_path):
    bot=HOST.NapCat(app)
    app.config.values['plugins']['napcatqq']['config']['send_gsv_audio']=True
    audio_dir=tmp_path/'audio';audio_dir.mkdir()
    path=audio_dir/'voice.wav';path.write_bytes(b'RIFFaudio')
    record={'turn_id':'turn','core_conversation_key':'key','channel':'napcatqq','user_id':'42',
            'text':'正文','absolute_file':str(path)}
    released=[];sent=[]
    class Voice:
        settings=SimpleNamespace(audio_dir=audio_dir)
        async def wait_audio(self,*args):return record
        def release_audio(self,value):released.append(value)
        def discard_audio(self,turn):released.append(turn)
    async def send(kind,cid,parts):sent.append((kind,cid,parts));return {'message_id':'voice'}
    bot.send_segments=send
    expected={'turn_id':'turn','conversation_key':'key','user_id':'42','text':'正文',
              'conversation_type':'group','conversation_id':'123'}
    await bot.deliver_gsv_audio(Voice(),expected,'text-id')
    assert sent[0][2][-1]['type']=='record'
    assert sent[0][2][0]=={'type':'reply','data':{'id':'text-id'}}
    assert released==[record]
    record['text']='另一回合的回复';sent.clear();released.clear()
    await bot.deliver_gsv_audio(Voice(),expected,'text-id')
    assert sent==[] and released==['turn']

async def test_white_list_rechecked_before_delayed_audio(app,tmp_path):
    bot=HOST.NapCat(app)
    app.config.values['plugins']['napcatqq']['config']['send_gsv_audio']=True
    path=tmp_path/'voice.wav';path.write_bytes(b'RIFFaudio')
    record={'turn_id':'t','core_conversation_key':'key','channel':'napcatqq','user_id':'42','text':'hi','absolute_file':str(path)}
    calls=[];released=[]
    class Voice:
        settings=SimpleNamespace(audio_dir=tmp_path)
        async def wait_audio(self,*args):
            app.config.values['plugins']['napcatqq']['config']['groups']=''
            return record
        def release_audio(self,value):released.append(value)
        def discard_audio(self,value):released.append(value)
    async def call(*args):calls.append(args);return {'message_id':'bad'}
    bot.call=call
    await bot.deliver_gsv_audio(Voice(),{'turn_id':'t','conversation_key':'key','user_id':'42','text':'hi','conversation_type':'group','conversation_id':'123'},'mid')
    assert calls==[] and released==[record]

async def test_websocket_echo_transport(app):
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    received=[]
    async def socket(request):
        ws=web.WebSocketResponse();await ws.prepare(request)
        await ws.send_json(event())
        async for message in ws:
            value=json.loads(message.data);received.append(value)
            await ws.send_json({'status':'ok','retcode':0,'data':{'message_id':'local'},'echo':value['echo']})
        return ws
    webapp=web.Application();webapp.router.add_get('/ws',socket)
    server=TestServer(webapp);await server.start_server()
    app.config.values['plugins']['napcatqq']['config']['ws_url']=str(server.make_url('/ws')).replace('http:','ws:')
    app.config.values['plugins']['napcatqq']['config']['token_env']=''
    bot=HOST.NapCat(app);task=asyncio.create_task(bot.connect())
    try:
        incoming=await asyncio.wait_for(bot.queue.get(),3)
        assert incoming['message_id']=='m1'
        result=await bot.send_segments('group','123',[{'type':'text','data':{'text':'local only'}}])
        assert result['message_id']=='local'
        assert received[0]['action']=='send_group_msg'
        assert bot.pending=={}
    finally:
        task.cancel();await asyncio.gather(task,return_exceptions=True);await server.close()

async def test_additional_json_fields_and_nonqq_translation(app):
    broker=app.plugins.capabilities['core:reply']()
    frame=Frame('generic','generic','prompt.compile')
    broker.request_field('generic','emotion','情绪字符串')
    packet=PromptPacket('system',({'role':'system','content':'system'},{'role':'user','content':'hi'}),(),'hash')
    packet=broker.prepare(packet,frame)
    assert packet.messages[-1]['content']=='hi'
    assert 'emotion' in packet.system
    response=broker.extract(LLMResponse('{"reply":"hello","emotion":"happy"}',model='test'),frame)
    assert response.text=='hello' and broker.result('generic')['emotion']=='happy'
    assert packet.generation_params['response_format']=={'type':'json_object'}

def test_old_whitelist_and_token_config_rejected(app):
    from jsonschema import Draft202012Validator
    schema=json.loads((ROOT/'config.schema.json').read_text(encoding='utf-8'))
    for config in ({'groups':['123']},{'users':['42']},{'token_env':'literal token/value'}):
        assert list(Draft202012Validator(schema).iter_errors(config))
    with pytest.raises(ValueError):HOST.whitelist(['123'])
    app.config.values['plugins']['napcatqq']['config']['token_env']='literal token/value'
    with pytest.raises(ValueError,match='environment variable'):
        HOST.NapCat(app).token()

@pytest.mark.parametrize('group',[True,False])
async def test_poke_threshold_stores_ignored_turn_and_context(app,group):
    bot=HOST.NapCat(app)
    calls=[]
    async def call(action,params):calls.append(action);return {'message_id':'reply'}
    bot.call=call;app.plugins.capabilities['channel:napcatqq']().adapter=bot
    poke=event();poke.update(post_type='notice',sub_type='poke',target_id=99)
    if not group:poke.pop('group_id')
    first=bot.decode(poke);second=bot.decode(poke);third=bot.decode(poke)
    assert first.raw_meta['napcat_wake'] and second.raw_meta['napcat_wake']
    assert third.raw_meta['napcat_poke_suppressed']
    result=await app.kernel.handle(third)
    assert result.outcome=='wait'
    assert calls==[]
    from core.contracts import conversation_of
    conv=conversation_of(third)
    history=app.store.history(conv,10)
    assert len(history)==1 and history[0].text=='用户戳了戳机器人。'
    assert history[0].turn_id==result.turn_id
    # A later actual message includes the ignored event in normal context.
    normal=event();normal['message_id']='after';normal['message'].append({'type':'at','data':{'qq':'99'}})
    if not group:normal.pop('group_id')
    result=await app.kernel.handle(bot.decode(normal))
    assert result.outcome=='ok'
    assert '用户戳了戳机器人。' in str(list(app.kernel.live_prompts.values())[-1]['messages'])


def test_poke_window_is_per_conversation_and_survives_reload(app,monkeypatch):
    now=[0.0];monkeypatch.setattr(HOST.time,'monotonic',lambda:now[0])
    bot=HOST.NapCat(app)
    poke=event();poke.update(post_type='notice',sub_type='poke',target_id=99)
    assert bot.decode(poke).raw_meta['napcat_wake']
    now[0]=1;poke['user_id']=43
    assert bot.decode(poke).raw_meta['napcat_wake']
    now[0]=2;poke['user_id']=44
    raw=HOST.NapCat(app).decode(poke)
    assert raw.raw_meta['message_context']['poke_suppression_reason']=='rate_limit'
    private=dict(poke);private.pop('group_id');private['user_id']=42
    assert bot.decode(private).raw_meta['napcat_wake']
    now[0]=62
    assert bot.decode(poke).raw_meta['napcat_wake']


def test_cooldown_and_disabled_pokes_are_kept(app,monkeypatch):
    config=app.config.values['plugins']['napcatqq']['config'];config['poke_cooldown']=8
    now=[0.0];monkeypatch.setattr(HOST.time,'monotonic',lambda:now[0])
    bot=HOST.NapCat(app);poke=event();poke.update(post_type='notice',sub_type='poke',target_id=99)
    assert bot.decode(poke).raw_meta['napcat_wake']
    now[0]=1
    assert bot.decode(poke).raw_meta['message_context']['poke_suppression_reason']=='cooldown'
    now[0]=2
    assert bot.decode(poke).raw_meta['message_context']['poke_suppression_reason']=='rate_limit'
    config['poke_wake']=False
    raw=bot.decode(poke)
    assert raw is not None and raw.raw_meta['napcat_poke_suppressed']


async def test_outgoing_poke_switch_blocks_capability(app):
    app.config.values['plugins']['napcatqq']['config']['send_poke']=False
    bot=HOST.NapCat(app)
    async def forbidden(*args):pytest.fail('must not call OneBot')
    bot.call=forbidden
    channel=app.plugins.capabilities['channel:napcatqq']();channel.adapter=bot
    with pytest.raises(ValueError,match='disabled'):
        await channel.poke('group','123','42')

async def test_model_poke_true_is_ignored_when_switch_off(app):
    app.config.values['plugins']['napcatqq']['config']['send_poke']=False
    bot=HOST.NapCat(app);calls=[]
    async def call(action,params):calls.append(action);return {'message_id':'sent'}
    bot.call=call
    protocol=app.plugins.capabilities['core:reply']()
    protocol.results['t']={'reply':'hi','napcat':{'poke':True,'quote':False,'at':False}}
    ctx=SimpleNamespace(turn_id='t',raw=RawInput('napcatqq','m','group','123','42','input'),
        plan=DeliveryPlan((DeliveryPart('hi','napcatqq'),)),state={'capabilities':app.plugins.capabilities})
    receipt=await bot.sender(ctx.plan.parts[0],ctx,0)
    assert receipt.status=='delivered'
    assert calls==['send_group_msg']


@pytest.mark.parametrize('quote,at',[(False,False),(False,True),(True,False),(True,True)])
@pytest.mark.parametrize('mode',['json_true','json_false','plain','malformed'])
@pytest.mark.parametrize('command',[False,True])
async def test_quote_and_at_switches_are_hard_limits_including_commands(app,quote,at,mode,command):
    config=app.config.values['plugins']['napcatqq']['config']
    config.update(quote_reply=quote,at_reply=at,json_actions=mode!='plain')
    bot=HOST.NapCat(app);calls=[]
    async def call(action,params):calls.append(params);return {'message_id':'sent'}
    bot.call=call
    protocol=app.plugins.capabilities['core:reply']()
    if mode!='plain':
        protocol.results['switches']={'reply':'mismatch' if mode=='malformed' else 'hi',
            'napcat':{'quote':mode!='json_false','at':mode!='json_false','poke':False}}
    ctx=SimpleNamespace(turn_id='switches',raw=RawInput('napcatqq','m','group','123','42','input'),
        plan=DeliveryPlan((DeliveryPart('hi','napcatqq'),)),
        state={'capabilities':app.plugins.capabilities,'command_executed':command})
    result=await bot.sender(ctx.plan.parts[0],ctx,0)
    assert result.status=='delivered'
    kinds=[part['type'] for part in calls[0]['message']]
    allows=mode in ('json_true','plain')
    assert ('reply' in kinds)==(quote and allows)
    assert ('at' in kinds)==(at and allows)


def test_custom_poke_window(app,monkeypatch):
    config=app.config.values['plugins']['napcatqq']['config']
    config.update(poke_wake_limit=2,poke_wake_window_seconds=10)
    now=[0.0];monkeypatch.setattr(HOST.time,'monotonic',lambda:now[0])
    bot=HOST.NapCat(app);poke=event();poke.update(post_type='notice',sub_type='poke',target_id=99)
    assert bot.decode(poke).raw_meta['napcat_wake']
    now[0]=1
    assert bot.decode(poke).raw_meta['napcat_poke_suppressed']
    now[0]=11
    assert bot.decode(poke).raw_meta['napcat_wake']

@pytest.mark.parametrize('enabled',[True,False])
async def test_poke_capability_prompt_is_explicit_and_typed(app,enabled):
    config=app.config.values['plugins']['napcatqq']['config'];config['send_poke']=enabled
    app.plugins.reload(app.config.values['plugins'])
    hooks={h.stage:h.fn for h in app.plugins.hooks if h.plugin_id=='napcatqq'}
    raw=RawInput('napcatqq','m','private','42','42','请拍拍我')
    frame=Frame('t','t','prompt.compile')
    await hooks['ingress'](raw,frame)
    packet=PromptPacket('system',({'role':'system','content':'system'},{'role':'user','content':'请拍拍我'}),(),'hash')
    packet=app.plugins.capabilities['core:reply']().prepare(packet,frame)
    example=json.loads(packet.system.split('结构示例（勿照抄）：',1)[1])
    assert example['napcat']['poke_user_id']=='U1'
    assert ('明确要求时设置 poke=true' in packet.system) is enabled
    assert ('戳一戳关闭' in packet.system) is not enabled


async def test_requested_poke_uses_model_json_to_onebot(app):
    bot=HOST.NapCat(app);calls=[]
    async def call(action,params):calls.append((action,params));return {'message_id':'sent'}
    bot.call=call;app.plugins.capabilities['channel:napcatqq']().adapter=bot
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            assert '明确要求时设置 poke=true' in packet.system
            return LLMResponse(json.dumps({'reply':'好呀，拍拍你。','napcat':{'quote':False,'at':False,'poke':True}}),model='test')
    app.agent.router=Router();app.defaults.router=app.agent.router
    incoming=event();incoming.pop('group_id');incoming['message']=[{'type':'text','data':{'text':'请拍一拍我'}}]
    result=await app.kernel.handle(bot.decode(incoming))
    assert result.outcome=='ok'
    assert [action for action,_ in calls]==['send_private_msg','friend_poke']
    assert calls[1][1]=={'user_id':42}


def test_stringified_action_object_is_diagnosed(caplog):
    broker=ReplyProtocol();frame=Frame('t','t','llm.invoke')
    broker.request_field('t','napcat','object',example={'poke':True})
    reply=broker.extract(LLMResponse(json.dumps({'reply':'hi','napcat':json.dumps({'poke':True})}),model='test'),frame)
    assert reply.text=='hi'
    assert 'expected object' in caplog.text

@pytest.mark.parametrize('users',['','  \n\t'])
async def test_private_switch_allows_input_reply_and_poke(app,users):
    cfg=app.config.values['plugins']['napcatqq']['config'];cfg.update(groups='',users=users,allow_all_private=True)
    bot=HOST.NapCat(app)
    e=event();e.pop('group_id');e['user_id']=43
    assert bot.decode(e).conversation_type=='private'
    assert bot.allowed('private','private:43')
    assert not bot.allowed('private','not-a-number')
    assert bot.decode(event()) is None
    calls=[]
    async def call(action,params):calls.append(action);return {'message_id':'sent'}
    bot.call=call
    channel=app.plugins.capabilities['channel:napcatqq']();channel.adapter=bot
    await channel.send_user('43','hi')
    await channel.poke('private','43','43')
    assert calls==['send_private_msg','friend_poke']
    cfg['users']='!43'
    assert not bot.allowed('private','43')
    cfg.update(groups='',users='',allow_all_private=False)
    assert not bot.allowed('private','43')
    app.config.values['plugins']['napcatqq']['enabled']=False
    assert not bot.allowed('private','43')

@pytest.mark.parametrize('kind,source',[('group','user'),('private','user'),('group','proactive'),('private','proactive')])
async def test_model_can_poke_another_user_and_proactively(app,kind,source):
    bot=HOST.NapCat(app);calls=[]
    async def call(action,params):calls.append((action,params));return {'message_id':'sent'}
    bot.call=call
    protocol=app.plugins.capabilities['core:reply']()
    protocol.results['t']={'reply':'hi','napcat':{'poke':True,'poke_user_id':'U2','quote':False,'at':False}}
    cid='123' if kind=='group' else '42'
    ctx=SimpleNamespace(turn_id='t',raw=RawInput('napcatqq','m',kind,cid,'42','input',source=source),
        plan=DeliveryPlan((DeliveryPart('hi','napcatqq'),)),state={'reply_members':{'U2':'987654'},'capabilities':app.plugins.capabilities})
    result=await bot.sender(ctx.plan.parts[0],ctx,0)
    assert result.status=='delivered'
    assert calls[-1]==('group_poke',{'user_id':987654,'group_id':123}) if kind=='group' else calls[-1]==('friend_poke',{'user_id':987654})


@pytest.mark.parametrize('target',['',None,True,'@42','-1','0','9'*30])
async def test_invalid_explicit_poke_target_does_not_fall_back(app,target):
    bot=HOST.NapCat(app);calls=[]
    async def call(action,params):calls.append(action);return {'message_id':'sent'}
    bot.call=call
    app.plugins.capabilities['core:reply']().results['t']={'reply':'hi','napcat':{'poke':True,'poke_user_id':target}}
    ctx=SimpleNamespace(turn_id='t',raw=RawInput('napcatqq','m','group','123','42','input'),
        plan=DeliveryPlan((DeliveryPart('hi','napcatqq'),)),state={'capabilities':app.plugins.capabilities})
    await bot.sender(ctx.plan.parts[0],ctx,0)
    assert calls==['send_group_msg']


async def test_proactive_poke_requires_explicit_target(app):
    bot=HOST.NapCat(app)
    app.plugins.capabilities['core:reply']().results['t']={'reply':'hi','napcat':{'poke':True}}
    ctx=SimpleNamespace(turn_id='t',raw=RawInput('napcatqq','m','group','123','bot','input',source='proactive'),
        plan=DeliveryPlan((DeliveryPart('hi','napcatqq'),)),state={'capabilities':app.plugins.capabilities})
    assert bot.reply_actions(ctx)['poke'] is False


async def test_short_ids_target_distinct_group_members(app):
    app.config.values['plugins']['napcatqq']['config']['at_reply']=True
    bot=HOST.NapCat(app)
    calls=[]
    async def call(action,params):
        calls.append((action,params))
        return {'message_id':str(len(calls))}
    bot.call=call
    app.plugins.capabilities['channel:napcatqq']().adapter=bot
    class Router:
        async def generate(self,packet,ctx,**kwargs):
            assert ctx.state['reply_members']=={'U1':'42','U2':'77','U3':'88'}
            assert '@U2' in packet.messages[-1]['content']
            return LLMResponse(json.dumps({'reply':'hi','napcat':{
                'at':True,'at_user_id':'U2','poke':True,'poke_user_id':'U3'}}),model='test')
    app.agent.router=app.defaults.router=Router()
    message=event()
    message['message'] += [{'type':'at','data':{'qq':str(i)}} for i in (77,88,99)]
    result=await app.kernel.handle(bot.decode(message))
    assert result.outcome=='ok'
    assert {'type':'at','data':{'qq':'77'}} in calls[0][1]['message']
    assert calls[-1]==('group_poke',{'user_id':88,'group_id':123})


def test_number_filters_are_independent(app):
    bot = HOST.NapCat(app)
    cfg = app.config.values['plugins']['napcatqq']['config']
    cfg.update(groups='*, !123', users='123, 42, !42')
    assert not bot.allowed('group', 'group:123')
    assert bot.allowed('group', '42')
    assert bot.allowed('private', 'private:123')
    assert not bot.allowed('private', '42')
    cfg.update(groups='', users='*, ！123')
    assert not bot.allowed('group', '42')
    assert not bot.allowed('private', '123')
    assert bot.allowed('private', '42')
