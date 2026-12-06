from dataclasses import replace
import json
import time
import uuid
from core.contracts import *
from core.observability import redact

from core.services.memory_validation import KINDS, LAYERS, validate_fields
LAYER_PRIORITY = {'world': 4, 'persona': 3, 'persona_person': 2, 'persona_session': 1}


def _visible(item, ctx):
    """Layer-aware visibility; never crosses tenant or exposes another speaker."""
    if item.tenant_id != ctx.conversation.tenant_id:
        return False
    persona_id = ctx.persona.id if getattr(ctx, 'persona', None) else ''
    person_id = ctx.state.get('memory_person_id', '') if hasattr(ctx, 'state') else ''
    actor_id = ctx.actor.platform_user_id
    if item.layer == 'world':
        return True
    if item.layer == 'persona':
        return item.persona_id == persona_id
    if item.layer == 'persona_person':
        if not ctx.config.values['memory'].get('persona_person_enabled', True):
            return False
        if item.persona_id != persona_id or item.person_id != person_id:
            return False
        if item.audience == 'private':
            return ctx.conversation.conversation_type == 'private'
        return item.audience == 'shareable'
    if item.layer == 'persona_session':
        if item.persona_id != persona_id or item.conversation_key != ctx.conversation.key:
            return False
        if item.audience == 'group':
            return ctx.conversation.conversation_type == 'group' and not item.actor_id
        return item.audience == 'private' and item.actor_id == actor_id
    return False


class BuiltinMemory:
    def __init__(self, store):
        self.store = store

    async def query(self, q):
        items = self.store.memory_list(layer=q.layer, tenant_id=q.tenant_id,
                                       persona_id=q.persona_id, person_id=q.person_id if q.layer == 'persona_person' else None,
                                       conversation_key=q.conversation_key, actor_id=q.actor_id)
        return [MemoryHit(item, 1, 'owner') for item in items if not q.kinds or item.kind in q.kinds][:q.limit]

    async def upsert(self, item):
        self.store.commit_job('memory:' + uuid.uuid4().hex, [{'op': 'memory.upsert', 'item': plain(item)}])

    async def delete(self, item_id):
        self.store.commit_job('delete:' + uuid.uuid4().hex, [{'op': 'memory.delete', 'id': item_id}])

    async def export(self):
        return json.dumps(plain(self.store.memory_list()), ensure_ascii=False).encode()

    async def import_(self, data):
        items = [MemoryItem(**item) for item in json.loads(data)]
        self.store.commit_job('import:' + uuid.uuid4().hex,
                              [{'op': 'memory.upsert', 'item': plain(item)} for item in items])


class MemoryService:
    def __init__(self, store, registry):
        self.store, self.registry = store, registry
        self.builtin = BuiltinMemory(store)
        self.providers = {}

    def close(self):
        for provider in self.providers.values():
            close = getattr(provider, 'close', None)
            if close:
                close()
        self.providers.clear()

    def backend(self, settings, capabilities=None):
        if settings['backend'] == 'builtin':
            return self.builtin
        name = settings['provider']
        factory = (capabilities if capabilities is not None else self.registry().capabilities).get('memory:' + name)
        if not factory:
            raise ValueError('Memory provider unavailable')
        key = (name, id(factory))
        if key not in self.providers:
            provider = factory()
            if not all(callable(getattr(provider, method, None)) for method in ('query', 'upsert', 'delete', 'export', 'import_')):
                raise ValueError('Invalid MemoryStore provider')
            self.providers[key] = provider
        return self.providers[key]

    async def listing(self, settings, capabilities=None):
        backend = self.backend(settings, capabilities)
        if backend is self.builtin:
            return self.store.memory_list()
        async with __import__('asyncio').timeout(30):
            data = await backend.export()
        return [MemoryItem(**item) for item in json.loads(data)]

    async def get(self, item_id, settings):
        return next((item for item in await self.listing(settings) if item.id == item_id), None)

    async def retrieve(self, ctx, text):
        settings = ctx.config.values['memory']
        if not settings['enabled']:
            return []
        backend = self.backend(settings, ctx.state.get('capabilities'))
        persona_id = ctx.persona.id if getattr(ctx, 'persona', None) else ''
        person_id = ctx.state.get('memory_person_id', '')
        actor_id = ctx.actor.platform_user_id
        conversation = ctx.conversation
        limits = settings.get('layer_limits', {})
        maximum = settings.get('max_items', 300)
        queries = [
            MemoryQuery(conversation.tenant_id, 'world', limit=maximum, text=text),
            MemoryQuery(conversation.tenant_id, 'persona', persona_id=persona_id, limit=maximum, text=text),
        ]
        if settings.get('persona_person_enabled', True) and person_id:
            queries.append(MemoryQuery(conversation.tenant_id, 'persona_person', persona_id=persona_id,
                                       person_id=person_id, limit=maximum, text=text))
        queries.append(MemoryQuery(conversation.tenant_id, 'persona_session', persona_id=persona_id,
                                   conversation_key=conversation.key, actor_id=actor_id, limit=maximum, text=text))
        if conversation.conversation_type == 'group':
            queries.append(MemoryQuery(conversation.tenant_id, 'persona_session', persona_id=persona_id,
                                       conversation_key=conversation.key, limit=maximum, text=text))
        candidates = []
        for query in queries:
            async with __import__('asyncio').timeout(10):
                candidates.extend(await backend.query(query))
        from core.contracts.validation import validate_contract
        valid = {}
        for hit in candidates:
            validate_contract(hit.item)
            self.store._validate_memory(hit.item)
            if _visible(hit.item, ctx):
                valid[hit.item.id] = hit.item
        # A successor hides the old item even when its own confidence is low.
        superseded = {item.supersedes for item in valid.values() if item.supersedes}
        grams = lambda value: {value[i:i + 2] for i in range(max(1, len(value) - 1))}
        query_grams = grams(text.casefold())
        hits = {layer: [] for layer in LAYERS}
        for item in valid.values():
            if item.id in superseded or not item.evidence or item.confidence < settings['min_confidence']:
                continue
            score = len(query_grams & grams(item.content.casefold())) / max(1, len(query_grams))
            hits[item.layer].append(MemoryHit(item, score, 'pinned' if item.pinned else 'owner'))
        merged, seen, stats, reasons = [], set(), {}, []
        for layer in LAYERS:
            ordered = sorted(hits[layer], key=lambda h: (h.score, h.item.pinned, h.item.created_at), reverse=True)
            quota = limits.get(layer, 6 if layer == 'persona_session' else 4)
            selected = []
            for hit in ordered:
                content_hash = memory_content_hash(hit.item.content)
                if content_hash in seen:
                    reasons.append('memory.duplicate')
                    continue
                if len(selected) >= quota:
                    reasons.append('memory.layer_budget.' + layer)
                    continue
                seen.add(content_hash)
                selected.append(hit)
            stats[layer] = {'queried': sum(i.layer == layer for i in valid.values()), 'selected': len(selected)}
            merged.extend(selected)
        total = settings.get('total_top_k', settings.get('top_k', 12))
        if len(merged) > total:
            reasons.append('memory.total_budget')
        result = merged[:total]
        for layer in LAYERS:
            stats[layer]['injected'] = sum(h.item.layer == layer for h in result)
            stats[layer]['trimmed'] = stats[layer]['queried'] - stats[layer]['injected']
        ctx.state['memory_degrade_reason'] = list(dict.fromkeys(reasons))
        ctx.trace.append({'event': 'memory.retrieve', 'layers': stats,
                          'items': [{'id': h.item.id, 'hash': digest(h.item.content), 'layer': h.item.layer} for h in result],
                          'persona_id': persona_id, 'person_hash': digest(person_id),
                          'conversation_hash': digest(conversation.key), 'degrade_reason': list(dict.fromkeys(reasons))})
        return result

    def parse_facts(self, value, payload, config):
        """Automatic extraction writes speaker-private persona_session memory only."""
        conv = ConversationKey(**payload['conversation'])
        actor = ActorKey(**payload['actor'])
        persona_id = payload.get('persona_id', '')
        memory_person_id = payload.get('memory_person_id', '')
        if not persona_id:
            return []
        messages = self.store.messages(conv.key)
        if payload.get('source_turn'):
            cutoff = [i for i, m in enumerate(messages) if m['turn_id'] == payload['source_turn']]
            messages = messages[:cutoff[-1] + 1] if cutoff else []
        source_ids = {m['id'] for m in messages
                      if m['role'] == 'user' and json.loads(m['actor'])['platform_user_id'] == actor.platform_user_id}
        result = []
        facts = value.get('facts', []) if isinstance(value, dict) else []
        if not isinstance(facts, list):
            return []
        for fact in facts[:config['memory']['max_items']]:
            if not isinstance(fact, dict) or fact.get('kind') not in KINDS:
                continue
            evidence_value = fact.get('evidence', [])
            if not isinstance(evidence_value, list) or any(not isinstance(e, str) for e in evidence_value):
                continue
            evidence = tuple(e for e in evidence_value if e in source_ids)
            if not evidence:
                continue
            confidence = fact.get('confidence', 0)
            content = fact.get('content', '')
            try:
                content = validate_fields(fact['kind'], content, confidence, False)
            except ValueError:
                continue
            result.append(MemoryItem(
                id=digest(['persona_session', persona_id, conv.key, actor.platform_user_id, content.strip().casefold()]),
                tenant_id=conv.tenant_id, layer='persona_session', persona_id=persona_id,
                person_id=memory_person_id, conversation_key=conv.key, actor_id=actor.platform_user_id,
                audience='private', kind=fact['kind'], content=content, source='extractor',
                confidence=confidence, created_at=time.time(), origin_conversation=conv.key, evidence=evidence))
        return result

    async def apply_external(self, settings, items, job_id):
        backend = self.backend(settings)
        existing = await self.listing(settings)
        combined = {item.id: item for item in existing}
        identities = {(memory_owner_key(item), memory_content_hash(item.content)): item.id for item in existing}
        writes, removals = [], []
        for item in items:
            identity = (memory_owner_key(item), memory_content_hash(item.content))
            duplicate = identities.get(identity)
            from core.contracts.validation import validate_contract
            validate_contract(item)
            self.store._validate_memory(item)
            current = combined.get(item.id)
            if current and memory_owner_key(current) != memory_owner_key(item):
                raise ValueError('Memory ownership is immutable')
            if duplicate and duplicate != item.id and item.supersedes != duplicate:
                continue
            if item.supersedes:
                old = combined.get(item.supersedes)
                if not old or memory_owner_key(old) != memory_owner_key(item):
                    raise ValueError('Invalid remote supersedes')
            combined[item.id] = item
            identities[identity] = item.id
            writes.append(item)
        maximum = settings.get('max_items', 300)
        owners = {(memory_owner_key(item)) for item in writes}
        for owner in owners:
            group = [item for item in combined.values() if memory_owner_key(item) == owner]
            pinned = [item for item in group if item.pinned]
            if len(pinned) > maximum:
                raise ValueError('Pinned remote memories exceed capacity')
            removable = sorted((item for item in group if not item.pinned), key=lambda item: item.created_at)
            removals.extend(item.id for item in removable[:max(0, len(group) - maximum)])
        for item in writes:
            if item.id not in removals:
                async with __import__('asyncio').timeout(30):
                    await backend.upsert(item)
        for item_id in removals:
            async with __import__('asyncio').timeout(30):
                await backend.delete(item_id)

    async def migration_preview(self, source, target):
        items = await self.listing(source)
        return {'count': len(items), 'items': plain(items), 'hash': digest(plain(items)),
                'source': source, 'target': target}
