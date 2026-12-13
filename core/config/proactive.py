"""Core proactive configuration, inherited from the original dialogue plugin."""
import copy
import json
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA = json.loads(Path(__file__).with_name('proactive.schema.json').read_text(encoding='utf-8'))


def require_fields(schema):
    if schema.get('type') == 'object':
        schema['required'] = list(schema['properties'])
        for child in schema['properties'].values():
            require_fields(child)


require_fields(SCHEMA)


def defaults(schema=SCHEMA):
    if schema.get('type') == 'object':
        return {key: defaults(value) for key, value in schema['properties'].items()}
    return copy.deepcopy(schema.get('default'))


def validate(settings):
    ZoneInfo(settings['schedule']['timezone'])
    observation = settings['session']['observation']
    if not observation['min_wait_seconds'] <= observation['default_wait_seconds'] <= observation['max_wait_seconds']:
        raise ValueError('观察等待时间必须满足 最少 <= 默认 <= 最多')
    if observation['max_debounce_seconds'] < observation['debounce_seconds']:
        raise ValueError('最多合并等待不能小于合并秒数')


def unify(settings):
    settings = copy.deepcopy(settings)
    settings.setdefault('rule_scoring', defaults(SCHEMA['properties']['rule_scoring']))
    group, private = settings.pop('group', None), settings.pop('private', None)
    def migrate_lists(policy, kind):
        def canonical(value):
            if value.isdigit():
                return 'napcatqq:' + kind + ':' + value
            if value.startswith(('group:', 'private:')):
                return ('napcatqq:' if value.split(':', 1)[1].isdigit() else 'web:') + value
            return value
        for field in ('whitelist', 'blacklist'):
            if field in policy:
                policy[field] = [canonical(value) for value in policy[field]]
        if 'observation' in policy:
            migrate_lists(policy['observation'], kind)
    for policy, kind in ((group, 'group'), (private, 'private')):
        if policy:
            migrate_lists(policy, kind)
    if 'session' not in settings and (group is not None or private is not None):
        group, private = group or {}, private or {}
        active = lambda item: item.get('enabled', False) or item.get('observation', {}).get('enabled', False)
        base, other = (private, group) if active(private) and not active(group) else (group, private)
        session = copy.deepcopy(base or other)
        def merge_policy(target, first, second):
            for field in ('enabled', 'allow_all'):
                target[field] = bool(first.get(field, False) or second.get(field, False))
            for field in ('whitelist', 'blacklist'):
                target[field] = list(dict.fromkeys([*first.get(field, []), *second.get(field, [])]))
        merge_policy(session, base, other)
        first, second = base.get('observation', {}), other.get('observation', {})
        observation = copy.deepcopy(second if second.get('enabled') and not first.get('enabled') else first or second)
        merge_policy(observation, first, second)
        session['observation'] = observation
        settings['session'] = session
    dialogue = settings.get('dialogue', {})
    if any(field in dialogue for field in ('group_probability', 'group_reply_enabled', 'group_context')):
        migrate_lists(dialogue, 'group')
    dialogue.pop('group_enabled', None)
    dialogue.pop('private_enabled', None)
    for old, new in (('group_probability', 'reply_probability'), ('group_reply_enabled', 'reply_enabled'), ('group_context', 'context_enabled')):
        if old in dialogue:
            dialogue.setdefault(new, dialogue.pop(old))
    return settings
