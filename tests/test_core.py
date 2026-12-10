import asyncio
from dataclasses import replace
from pathlib import Path
import json
import pytest
from core.contracts import *
from core.kernel.kernel import ContractViolation
from core.sdk import Hook
from core.services.llm import ProviderError
from core.stages import SafetyGate
from conftest import raw


async def test_complete_pipeline_and_persistent_history(app):
    result = await app.kernel.handle(raw())
    assert result.outcome == 'ok'
    assert result.committed.receipts[0].status == 'delivered'
    assert '演示模式' in result.committed.accepted.text
    trace = app.store.trace(result.turn_id)
    assert [e['stage'] for e in trace if e['event'] == 'stage'] == [s.name for s in app.kernel.stages]
    assert len(app.store.messages(conversation_of(raw()).key)) == 2
    assert any(e['event'] == 'usage' for e in trace)


async def test_deduplication_and_self_filter(app):
    message = raw(mid='same')
    a, b = await asyncio.gather(app.kernel.handle(message), app.kernel.handle(message))
    assert sorted([a.outcome, b.outcome]) == ['ok', 'skipped']
    assert (await app.kernel.handle(raw(uid='bandoribot'))).outcome == 'skipped'


async def test_wait_silent_do_not_generate(app):
    result = await app.kernel.handle(raw(kind='group'))
    assert result.outcome == 'wait'
    assert result.committed.accepted is None
    assert not result.committed.receipts
    app.config.values['trigger']['silent'] = True
    assert (await app.kernel.handle(raw())).outcome == 'silent'


async def test_conversation_identity_and_concurrency(app):
    observed = []
    async def observe(message, frame):
        observed.append(message.conversation)
    app.plugins.hooks = (Hook('test', 'session', 'observe', observe, 'post'),)
    app.config.values['llm']['fake_delay'] = .03
    results = await asyncio.gather(app.kernel.handle(raw(cid='a')), app.kernel.handle(raw(cid='b')),
                                   app.kernel.handle(raw('!hi', cid='a', kind='group')))
    assert all(r.outcome == 'ok' for r in results)
    assert len(set(c.key for c in observed)) == 3
    for c in observed:
        messages = app.store.messages(c.key)
        assert len(messages) == 2
    assert not app.kernel.locks


async def test_private_interrupt_and_group_queue(app):
    app.config.values['llm']['fake_delay'] = .08
    old = asyncio.create_task(app.kernel.handle(raw('old')))
    await asyncio.sleep(.02)
    new = asyncio.create_task(app.kernel.handle(raw('new')))
    assert (await old).outcome == 'interrupted'
    assert (await new).outcome == 'ok'
    results = await asyncio.gather(app.kernel.handle(raw('!first', kind='group')),
                                   app.kernel.handle(raw('!second', kind='group')))
    assert [r.outcome for r in results] == ['ok', 'ok']


async def test_persona_bytes_and_next_turn_binding(app):
    expected = ((app.root/'personas/mashiro/A_仓田真白.md').read_bytes().decode()
                + (app.root/'personas/mashiro/soul.md').read_bytes().decode())
    assert app.personas.resolve('真白').text == expected
    folder = app.root/'personas/other'
    folder.mkdir()
    (folder/'persona.yaml').write_text('id: other\nname: Other\nversion: 1.0\naliases: []\n', encoding='utf-8')
    (folder/'A_test.md').write_text('Other persona\n', encoding='utf-8')
    (folder/'soul.md').write_text('soul\n', encoding='utf-8')
    first = await app.kernel.handle(raw('/persona Other'))
    second = await app.kernel.handle(raw('hello'))
    default = app.config.values['persona']['default']
    assert next(e for e in app.store.trace(first.turn_id) if e['event']=='turn.start')['persona'].startswith(default+'@')
    assert next(e for e in app.store.trace(second.turn_id) if e['event']=='turn.start')['persona'].startswith('other@')
    assert app.store.binding('conversation', conversation_of(raw()).key) == 'other'


async def test_budget_and_immutable_contracts(app):
    message = raw()
    with pytest.raises(TypeError):
        message.raw_meta['new'] = 1
    app.config.values['budget']['dynamic'] = 1
    result = await app.kernel.handle(message)
    reasons = next(e for e in app.store.trace(result.turn_id) if e['event']=='prompt')['degrade_reason']
    assert 'dynamic.cap' in reasons
    app.config.values['budget']['total'] = 1100
    assert (await app.kernel.handle(raw())).outcome == 'error'


async def test_replace_plugins_and_locked_guard(app):
    values = app.config.values.copy()
    values['plugins'] = {'example.prompt': {'enabled': True, 'config': {}}, 'example.llm': {'enabled': True, 'config': {}}}
    app.update_config(values)
    result = await app.kernel.handle(raw())
    assert result.committed.accepted.text == '示例插件已替换 S6。'
    async def bad(packet, frame):
        return replace(packet, system='removed')
    app.plugins.hooks = (Hook('bad', 'prompt.compile', 'transform', bad, 'post'),)
    assert (await app.kernel.handle(raw())).outcome == 'error'


async def test_s10_runtime_rejection_and_safety_bypass(app):
    async def impossible(payload, frame):
        return payload
    app.plugins.hooks = (Hook('bad', 'commit', 'replace', impossible),)
    result = await app.kernel.handle(raw())
    assert result.outcome == 'commit_failed'
    assert not app.store.traces()
    app.plugins.hooks = ()
    app.config.values['validation']['blocked_terms'] = ['forbidden']
    async def unsafe(payload, frame):
        return AcceptedOutput('forbidden')
    app.plugins.hooks = (Hook('bad', 'validate', 'replace', unsafe),)
    result = await app.kernel.handle(raw())
    assert result.outcome == 'blocked'
    assert not result.committed.receipts


async def test_wrong_transform_aborts_even_skip_policy(app):
    async def bad(payload, frame):
        return 'not a message'
    app.plugins.hooks = (Hook('bad', 'normalize', 'transform', bad, error_policy='skip'),)
    assert (await app.kernel.handle(raw())).outcome == 'error'


async def test_send_failed_retry_unknown_and_partial(app):
    calls = []
    async def sender(part, ctx, index):
        calls.append(index)
        status = 'failed' if index == 0 and calls.count(0) == 1 else ('unknown' if index == 1 else 'delivered')
        return Receipt('cli', str(index), status, 1)
    app.defaults.senders['cli'] = sender
    async def generated(packet, frame):
        return LLMResponse('one<split>two', usage={})
    app.plugins.hooks = (Hook('test', 'llm.invoke', 'replace', generated),)
    result = await app.kernel.handle(raw())
    assert calls == [0, 0, 1]
    assert [r.status for r in result.committed.receipts] == ['delivered', 'unknown']
    assert result.outcome == 'error'


async def test_commit_rollback_retry_and_idempotency(app):
    original = app.store.audit
    def fail(action, detail):
        if action == 'turn.commit':
            raise RuntimeError('disk problem')
        return original(action, detail)
    app.store.audit = fail
    result = await app.kernel.handle(raw())
    assert result.outcome == 'commit_failed'
    assert not app.store.traces()
    ctx = app.kernel.failed_commits[result.turn_id]
    app.store.audit = original
    retried = await app.kernel.retry_commit(result.turn_id)
    assert retried.outcome == 'ok'
    assert (await app.store.commit(ctx, ctx.accepted, ctx.receipts)).turn_id == result.turn_id
    assert len(app.store.messages(ctx.conversation.key)) == 2


async def test_config_snapshot_across_reload(app):
    app.config.values['llm']['fake_delay'] = .08
    task = asyncio.create_task(app.kernel.handle(raw()))
    await asyncio.sleep(.02)
    values = __import__('copy').deepcopy(app.config.values)
    values['validation']['blocked_terms'] = ['演示模式']
    app.update_config(values)
    assert (await task).outcome == 'ok'
    assert (await app.kernel.handle(raw())).outcome == 'blocked'


async def test_trace_redacts_text_and_secrets(app, monkeypatch):
    monkeypatch.setenv('TEST_API_KEY', 'super-secret-key')
    result = await app.kernel.handle(raw('private-user-phrase'))
    trace = json.dumps(app.store.trace(result.turn_id))
    assert 'private-user-phrase' not in trace
    assert 'super-secret-key' not in trace


async def test_provider_retries_no_network(app):
    class Real:
        def __init__(self): self.calls = 0
        async def generate(self, req, endpoint, timeout):
            self.calls += 1
            if self.calls < 3: raise ProviderError('rate_limit')
            return LLMResponse('success', usage={'completion_tokens':1})
    real = Real()
    app.defaults.router.real = real
    app.config.values['llm']['providers'] = [{'id':'a', 'model':'m', 'base_url':'https://unused/v1', 'key_env':'TEST_KEY'}]
    assert (await app.kernel.handle(raw())).outcome == 'ok'
    assert real.calls == 3


async def test_trigger_names_follow_selected_persona(app):
    group=raw('灯 在吗',kind='group')
    assert (await app.kernel.handle(group)).outcome=='wait'
    conv=conversation_of(raw(kind='group'))
    app.store.bind('conversation',conv.key,app.personas.resolve('tomori'))
    assert (await app.kernel.handle(raw('灯 在吗',kind='group'))).outcome=='ok'
    assert (await app.kernel.handle(raw('真白 在吗',kind='group'))).outcome=='wait'
