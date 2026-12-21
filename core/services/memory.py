from dataclasses import replace
import json
import asyncio
import time
import uuid
from core.contracts import *
from core.observability import redact

from core.services.memory_validation import KINDS, LAYERS, validate_fields
LAYER_PRIORITY = {'world': 4, 'user': 2, 'session': 1}


def _visible(item, ctx):
    """Layer-aware visibility; never crosses tenant or exposes another speaker."""
    if item.tenant_id != ctx.conversation.tenant_id:
        return False
    persona_id = ctx.persona.id if getattr(ctx, 'persona', None) else ''
    person_id = ctx.state.get('memory_person_id', '') if hasattr(ctx, 'state') else ''
    actor_id = ctx.actor.platform_user_id
    if item.layer == 'world':
        return True
    if item.layer == 'user':
        if not ctx.config.values['memory'].get('user_enabled', True):
            return False
        if item.persona_id != persona_id or item.person_id != person_id:
            return False
        if item.audience == 'private':
            return ctx.conversation.conversation_type == 'private'
        return item.audience == 'shareable'
    if item.layer == 'session':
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
                                       persona_id=q.persona_id, person_id=q.person_id if q.layer == 'user' else None,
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


KIND_IMPORTANCE = {'profile': 0.6, 'preference': 0.55, 'relationship': 0.7,
                   'favorite': 0.6, 'manual': 0.5, 'note': 0.4}


class MemoryService:
    def __init__(self, store, registry, clock=None):
        self.store, self.registry = store, registry
        self.now = clock or time.time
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
        ]
        if settings.get('user_enabled', True) and person_id:
            queries.append(MemoryQuery(conversation.tenant_id, 'user', persona_id=persona_id,
                                       person_id=person_id, limit=maximum, text=text))
        queries.append(MemoryQuery(conversation.tenant_id, 'session', persona_id=persona_id,
                                   conversation_key=conversation.key, actor_id=actor_id, limit=maximum, text=text))
        if conversation.conversation_type == 'group':
            queries.append(MemoryQuery(conversation.tenant_id, 'session', persona_id=persona_id,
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
        from core.services.retrieval import score as retrieve_scores
        docs = {i:m.content for i,m in valid.items() if i not in superseded and m.evidence and m.confidence>=settings['min_confidence']}
        scores = await asyncio.to_thread(retrieve_scores,text,docs,settings.get('retrieval',{}).get('algorithm','bm25'),
            settings.get('embedding') or ctx.config.values['persona'].get('embedding'),ctx.state.get('index_scope',ctx.conversation.key+persona_id)+':memory',ctx.state.get('retrieval_previous',''), settings.get('retrieval'))
        hits = {layer: [] for layer in LAYERS}
        default_half_life = float(settings.get('decay_half_life_days', 180))
        by_kind = settings.get('decay_half_life_by_kind', {}) or {}
        importance_weight = float(settings.get('importance_weight', 1.0))
        pinned_floor = float(settings.get('pinned_decay_floor', 1.0))
        now = self.now()
        diagnostics = []
        for item in valid.values():
            # Permission/ownership, supersede, evidence and confidence gates are applied
            # before scoring: importance and freshness can never bypass them.
            if item.id in superseded or not item.evidence or item.confidence < settings['min_confidence']:
                continue
            relevance = scores.get(item.id,0.)
            if relevance < settings.get("match_threshold", 0.):
                continue
            created = item.last_confirmed_at or item.created_at or 0.0
            age = now - created if created else 0.0
            if age < 0:
                # Bounded tolerance for clocks that drifted; diagnosable, not trusted.
                diagnostics.append('memory.future_timestamp')
                age = 0.0
            half_life = float(by_kind.get(item.kind, default_half_life)) * 86400.0 * (1 + settings.get('importance_strength', 4.0) * item.importance)
            decay = 1.0 if item.layer == 'world' else 2 ** (-age / max(1.0, half_life))
            decay = max(decay, pinned_floor if item.pinned else 0.0)
            importance = min(1.0, max(0.0, float(item.importance)))
            importance_factor = (1.0 + importance_weight * importance) / (1.0 + importance_weight)
            confidence_factor = min(1.0, max(0.0, float(item.confidence)))
            score = relevance * confidence_factor * importance_factor * decay
            why = []
            if item.pinned:
                why.append('pinned')
            if relevance >= 0.5:
                why.append('relevance')
            if importance >= 0.7:
                why.append('importance')
            if decay < 0.5:
                why.append('decayed')
            hits[item.layer].append(MemoryHit(item, score, ';'.join(why) or 'owner', {
                'relevance': round(relevance, 6), 'confidence': round(confidence_factor, 6),
                'importance': round(importance_factor, 6), 'decay': round(decay, 6)}))
        merged, seen, stats, reasons = [], set(), {}, list(diagnostics)
        for layer in LAYERS:
            ordered = sorted(hits[layer], key=lambda h: (h.score, h.item.created_at), reverse=True)
            quota = limits.get(layer, 6 if layer == 'session' else 4)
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
        total = settings['total_top_k']
        if len(merged) > total:
            reasons.append('memory.total_budget')
        result = merged[:total]
        for layer in LAYERS:
            stats[layer]['injected'] = sum(h.item.layer == layer for h in result)
            stats[layer]['trimmed'] = stats[layer]['queried'] - stats[layer]['injected']
        ctx.state['memory_degrade_reason'] = list(dict.fromkeys(reasons))
        ctx.trace.append({'event': 'memory.retrieve', 'layers': stats,
                          'items': [{'id': h.item.id, 'hash': digest(h.item.content), 'layer': h.item.layer, 'source_conversation_key': h.item.source_conversation_key,
                                     'score': round(h.score, 6), 'why': h.why,
                                     'components': dict(h.components)} for h in result],
                          'persona_id': persona_id, 'person_hash': digest(person_id),
                          'conversation_hash': digest(conversation.key), 'degrade_reason': list(dict.fromkeys(reasons)),
                          'clock': now})
        return result

    def parse_facts(self, value, payload, config):
        """Automatic extraction writes speaker-private session memory only."""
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
            # The extractor may only suggest importance; core derives the stored value
            # from kind, confidence and evidence quality so a model cannot overrank a fact.
            suggestion = fact.get('importance', 0.5)
            if type(suggestion) not in (int, float) or not 0 <= suggestion <= 1:
                suggestion = 0.5
            base = KIND_IMPORTANCE.get(fact['kind'], 0.5)
            evidence_quality = min(1.0, len(evidence) / 2.0)
            importance = round(min(1.0, max(0.0, 0.5 * base + 0.2 * suggestion
                                          + 0.2 * float(confidence) + 0.1 * evidence_quality)), 4)
            result.append(MemoryItem(
                id=digest(['session', persona_id, conv.key, actor.platform_user_id, content.strip().casefold()]),
                tenant_id=conv.tenant_id, layer='session', persona_id=persona_id, source_conversation_key=conv.key,
                person_id=memory_person_id, conversation_key=conv.key, actor_id=actor.platform_user_id,
                audience='private', kind=fact['kind'], content=content, source='extractor',
                confidence=confidence, created_at=self.now(), origin_conversation=conv.key, evidence=evidence,
                importance=importance, importance_source='extractor'))
            if memory_person_id and fact['kind'] in ('profile', 'preference', 'favorite', 'relationship'):
                result.append(replace(result[-1], id=digest(['user', persona_id, memory_person_id, conv.key, content]),
                                      layer='user', conversation_key='', actor_id=''))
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
            if not item.supersedes and not (current and item.source=='admin' and not item.last_confirmed_at):
                from core.services.memory_confirmation import confirmation
                replaced = {m.supersedes for m in combined.values()}
                old = next((m for m in combined.values() if m.id not in replaced
                            and confirmation(m,item) is not None), None)
                if old:
                    item = confirmation(old,item)
                    if item == old:
                        continue
                    identity = (memory_owner_key(item),memory_content_hash(item.content))
                    duplicate = item.id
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
