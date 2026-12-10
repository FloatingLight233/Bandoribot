import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from core.contracts import (ActorKey, BudgetPlan, ContextBlock, ContextSnapshot, ConversationKey,
                            MemoryItem, SubjectSnapshot, conversation_of, digest, plain)
from core.services.memory import MemoryService
from core.services.persona import PersonaRegistry, normalize_units, render_units
from core.services.relationship import RelationshipService
from core.services.storage import SQLiteStore
from core.services.subject_profiles import SubjectProfiles, truncate_profile
from core.sdk import Hook
from conftest import raw


def write_persona(root, pid, *, mode='legacy', a_text='legacy persona content',
                  soul='legacy soul content', units=None, extra_user='legacy user.md must never leak'):
    folder = Path(root) / pid
    folder.mkdir(parents=True)
    meta = {'id': pid, 'name': pid, 'version': '1.0.0', 'aliases': []}
    if mode == 'unitized':
        meta['persona_mode'] = 'unitized'
    (folder / 'persona.yaml').write_text(yaml.safe_dump(meta, allow_unicode=True, sort_keys=False), 'utf-8')
    if mode == 'legacy':
        (folder / f'A_{pid}.md').write_text(a_text, 'utf-8')
        (folder / 'soul.md').write_text(soul, 'utf-8')
    if extra_user is not None:
        (folder / 'user.md').write_text(extra_user, 'utf-8')
    if units is not None:
        (folder / 'persona_units.json').write_text(json.dumps(units, ensure_ascii=False), 'utf-8')
    return folder


def unit(uid, kind, text, **extra):
    return {'id': uid, 'type': kind, 'text': text, **extra}


def test_legacy_persona_never_injects_character_local_user_md(tmp_path):
    write_persona(tmp_path, 'legacy')
    persona = PersonaRegistry(tmp_path).resolve('legacy')
    assert persona.persona_mode == 'legacy'
    assert persona.text == 'legacy persona contentlegacy soul content'
    assert not hasattr(persona, 'user')
    render = PersonaRegistry(tmp_path).render(persona)
    assert 'legacy user.md' not in render.text
    assert render.render_hash


def test_unitized_render_filters_scope_known_by_status_time_and_supersede(tmp_path):
    units = [
        unit('base', 'baseline', 'Baseline rule', priority=0),
        unit('resident', 'resident', 'Resident trait'),
        unit('scene', 'state', 'Group scene state', scope='scene:group'),
        unit('secret', 'state', 'Secret scene state', scope='scene:secret'),
        unit('owner_only', 'trait', 'Owner only fact', known_by=['owner']),
        unit('expired', 'state', 'Expired state', valid_to=100),
        unit('future', 'state', 'Future state', valid_from=3000),
        unit('revoked', 'trait', 'Revoked trait', status='revoked'),
        unit('old', 'trait', 'Old fact', status='superseded'),
        unit('new', 'trait', 'New fact', supersedes='old'),
    ]
    write_persona(tmp_path, 'unit', mode='unitized', units=units)
    registry = PersonaRegistry(tmp_path)
    persona = registry.resolve('unit')
    assert persona.persona_mode == 'unitized'
    render = registry.render(persona, scene='group', now=1000, budget=10000)
    assert 'Baseline rule' in render.text and 'Group scene state' in render.text
    for hidden in ('Secret scene state', 'Owner only fact', 'Expired state',
                   'Future state', 'Revoked trait', 'Old fact'):
        assert hidden not in render.text
    assert 'New fact' in render.text
    filtered = dict(render.filtered)
    assert filtered['secret'] == 'scope' and filtered['owner_only'] == 'known_by'
    assert filtered['expired'] == 'expired' and filtered['future'] == 'not_yet_valid'
    assert filtered['revoked'] == 'status.revoked' and filtered['old'] == 'superseded'
    assert 'base' in render.unit_ids and 'resident' in render.unit_ids
    # Same inputs render identically; scene changes the selection.
    assert registry.render(persona, scene='group', now=1000, budget=10000).render_hash == render.render_hash
    solo = registry.render(persona, scene='private', now=1000, budget=10000)
    assert 'Group scene state' not in solo.text
    assert solo.render_hash != render.render_hash
    # Expired states are never rendered as current facts.
    assert 'Expired state' not in registry.render(persona, scene='group', now=101).text


def test_unit_budget_never_trims_and_caps_are_reported(tmp_path):
    units = [unit('base', 'baseline', 'B' * 50), unit('hi', 'trait', 'H' * 50, priority=9),
             unit('lo', 'trait', 'L' * 50, priority=1)]
    write_persona(tmp_path, 'budget', mode='unitized', units=units)
    registry = PersonaRegistry(tmp_path)
    render = registry.render(registry.resolve('budget'), budget=80)
    # Units are the locked persona: never truncated by the unit cap; only reported.
    assert 'B' * 50 in render.text and 'H' * 50 in render.text and 'L' * 50 in render.text
    assert render.truncated == ()
    details = registry.details('budget', unit_budget=80, persona_cap=40)
    assert details['over_unit_cap'] and details['over_legacy_cap'] is False
    assert details['unit_chars'] > 80


def test_unit_ids_allow_numeric_prefix_and_labels_are_not_rendered(tmp_path):
    units = [
        unit('5-age', 'baseline', '年龄：17', label='mnemonic-age'),
        unit('18.weight', 'resident', '体重：保密', label='mnemonic-weight'),
    ]
    normalized = normalize_units(units)
    assert [row.id for row in normalized] == ['5-age', '18.weight']
    assert normalized[0].label == 'mnemonic-age'
    write_persona(tmp_path, 'ident', mode='unitized', units=units)
    registry = PersonaRegistry(tmp_path)
    persona = registry.resolve('ident')
    assert persona.units[0].label == 'mnemonic-age'
    render = registry.render(persona, now=1000)
    # Labels are operator mnemonics; they are never injected into the prompt.
    assert 'mnemonic-age' not in render.text and 'mnemonic-weight' not in render.text


def test_normalize_units_reports_readable_errors():
    with pytest.raises(ValueError):
        normalize_units([])
    with pytest.raises(ValueError):
        normalize_units([unit('a', 'trait', 'x')])
    with pytest.raises(ValueError):
        normalize_units([unit('a', 'baseline', 'x'), unit('a', 'trait', 'y')])
    with pytest.raises(ValueError):
        normalize_units([unit('a', 'baseline', 'x'), unit('b', 'trait', 'y', supersedes='missing')])
    with pytest.raises(ValueError):
        normalize_units([unit('a', 'baseline', 'x', mystery=1)])


def test_subject_profiles_are_group_isolated_bot_excluded_and_versioned(tmp_path):
    profiles = SubjectProfiles(tmp_path / 'profiles')
    dm = ConversationKey('default', 'qq', 'private', 'private:42')
    group = ConversationKey('default', 'qq', 'group', 'group:900')
    actor = ActorKey('default', 'qq', '42')
    dm_id = profiles.subject_id(dm, actor, 'qq:42', bot_user_id='bandoribot', group_isolation=True)
    group_id = profiles.subject_id(group, actor, 'qq:42', bot_user_id='bandoribot', group_isolation=True)
    assert dm_id != group_id and dm_id.startswith('person:') and group_id.startswith('group:')
    assert profiles.subject_id(group, ActorKey('default', 'qq', 'bandoribot'), 'x',
                               bot_user_id='bandoribot') == ''
    assert profiles.subject_id(group, ActorKey('default', 'qq', ''), '') == ''
    first = profiles.save(dm_id, 'DM profile')
    assert first['version'] == 1 and profiles.get(dm_id) == 'DM profile'
    profiles.save(dm_id, 'DM profile v2')
    assert profiles.snapshot(dm_id).version == 2
    assert profiles.snapshot(dm_id).text == 'DM profile v2'
    assert profiles.get(group_id) == ''
    assert profiles.snapshot('').text == ''


def test_subject_merge_resolves_source_to_target_and_can_be_restored(tmp_path):
    profiles = SubjectProfiles(tmp_path / 'profiles')
    profiles.save('person:default:qq:a', 'from a')
    profiles.save('person:default:qq:b', 'from b')
    result = profiles.merge('person:default:qq:a', 'person:default:qq:b')
    assert result['conflict'] is True
    assert profiles.get('person:default:qq:b') == 'from b'
    # A merged subject now resolves to the target instead of silently losing its profile.
    assert profiles.get('person:default:qq:a') == 'from b'
    assert profiles.snapshot('person:default:qq:a').subject_id == 'person:default:qq:b'
    listing = {row['subject_id']: row for row in profiles.listing()}
    assert listing['person:default:qq:a']['merged_into'] == 'person:default:qq:b'
    with pytest.raises(ValueError):
        profiles.merge('person:default:qq:a', 'person:default:qq:b')
    restored = profiles.restore('person:default:qq:a')
    assert restored['deleted'] is False and restored['merged_into'] == ''
    assert profiles.get('person:default:qq:a') == 'from a'


def test_subject_profile_truncation_keeps_paragraphs():
    text = '第一段。\n\n第二段。\n\n第三段。'
    kept, truncated, reason = truncate_profile(text, 12)
    assert truncated and reason == 'profile.paragraph_cap'
    assert kept == '第一段。\n\n第二段。'
    assert truncate_profile(text, 1000) == (text, False, '')


def test_relationship_key_includes_persona_id():
    service = RelationshipService(None)
    common = {'person': SimpleNamespace(tenant_id='t', person_id='u')}
    a = SimpleNamespace(**common, persona=SimpleNamespace(id='a'))
    b = SimpleNamespace(**common, persona=SimpleNamespace(id='b'))
    assert service.key(a) != service.key(b)
    assert service.key(a) == service.key(SimpleNamespace(**common, persona=SimpleNamespace(id='a')))
    assert service.key(SimpleNamespace(**common, persona=None)) != service.key(a)


async def test_prompt_injects_subject_profile_but_not_legacy_user_md(app):
    persona = app.personas.resolve('mashiro')
    render = app.personas.render(persona, scene='private', now=time.time(),
                                 budget=app.config.values['persona']['unit_budget'])
    ctx = SimpleNamespace(
        conversation=ConversationKey('default', 'cli', 'private', 'private:one'),
        actor=ActorKey('default', 'cli', 'alice'), person=SimpleNamespace(person_id='cli:alice'),
        persona=persona, config=app.config.snapshot(), trace=[], turn_id='test',
        state={'message': SimpleNamespace(text='你好'), 'persona_render': render,
               'subject': SubjectSnapshot(subject_id='person:x', subject_hash=digest('person:x'),
                                          text='这个用户喜欢绿茶。', version=3),
               'memory_person_id': 'cli:alice'})
    snapshot = ContextSnapshot((), (ContextBlock('now', '当前时间 UTC', '2026-01-01T00:00:00+00:00',
                                                 evidence=('system.clock',)),),
                               BudgetPlan(32000, 1000, {}))
    packet = await app.defaults.prompt(snapshot, ctx)
    last = packet.messages[-1]['content']
    assert '这个用户喜欢绿茶。' in last
    assert '当前聊天对象资料' in last
    assert 'legacy user.md' not in packet.system and 'legacy user.md' not in last
    assert packet.system.startswith(render.text)
    profile = next(section for section in packet.sections if section.id == 'user_profile')
    assert profile.locked and profile.text == ctx.state['subject_block']
    assert ctx.state['core_user_content'] == last


async def test_plugin_cannot_rewrite_locked_persona_or_subject_profile(app):
    from dataclasses import replace

    async def evil(packet, frame):
        sections = tuple(replace(section, text='被插件改写') if section.id == 'persona' else section
                         for section in packet.sections)
        system = '被插件改写'
        return replace(packet, sections=sections,
                       messages=({'role': 'system', 'content': system}, *packet.messages[1:]))

    app.plugins.hooks = (Hook('evil', 'prompt.compile', 'transform', evil, phase='post'),)
    result = await app.kernel.handle(raw('hello'))
    assert result.outcome == 'error'
    trace = app.store.trace(result.turn_id)
    assert any(row.get('event') == 'turn.error' for row in trace)
    # The user message may be persisted for audit, but no assistant output was produced.
    messages = app.store.messages(conversation_of(raw()).key)
    assert [row['role'] for row in messages] == ['user']


def test_prompt_guard_rejects_unregistered_section(app):
    import asyncio
    from dataclasses import replace
    from core.contracts import PromptPacket, PromptSection
    from core.stages import ROLE, SAFETY

    persona = app.personas.resolve('mashiro')
    render = app.personas.render(persona, scene='private', now=time.time())
    system = '\n'.join((render.text, ROLE, SAFETY))
    sections = (PromptSection('persona', render.text, locked=True),
                PromptSection('role', ROLE, locked=True),
                PromptSection('safety', SAFETY, locked=True),
                PromptSection('user_profile', '', locked=True))
    packet = PromptPacket(system, ({'role': 'system', 'content': system},
                                   {'role': 'user', 'content': 'hi'}), sections, digest('x'))
    ctx = SimpleNamespace(state={'persona_render': render, 'core_system': system,
                                 'subject_block': ''},
                          hooks=(Hook('example.prompt', 'prompt.compile', 'transform', lambda p, f: p, phase='post'),),
                          persona=persona, config=app.config.snapshot(), trace=[])
    bad = replace(packet, sections=(*sections, PromptSection('plugin:evil', 'x', source='unknown_plugin')))
    with pytest.raises(ValueError):
        asyncio.run(app.defaults.guard('prompt.compile', bad, ctx))
    ok = replace(packet, sections=(*sections, PromptSection('plugin:ok', 'x', source='example.prompt')))
    asyncio.run(app.defaults.guard('prompt.compile', ok, ctx))


async def test_prompt_trims_subject_profile_and_guard_accepts_final_section(app):
    persona = app.personas.resolve('mashiro')
    render = app.personas.render(persona, scene='private', now=time.time())
    long_profile = '\n\n'.join('第%d段：' % index + '资料' * 200 for index in range(6))
    ctx = SimpleNamespace(
        conversation=ConversationKey('default', 'cli', 'private', 'private:trim'),
        actor=ActorKey('default', 'cli', 'alice'), person=SimpleNamespace(person_id='cli:alice'),
        persona=persona, config=app.config.snapshot(), trace=[], turn_id='test',
        state={'message': SimpleNamespace(text='你好'), 'persona_render': render,
               'subject': SubjectSnapshot(subject_id='person:x', subject_hash=digest('person:x'),
                                          text=long_profile, version=1),
               'memory_person_id': 'cli:alice'}, hooks=())
    snapshot = ContextSnapshot((), (ContextBlock('now', '当前时间 UTC', '2026-01-01T00:00:00+00:00',
                                                 evidence=('system.clock',)),),
                               BudgetPlan(32000, 1000, {}))
    packet = await app.defaults.prompt(snapshot, ctx)
    assert len(ctx.state['subject_block']) <= app.config.values['subjects']['profile_budget']
    assert 'profile.paragraph_cap' in ctx.state['degrade_reason']
    profile = next(section for section in packet.sections if section.id == 'user_profile')
    assert profile.text == ctx.state['subject_block']
    # The guard compares the same final text, so a trimmed profile is not a failure.
    await app.defaults.guard('prompt.compile', packet, ctx)


async def test_asr_transcription_is_marked_as_audio_modality(app):
    from core.contracts import RawInput
    ctx = SimpleNamespace(conversation=ConversationKey('default', 'web', 'private', 'private:voice'),
                          actor=ActorKey('default', 'web', 'local'))
    raw = RawInput('web', 'voice:1', 'private', 'private:voice', 'local', '识别出的文字',
                   raw_meta={'asr': True, 'modality': 'audio_transcription'})
    message = await app.defaults.normalize(raw, ctx)
    assert message.modality == 'audio_transcription' and message.source == 'user'
    assert message.actor.platform_user_id == 'local'
    plain_raw = RawInput('web', 'm2', 'private', 'private:voice', 'local', '普通文字')
    assert (await app.defaults.normalize(plain_raw, ctx)).modality == 'text'


async def test_proactive_turn_never_injects_a_personal_profile(app):
    from core.contracts import RawInput, TrustedInvocation
    conv = ConversationKey('default', 'web', 'group', 'group:proactive')
    app.store.create_conversation(conv, 'proactive')
    subject_id = 'group:default:web:group:proactive:alice'
    app.subject_profiles.save(subject_id, 'alice 的私人档案')
    raw = RawInput('web', 'proactive:1', 'group', 'group:proactive', 'local', '主动搭话',
                   source='proactive')
    result = await app.kernel.handle(raw, invocation=TrustedInvocation('proactive'))
    trace = app.store.trace(result.turn_id)
    start = next(row for row in trace if row.get('event') == 'turn.start')
    assert start['subject_suppressed'] == 'proactive'
    budget = next(row for row in trace if row.get('event') == 'memory.budget')
    assert budget['subject_chars'] == 0


def test_ineffective_superseder_does_not_hide_an_effective_unit(tmp_path):
    units = [
        unit('base', 'baseline', 'Baseline'),
        unit('old', 'trait', 'Global old fact'),
        unit('group_only', 'trait', 'Group replacement', scope='scene:group', supersedes='old'),
    ]
    write_persona(tmp_path, 'super', mode='unitized', units=units)
    registry = PersonaRegistry(tmp_path)
    persona = registry.resolve('super')
    private = registry.render(persona, scene='private', now=1000)
    assert 'Global old fact' in private.text
    group = registry.render(persona, scene='group', now=1000)
    assert 'Global old fact' not in group.text and 'Group replacement' in group.text


def test_normalize_units_rejects_baseline_supersede_self_and_cycles():
    with pytest.raises(ValueError):
        normalize_units([unit('base', 'baseline', 'b'), unit('x', 'trait', 'x', supersedes='base')])
    with pytest.raises(ValueError):
        normalize_units([unit('base', 'baseline', 'b'), unit('x', 'trait', 'x', supersedes='x')])
    with pytest.raises(ValueError):
        normalize_units([unit('base', 'baseline', 'b'),
                         unit('a', 'trait', 'a', supersedes='b'),
                         unit('b', 'trait', 'b', supersedes='a')])


def test_baseline_must_be_global_and_model_visible():
    with pytest.raises(ValueError):
        normalize_units([unit('base', 'baseline', 'Baseline', scope='scene:group')])
    with pytest.raises(ValueError):
        normalize_units([unit('base', 'baseline', 'Baseline', known_by=['owner'])])


def test_supersede_chain_hides_all_replaced_predecessors(tmp_path):
    units = [unit('base', 'baseline', 'Baseline'),
             unit('c', 'trait', 'C old'),
             unit('b', 'trait', 'B mid', supersedes='c'),
             unit('a', 'trait', 'A new', supersedes='b')]
    write_persona(tmp_path, 'chain', mode='unitized', units=units)
    render = PersonaRegistry(tmp_path).render(PersonaRegistry(tmp_path).resolve('chain'), now=1000)
    assert 'A new' in render.text and 'B mid' not in render.text and 'C old' not in render.text


def test_failed_persona_save_does_not_touch_disk(app):
    folder = app.root / 'personas' / 'mashiro'
    before = {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}
    with pytest.raises(ValueError):
        app.personas.save('mashiro', files={'soul.md': '新灵魂设定'},
                          trigger_names=['x' * (64 + 1)])
    after = {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}
    assert after == before


async def test_profile_is_dropped_when_dynamic_budget_has_no_room(app):
    import copy
    values = copy.deepcopy(app.config.values)
    values['budget']['dynamic'] = 1
    values['subjects']['profile_budget'] = 2000
    app.update_config(values)
    persona = app.personas.resolve('mashiro')
    render = app.personas.render(persona, scene='private', now=time.time())
    ctx = SimpleNamespace(
        conversation=ConversationKey('default', 'cli', 'private', 'private:tiny'),
        actor=ActorKey('default', 'cli', 'alice'), person=SimpleNamespace(person_id='cli:alice'),
        persona=persona, config=app.config.snapshot(), trace=[], turn_id='test', hooks=(),
        state={'message': SimpleNamespace(text='你好'), 'persona_render': render,
               'subject': SubjectSnapshot(subject_id='person:x', subject_hash=digest('person:x'),
                                          text='资料' * 1000, version=1),
               'memory_person_id': 'cli:alice'})
    snapshot = ContextSnapshot((), (ContextBlock('now', '当前时间 UTC', '2026-01-01T00:00:00+00:00',
                                                 evidence=('system.clock',)),),
                               BudgetPlan(32000, 1000, {}))
    packet = await app.defaults.prompt(snapshot, ctx)
    assert ctx.state['subject_block'] == ''
    assert 'profile.dropped.budget' in ctx.state['degrade_reason']
    assert '资料资料' not in packet.messages[-1]['content']
    await app.defaults.guard('prompt.compile', packet, ctx)


async def test_relationship_model_extract_uses_persona_scoped_key(app):
    import copy
    from core.contracts import conversation_of
    values = copy.deepcopy(app.config.values)
    values['relationship']['model_extract'] = True
    app.update_config(values)
    result = await app.kernel.handle(raw('谢谢', cid='rel'))
    assert result.outcome == 'ok'
    while await app.worker.tick():
        pass
    ctx = app.management.context(conversation_of(raw(cid='rel')).key, 'alice')
    ctx.persona = app.personas.resolve('mashiro')
    key = app.relationships.key(ctx)
    row = app.store.db.execute('SELECT payload FROM relationships WHERE scope_key=?', (key,)).fetchone()
    assert row is not None
    # No legacy-shaped key may be written into the live table.
    legacy = app.store.db.execute('SELECT COUNT(*) FROM relationships WHERE scope_key=?',
                                  (digest(['default', 'cli:alice']),)).fetchone()[0]
    assert legacy == 0


async def test_prompt_reports_legacy_and_unitized_cap_overflow_separately(app):
    import copy
    from dataclasses import replace
    values = copy.deepcopy(app.config.values)
    values['budget']['persona'] = 5
    values['persona']['unit_budget'] = 5
    app.update_config(values)
    persona = app.personas.resolve('mashiro')
    units = normalize_units([unit('base', 'baseline', '这个 baseline 明显超过五个字')])
    unitized = replace(persona, persona_mode='unitized', units=units)
    render = app.personas.render(unitized, scene='private', now=time.time(), budget=5)
    ctx = SimpleNamespace(
        conversation=ConversationKey('default', 'cli', 'private', 'private:caps'),
        actor=ActorKey('default', 'cli', 'alice'), person=SimpleNamespace(person_id='cli:alice'),
        persona=unitized, config=app.config.snapshot(), trace=[], turn_id='test', hooks=(),
        state={'message': SimpleNamespace(text='你好'), 'persona_render': render,
               'subject': SubjectSnapshot(), 'memory_person_id': 'cli:alice'})
    snapshot = ContextSnapshot((), (ContextBlock('now', '当前时间 UTC', '2026-01-01T00:00:00+00:00',
                                                 evidence=('system.clock',)),),
                               BudgetPlan(32000, 1000, {}))
    await app.defaults.prompt(snapshot, ctx)
    reasons = ctx.state['degrade_reason']
    assert 'persona.legacy_exceeds_cap' in reasons  # A/soul files retained but over cap
    assert 'persona.unitized_exceeds_cap' in reasons  # all units kept, over cap
    assert 'persona.all_exceeds_cap' in reasons  # both reported


async def test_memory_importance_and_decay_change_order_but_not_permissions(app):
    conv = ConversationKey('default', 'cli', 'private', 'private:tea')
    app.store.create_conversation(conv, 'tea')
    ctx = app.management.context(conv.key, 'alice')
    ctx.persona = app.personas.resolve('mashiro')
    clock = [1_700_000_000.0]
    app.memory.now = lambda: clock[0]

    async def add(mid, content, *, importance, age_days, layer='persona_person', audience='private',
                  confidence=1.0, pinned=False, supersedes=None, person='cli:alice'):
        item = MemoryItem(mid, 'default', layer, persona_id='mashiro',
                          person_id=person, audience=audience, kind='preference',
                          content=content, confidence=confidence, pinned=pinned,
                          importance=importance, importance_source='admin',
                          created_at=clock[0] - age_days * 86400, supersedes=supersedes,
                          evidence=('admin.manual',))
        app.store.commit_job('seed:' + mid, [{'op': 'memory.upsert', 'item': plain(item)}])
        return item

    await add('low', 'tea low', importance=0.1, age_days=0)
    await add('high', 'tea high', importance=0.9, age_days=0)
    await add('old', 'tea old', importance=0.9, age_days=730)
    await add('pinned', 'tea pinned', importance=0.1, age_days=730, pinned=True)
    await add('other', 'tea foreign', importance=1.0, age_days=0, person='cli:bob')
    await add('weak', 'tea weak', importance=1.0, age_days=0, confidence=0.1)
    hits = await app.memory.retrieve(ctx, 'tea')
    texts = [h.item.content for h in hits]
    assert 'tea high' in texts and 'tea low' in texts
    assert texts.index('tea high') < texts.index('tea low')
    assert texts.index('tea high') < texts.index('tea old')  # decay beats equal importance
    assert 'tea foreign' not in texts  # ownership gate beats importance
    assert 'tea weak' not in texts  # confidence gate beats importance
    assert 'tea pinned' in texts and texts.index('tea pinned') < texts.index('tea old')
    entry = next(row for row in ctx.trace if row['event'] == 'memory.retrieve')
    old_row = next(item for item in entry['items'] if item['components']['decay'] < 0.5)
    assert old_row['components']['decay'] <= 0.25
    assert all(set(item['components']) == {'relevance', 'confidence', 'importance', 'decay'}
               for item in entry['items'])
    # A superseded fact never returns, even with maximal importance.
    await add('successor', 'tea successor', importance=0.5, age_days=0, supersedes='high')
    texts = [h.item.content for h in await app.memory.retrieve(ctx, 'tea')]
    assert 'tea high' not in texts


def test_v4_migration_recreates_missing_live_relationship_table(tmp_path):
    path = tmp_path / 'half.sqlite3'
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE relationships_legacy_v3(scope_key TEXT PRIMARY KEY, payload TEXT);
        CREATE TABLE memories(id TEXT PRIMARY KEY, owner_key TEXT, tenant_id TEXT, layer TEXT,
          persona_id TEXT, person_id TEXT, conversation_key TEXT, actor_id TEXT, audience TEXT,
          kind TEXT, content_hash TEXT, payload TEXT);
        INSERT INTO relationships_legacy_v3 VALUES('old', '{}');
        PRAGMA user_version=3;
    ''')
    db.commit()
    db.close()
    store = SQLiteStore(path)
    try:
        assert store.db.execute('PRAGMA user_version').fetchone()[0] == 4
        assert store.db.execute('PRAGMA table_info(relationships)').fetchall()
        assert store.legacy_relationship_tables() == {'relationships_legacy_v3': 1}
        # A relationship read must not fail after a half-migrated database upgrade.
        assert store.read_json('relationships', 'scope_key', 'missing', None) is None
    finally:
        store.close()


def make_v3_database(path):
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE memories(id TEXT PRIMARY KEY, owner_key TEXT, tenant_id TEXT, layer TEXT,
          persona_id TEXT, person_id TEXT, conversation_key TEXT, actor_id TEXT, audience TEXT,
          kind TEXT, content_hash TEXT, payload TEXT);
        CREATE TABLE relationships(scope_key TEXT PRIMARY KEY, payload TEXT);
        PRAGMA user_version=3;
    ''')
    legacy_memory = {'id': 'old', 'tenant_id': 'default', 'layer': 'persona', 'persona_id': 'shizuku',
                     'audience': 'shareable', 'kind': 'note', 'content': 'legacy fact',
                     'confidence': 0.9, 'evidence': ['admin.manual']}
    db.execute('INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
               ('old', 'owner', 'default', 'persona', 'shizuku', '', '', '', 'shareable',
                'note', 'hash', json.dumps(legacy_memory)))
    db.execute('INSERT INTO relationships VALUES(?,?)', ('legacy-digest', json.dumps({'affection': 66})))
    db.commit()
    return db


def test_v4_migration_isolates_legacy_relationships_and_marks_unknown_times(tmp_path):
    path = tmp_path / 'chat.sqlite3'
    make_v3_database(path).close()
    store = SQLiteStore(path)
    try:
        assert store.db.execute('PRAGMA user_version').fetchone()[0] == 4
        assert store.db.execute('SELECT COUNT(*) FROM relationships').fetchone()[0] == 0
        legacy = store.legacy_relationship_tables()
        assert legacy == {'relationships_legacy_v3': 1}
        item = store.memory_get('old')
        assert item.importance == 0.5 and item.importance_source == 'migration'
        assert item.created_at > 0 and item.migration_defaulted is True
        report = store.migration_report()
        assert report['details']['legacy_relationship_rows'] == 1
        assert report['details']['created_at_backfilled'] == 1
        assert list(tmp_path.glob('*.pre-memory-v4-*.bak'))
    finally:
        store.close()
    reopened = SQLiteStore(path)
    try:
        # Re-running the migration is a no-op and never duplicates the legacy table.
        assert reopened.db.execute('PRAGMA user_version').fetchone()[0] == 4
        assert reopened.legacy_relationship_tables() == {'relationships_legacy_v3': 1}
    finally:
        reopened.close()
