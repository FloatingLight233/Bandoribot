from dataclasses import replace
import pytest
from aiohttp.test_utils import TestClient, TestServer
from core.config import ConfigManager
from core.contracts import ActorKey, ConversationKey, Message, RawInput, plain
from core.http import create_app
from core.services.proactive_hooks import rule_score
from test_v2 import app


def message(text='hello',source='user',id='user',actor='alice',at=999,reply_to=None):
    return Message(id,ConversationKey('default','web','group','group:r'),ActorKey('default','web',actor),
                   text,source=source,received_at=at,reply_to=reply_to)


@pytest.mark.parametrize('text',['?','？？？','!?','??????????','……','💖','___','   '])
def test_pure_symbols_never_get_help_or_effective_text_bonus(text):
    result = rule_score([message(text)],1000)
    assert result['score'] == 15
    assert len(result['reasons']) == 2
    assert result['reasons'][-1].startswith('简短应答或纯符号')


def test_actual_question_and_custom_help_terms(app):
    settings = plain(app.config.values['proactive']['rule_scoring'])
    settings.update(help_score=23,help_terms=['救救我','救救','HELP'])
    assert rule_score([message('救救我吧')],1000,settings)['score'] == 73
    assert rule_score([message('help me')],1000,settings)['score'] == 73
    assert rule_score([message('怎么了？')],1000)['score'] == 70
    settings['help_terms'] = []
    assert rule_score([message('救救我吧')],1000,settings)['score'] == 50


def test_short_terms_are_editable_exact_and_punctuation_insensitive(app):
    settings = plain(app.config.values['proactive']['rule_scoring'])
    settings.update(short_reply_terms=['收到啦','OK'],short_reply_score=-41)
    assert rule_score([message('收到啦！')],1000,settings)['score'] == 9
    assert rule_score([message('oK!')],1000,settings)['score'] == 9
    assert rule_score([message('没收到啦')],1000,settings)['score'] == 50
    settings['short_reply_terms'] = []
    assert rule_score([message('收到啦')],1000,settings)['score'] == 50
    assert rule_score([message('？')],1000,settings)['score'] == 9


@pytest.mark.parametrize('field,history,multiplier',[
    ('text_score',[message('long ordinary text')],1),
    ('help_score',[message('why?')],1),
    ('short_reply_score',[message('ok')],1),
    ('quote_score',[message('past','assistant','bot',at=100),message(reply_to='bot')],1),
    ('recent_reply_score',[message('past','assistant','bot',at=900),message()],1),
    ('consecutive_bot_score',[message('first','assistant','b1'),message('second','assistant','b2')],2),
    ('busy_chat_score',[message(id=str(i),actor=str(i%2)) for i in range(5)],1)])
def test_every_delta_is_read_from_settings(app,field,history,multiplier):
    settings = plain(app.config.values['proactive']['rule_scoring'])
    for key in settings:
        if key.endswith('_score'):
            settings[key] = 0
    settings['base_score'] = 50
    settings[field] = -7
    assert rule_score(history,1000,settings)['score'] == 50-7*multiplier


def test_base_empty_and_score_bounds():
    assert rule_score([],1000,{'no_context_score':7})['score'] == 7
    assert rule_score([message()],1000,{'base_score':12})['score'] == 12
    assert rule_score([message('why?')],1000,{'base_score':100,'help_score':100})['score'] == 100
    assert rule_score([message('ok')],1000,{'base_score':0,'short_reply_score':-100})['score'] == 0


async def test_save_reload_and_chance_reply_use_custom_scores(app):
    async with TestClient(TestServer(create_app(app))) as client:
        values = (await (await client.get('/api/v1/config')).json())['values']
        p = values['proactive']
        p.update(enabled=True,release_mode='rules',rule_score_threshold=60)
        p['dialogue'].update(reply_enabled=True,allow_all=True,reply_probability=1)
        for key in p['rule_scoring']:
            if key.endswith('_score'):
                p['rule_scoring'][key] = 0
        p['rule_scoring'].update(help_score=100,help_terms=['救命'])
        assert (await client.put('/api/v1/config',json=values)).status == 200
        assert ConfigManager(app.root/'config.yaml').values['proactive']['rule_scoring']['help_terms'] == ['救命']
        assert (await app.kernel.handle(RawInput('web','help','group','r','alice','救命'))).outcome == 'ok'
        assert (await app.kernel.handle(RawInput('web','normal','group','r','alice','普通消息'))).outcome == 'wait'
        conv = ConversationKey('default','web','group','group:r')
        assert (await app.initiative.judge(conv,{},[message('救命')],1000,False))['action'] == 'send'
        assert (await app.initiative.judge(conv,{},[message('普通消息')],1000,True))['action'] == 'wait'
