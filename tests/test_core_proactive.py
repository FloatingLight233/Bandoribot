import json
from dataclasses import replace
import pytest
from core.contracts import ConversationKey, LLMResponse, RawInput, plain
from test_v2 import app


def configure(app, **changes):
    values = plain(app.config.snapshot().values)
    values['proactive'].update(changes)
    app.update_config(values)
    app.initiative.refresh(app.config.snapshot())
    return app.initiative


def test_defaults_and_invalid_wait_bounds(app):
    settings = app.config.values['proactive']
    assert settings['planner_role'] == 'auxiliary'
    assert settings['enabled'] is False
    assert not app.plugins.items
    values = plain(app.config.snapshot().values)
    values['proactive']['session']['observation']['min_wait_seconds'] = 100
    with pytest.raises(ValueError):
        app.update_config(values)


async def test_core_cold_reply_blacklist_and_no_plugin_required(app):
    await app.kernel.handle(RawInput('web','seed','private','room','local','hello'))
    settings = plain(app.config.snapshot().values)['proactive']
    settings['session'].update(enabled=True, allow_all=True, trigger_probability=1,
                               idle_threshold_seconds=0, min_interval_between_proactive_seconds=0)
    settings['session']['observation']['enabled'] = False
    settings['schedule'].update(quiet_start='00:00',quiet_end='00:00')
    scheduler = configure(app, **{**settings,'enabled':True,'release_mode':'direct'})
    scheduler.config['session']['blacklist'] = ['private:room']
    assert await scheduler.tick() == 0
    scheduler.config['session']['blacklist'] = []
    assert await scheduler.tick() == 1
    rows = app.store.messages('["default","web","private","private:room",null]')
    assert rows[-1]['source'] == 'proactive'
    assert rows[-1]['role'] == 'assistant'
    scheduler.config['session']['max_consecutive_bot_messages'] = 1
    assert await scheduler.tick() == 0


async def test_reply_probability_and_blacklist(app):
    settings = plain(app.config.snapshot().values)['proactive']
    settings['dialogue'].update(reply_enabled=True,reply_probability=1,allow_all=True)
    configure(app, **{**settings,'enabled':True,'release_mode':'direct'})
    result = await app.kernel.handle(RawInput('web','group1','group','room','local','ordinary message'))
    assert result.outcome == 'ok'
    settings['dialogue']['blacklist'] = ['group:room']
    configure(app, **{**settings,'enabled':True,'release_mode':'direct'})
    result = await app.kernel.handle(RawInput('web','group2','group','room','local','ordinary next message'))
    assert result.outcome == 'wait'


@pytest.mark.parametrize('role,multimodal',[('auxiliary',False),('main',True)])
async def test_planner_model_pool_selection(app,role,multimodal):
    values = plain(app.config.snapshot().values)
    values['llm']['providers'] = [{'id':'candidate','model':'hidden','base_url':'https://example.invalid/v1'}]
    values['proactive'].update(enabled=True,planner_role=role,planner_multimodal=multimodal,planner_images=False)
    app.update_config(values)
    app.initiative.refresh(app.config.snapshot())
    seen = []
    async def generate(packet,ctx,**options):
        seen.append(options)
        return LLMResponse('{"action":"wait","wait_seconds":30}')
    app.aux.router.generate = generate
    decision = await app.initiative.judge(ConversationKey('default','web','private','private:r'),{},[],100,False)
    assert decision['action'] == 'wait'
    assert seen == [{'role':role,'requires_multimodal':multimodal}]


async def test_new_activity_cancels_pending_proactive(app):
    await app.kernel.handle(RawInput('web','seed','private','r','local','hello'))
    settings = plain(app.config.snapshot().values)['proactive']
    settings['session'].update(enabled=True,allow_all=True,trigger_probability=1,idle_threshold_seconds=0,min_interval_between_proactive_seconds=0)
    settings['session']['observation']['enabled'] = False
    settings['schedule'].update(quiet_start='00:00',quiet_end='00:00')
    scheduler = configure(app, **{**settings,'enabled':True})
    async def judge(conv,*args,**kwargs):
        state = app.store.read_json('proactive','conversation_key',conv.key,{})
        state['last_input'] += 1
        app.store.commit_job('new-activity',[{'op':'proactive','key':conv.key,'value':state}])
        return {'action':'send'}
    scheduler.judge = judge
    assert await scheduler.tick() == 0


async def test_observation_and_lifecycle(app):
    await app.kernel.handle(RawInput('web','seed','private','r','local','hello'))
    settings = plain(app.config.snapshot().values)['proactive']
    settings['session']['enabled'] = False
    settings['session']['observation'].update(enabled=True,allow_all=True,trigger_probability=1,min_continuation_interval_seconds=1)
    settings['schedule'].update(quiet_start='00:00',quiet_end='00:00')
    scheduler = configure(app, **{**settings,'enabled':True})
    seen = []
    async def judge(conv,state,history,now,observing,**kwargs):
        seen.append(observing)
        return {'action':'wait','wait_seconds':30}
    scheduler.judge = judge
    assert await scheduler.tick(__import__('time').time()+2) == 0
    assert seen == [True]
    scheduler.start()
    await scheduler.stop()
    assert scheduler.task is None


async def test_configuration_change_during_planning_prevents_send(app):
    await app.kernel.handle(RawInput('web','seed','private','r','local','hello'))
    settings = plain(app.config.snapshot().values)['proactive']
    settings['session'].update(enabled=True,allow_all=True,trigger_probability=1,idle_threshold_seconds=0,min_interval_between_proactive_seconds=0)
    settings['session']['observation']['enabled'] = False
    settings['schedule'].update(quiet_start='00:00',quiet_end='00:00')
    scheduler = configure(app, **{**settings,'enabled':True})
    async def judge(*args,**kwargs):
        configure(app, enabled=False)
        return {'action':'send'}
    scheduler.judge = judge
    assert await scheduler.tick() == 0
    assert await scheduler.tick() == 0


async def test_planner_images_use_core_media(app):
    from core.contracts import Attachment, Message, ActorKey
    from types import SimpleNamespace
    scheduler = app.initiative
    saved = app.media.save(b'image','image/png')
    conv = ConversationKey('default','web','group','group:r')
    message = Message('current-message', conv, ActorKey('default','web','local'), '', attachments=(Attachment('image',id=saved['id']),))
    calls = []
    async def parse(media_id,ctx):
        calls.append(media_id)
        return {'status':'success','text':'core image description'}
    app.media.parse = parse
    result = await scheduler.describe_latest_image(conv,SimpleNamespace(trace=[],turn_id='image',config=app.config.snapshot(),current_image_message=message))
    assert calls == [saved['id']]
    assert result['description'].endswith('core image description')
