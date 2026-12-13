import copy
import pytest
from core.bootstrap import local_sender
from core.config.proactive import unify
from core.contracts import ConversationKey, RawInput, plain, conversation_of
from core.services.proactive_policy import allowed
from test_v2 import app
from test_core_proactive import configure


def test_policy_ids_are_distinct_across_channels_and_kinds():
    private = ConversationKey('default','napcatqq','private','private:123456789')
    group = ConversationKey('default','napcatqq','group','group:123456789')
    web = ConversationKey('default','web','private','private:123456789')
    policy = {'whitelist':[private.policy_id,web.policy_id], 'blacklist':[group.policy_id]}
    assert allowed(private,policy) and allowed(web,policy)
    assert not allowed(group,policy)
    assert private.policy_id == 'napcatqq:private:123456789'
    assert ConversationKey('default','web','private','abc').policy_id == 'web:private:abc'


def test_old_split_policies_migrate_to_one_session(app):
    current = plain(app.config.snapshot().values)['proactive']
    old = copy.deepcopy(current)
    old['group'] = copy.deepcopy(old.pop('session'))
    old['private'] = copy.deepcopy(old['group'])
    old['private'].update(enabled=True,trigger_probability=.7,whitelist=['123456789'])
    old['group']['whitelist'] = ['987654321']
    old['group']['blacklist'] = ['555555555']
    old['dialogue']['group_probability'] = old['dialogue'].pop('reply_probability')
    result = unify(old)
    assert 'group' not in result and 'private' not in result
    assert result['session']['enabled'] and result['session']['trigger_probability'] == .7
    assert set(result['session']['whitelist']) == {'napcatqq:private:123456789','napcatqq:group:987654321'}
    assert result['session']['blacklist'] == ['napcatqq:group:555555555']
    assert unify(result) == result
    values = plain(app.config.snapshot().values)
    values['proactive'] = old
    app.update_config(values)
    assert 'session' in app.config.values['proactive']


@pytest.mark.parametrize('channel,kind,identifier',[
    ('napcatqq','private','123456789'),('napcatqq','group','987654321'),('web','private','browser-session')])
async def test_same_scheduler_policy_serves_all_session_types(app,channel,kind,identifier):
    app.defaults.senders['napcatqq'] = local_sender
    raw = RawInput(channel,'seed',kind,identifier,'alice','!hello')
    assert (await app.kernel.handle(raw)).outcome == 'ok'
    conv = conversation_of(raw)
    settings = plain(app.config.snapshot().values)['proactive']
    settings['session'].update(enabled=True,allow_all=False,whitelist=[conv.policy_id],
        trigger_probability=1,idle_threshold_seconds=0,min_interval_between_proactive_seconds=0)
    settings['session']['observation']['enabled'] = False
    settings['schedule'].update(quiet_start='00:00',quiet_end='00:00')
    scheduler = configure(app,**{**settings,'enabled':True,'release_mode':'direct'})
    assert await scheduler.tick() == 1
    assert app.store.messages(conv.key)[-1]['source'] == 'proactive'
