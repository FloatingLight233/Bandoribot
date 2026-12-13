"""One allow/deny policy for every conversation channel and kind."""


def allowed(conversation, policy):
    ids = {conversation.policy_id, conversation.key, conversation.conversation_id}
    # Accept old NapCat lists; new lists should include channel and kind.
    if conversation.channel_id == 'napcatqq':
        ids.add(conversation.conversation_id.split(':', 1)[-1])
    return not ids.intersection(policy.get('blacklist', ())) and (
        policy.get('allow_all', False) or bool(ids.intersection(policy.get('whitelist', ()))))
