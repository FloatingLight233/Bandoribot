from core.contracts import RawInput
from core.sdk.whitelist import permits, permits_turn


def test_channel_and_session_exclusions():
    a = RawInput('web', '1', 'private', 'private:a', 'local', '')
    b = RawInput('web', '2', 'private', 'b', 'local', '')
    assert not permits_turn(a, '*', '')
    assert not permits_turn(a, '', '*', True)
    assert not permits_turn(a, '*, !web', '*', True)
    assert not permits_turn(a, '*', 'web:a, *, !web:a', True)
    assert permits_turn(b, 'web, napcatqq', '*, !web:a')
    assert permits_turn(a, '*', 'web:b，web:a')
    assert not permits('!web', 'napcatqq')
    assert not permits(['*', '!napcatqq'], 'napcatqq')


def test_private_switch_plus_explicit_groups():
    group = RawInput('napcatqq', '1', 'group', 'group:123', '42', '')
    private = RawInput('napcatqq', '2', 'private', '42', '42', '')
    rules = 'napcatqq:group:123'
    assert permits_turn(group, '*', rules, True)
    assert not permits_turn(group, '*', 'napcatqq:group:12', True)
    assert not permits_turn(private, '*', rules)
    assert permits_turn(private, '*', rules, True)
    assert not permits_turn(private, '*', '*, !napcatqq:private:42', True)
