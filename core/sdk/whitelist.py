"""Exact channel and conversation filters shared by plugins."""
import re


def permits(entries, identifier, *, included=False, prefix=""):
    if not isinstance(entries, str):
        entries = ' '.join(entries or ())
    rules = set()
    for token in re.split(r'[,，\s]+', entries.replace('！', '!')):
        if token:
            sign = '!' if token.startswith('!') else ''
            value = token.removeprefix('!')
            rules.add(sign + (value if value == '*' else prefix + value))
    return bool(identifier and '!' + identifier not in rules
                and (included or '*' in rules or identifier in rules))


def session_id(channel, kind, conversation_id):
    cid = str(conversation_id).removeprefix(kind + ':')
    return f'{channel}:{kind}:{cid}' if channel == 'napcatqq' or kind == 'group' else f'{channel}:{cid}'


def permits_turn(raw, channels, conversations, allow_all_private=False):
    return permits(channels, raw.channel) and permits(
        conversations, session_id(raw.channel, raw.conversation_type, raw.conversation_id),
        included=allow_all_private and raw.conversation_type == 'private')
