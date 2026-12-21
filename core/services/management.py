"""Local administrator memory operations. Business writes go through CommitPort."""
from dataclasses import replace
import json
import time
from types import SimpleNamespace
import uuid
from core.contracts import *
from core.services.memory_validation import KINDS, LAYERS, validate_fields

LAYER_NAMES = {'world': '世界观', 'persona': '角色自身', 'user': '角色×用户', 'session': '角色×会话'}


class PreviewConflict(ValueError):
    pass


class MemoryConflict(PublicError):
    pass


class Management:
    tenant_id = 'default'  # The local HTTP administrator is scoped to this tenant.

    def __init__(self, runtime):
        self.runtime = runtime
        self.previews = {}

    def context(self, key, actor_id='local'):
        if not isinstance(actor_id, str) or not actor_id or len(actor_id) > 128:
            raise ValueError('Invalid actor')
        conv = self._conversation(key)
        actor = ActorKey(conv.tenant_id, conv.channel_id, actor_id)
        config = self.runtime.config.snapshot()
        person, mode, shared_key = self.runtime.identity.resolve(conv, actor, config.values)
        persona = self.runtime.personas.select(self.runtime.store, conv, person, config.values['persona']['default'])
        return SimpleNamespace(conversation=conv, actor=actor, person=person, persona=persona, config=config,
                               trace=[], turn_id='admin:' + uuid.uuid4().hex,
                               state={'link_mode': mode, 'capabilities': dict(self.runtime.plugins.capabilities),
                                      'shared_key': shared_key, 'memory_person_id': self.runtime.identity.memory_person(actor)})

    def _conversation(self, key):
        if not isinstance(key, str):
            raise ValueError('Invalid conversation')
        parts = json.loads(key)
        if not isinstance(parts, list) or len(parts) != 5 or parts[0] != self.tenant_id:
            raise ValueError('Unknown conversation')
        conv = ConversationKey(*parts)
        from core.contracts.validation import validate_contract
        validate_contract(conv)
        if conv.key != key or not self.runtime.store.db.execute('SELECT 1 FROM conversations WHERE key=?', (key,)).fetchone():
            raise ValueError('Unknown conversation')
        return conv

    def payload(self, ctx):
        messages = self.runtime.store.messages(ctx.conversation.key)
        return {'conversation': plain(ctx.conversation), 'actor': plain(ctx.actor), 'person': plain(ctx.person),
                'persona_id': ctx.persona.id, 'memory_person_id': ctx.state['memory_person_id'],
                'mode': ctx.state['link_mode'], 'backend': ctx.config.values['memory']['backend'],
                'provider': ctx.config.values['memory']['provider'],
                'source_turn': messages[-1]['turn_id'] if messages else 'empty-at-request'}

    def settings(self):
        return self.runtime.config.values['memory']

    async def _items(self):
        return [i for i in await self.runtime.memory.listing(self.settings()) if i.tenant_id == self.tenant_id]

    async def _get(self, mid):
        return next((i for i in await self._items() if i.id == mid), None)

    def _view(self, item):
        value = plain(item)
        conversations = {r['key']: r for r in self.runtime.store.conversations() if json.loads(r['key'])[0] == self.tenant_id}
        personas = {p['id']: p['name'] for p in self.runtime.personas.listing()}
        value['revision'] = self.runtime.store.memory_revision(item.id)
        value.update(persona_name=personas.get(item.persona_id, item.persona_id),
                     layer_label=LAYER_NAMES[item.layer], person_label=item.person_id,
                     actor_label=item.actor_id or ('群内共享' if item.audience == 'group' else ''))
        conv = conversations.get(item.conversation_key)
        value['conversation_title'] = conv['title'] if conv else item.conversation_key[:64]
        value['conversation_type'] = json.loads(item.conversation_key)[2] if item.conversation_key else ''
        value['conversation_missing'] = bool(item.conversation_key and not conv)
        origin = conversations.get(item.origin_conversation)
        value['origin_conversation_title'] = origin['title'] if origin else item.origin_conversation[:64]
        value['origin_conversation_missing'] = bool(item.origin_conversation and not origin)
        memory = self.settings()
        half_life = float((memory.get('decay_half_life_by_kind') or {}).get(
            item.kind, memory.get('decay_half_life_days', 180))) * 86400.0
        age = max(0.0, self.runtime.memory.now() - (item.last_confirmed_at or item.created_at or self.runtime.memory.now()))
        decay = 2 ** (-age / max(1.0, half_life))
        if item.pinned:
            decay = max(decay, float(memory.get('pinned_decay_floor', 1.0)))
        value['age_days'] = round(age / 86400.0, 2)
        value['decay_preview'] = round(decay, 4)
        value['importance'] = item.importance
        value['importance_source'] = item.importance_source
        return value

    async def list_memory(self, filters=None):
        filters = filters or {}
        if filters.get('layer') and filters['layer'] not in LAYERS:
            raise ValueError('Invalid layer')
        items = await self._items()
        for key in ('layer', 'persona_id', 'person_id', 'conversation_key', 'actor_id'):
            if filters.get(key) is not None and filters[key] != '':
                items = [i for i in items if getattr(i, key) == filters[key]]
        if filters.get('q'):
            items = [i for i in items if filters['q'].casefold() in i.content.casefold()]
        items.sort(key=lambda i: i.created_at, reverse=True)
        offset, limit = int(filters.get('offset') or 0), int(filters.get('limit') or 1000)
        if offset < 0 or not 1 <= limit <= 10000:
            raise ValueError('Invalid pagination')
        return [self._view(i) for i in items[offset:offset + limit]]

    async def summary(self):
        items = await self._items()
        layers, personas = {layer: 0 for layer in LAYERS}, {}
        for item in items:
            layers[item.layer] += 1
            counts = personas.setdefault(item.persona_id, {layer: 0 for layer in LAYERS})
            counts[item.layer] += 1
        return {'layers': layers, 'personas': personas, 'total': len(items),
                'legacy': len(self.legacy_list()), 'compose_available': bool(self.runtime.config.values['llm']['providers'])}

    async def _write(self, items, job_id=None, *, manual=False):
        items = list(items)
        if not items:
            return {'state': 'done', 'count': 0}
        if self.settings()['backend'] == 'builtin':
            self.runtime.store.commit_job(job_id or 'admin-memory:' + uuid.uuid4().hex,
                                          [{'op': 'memory.upsert', 'item': plain(i), 'maximum': self.settings()['max_items'],
                                            'manual': manual} for i in items])
            return {'state': 'done', 'count': len(items)}
        with self.runtime.store.transaction():
            jid = self.runtime.store.enqueue('external_memory', {'settings': plain(self.settings()), 'items': plain(items)}, job_id)
            self.runtime.store.audit('memory.write.queued', {'job_id': jid, 'count': len(items)})
        return {'state': 'pending', 'job_id': jid, 'count': len(items)}

    def _validate(self, item):
        from core.contracts.validation import validate_contract
        validate_contract(item)
        self.runtime.store._validate_memory(item)
        if item.tenant_id != self.tenant_id:
            raise ValueError('Unknown memory')
        return validate_fields(item.kind, item.content, item.confidence, item.pinned)

    def _build(self, body):
        if not isinstance(body, dict):
            raise ValueError('Invalid memory')
        allowed = {'layer', 'persona_id', 'person_id', 'conversation_key', 'actor_id', 'origin_conversation',
                   'audience', 'kind', 'content', 'confidence', 'pinned', 'supersedes', 'importance'}
        if set(body) - allowed:
            raise ValueError('Unsupported memory field')
        layer = body.get('layer')
        if layer not in LAYERS:
            raise ValueError('Invalid memory layer')
        owners = {k: body.get(k, '') for k in ('persona_id', 'person_id', 'conversation_key', 'actor_id')}
        if any(not isinstance(v, str) or len(v) > 2000 for v in owners.values()):
            raise ValueError('Invalid owner')
        if layer != 'world':
            if not owners['persona_id']:
                raise ValueError('persona_id is required')
            resolved = self.runtime.personas.resolve(owners['persona_id']).id
            if resolved != owners['persona_id']:
                raise ValueError('Use canonical persona id')
        audience = body.get('audience', 'private' if layer in ('user', 'session') else 'shareable')
        if layer == 'session':
            conv = self._conversation(owners['conversation_key'])
            if audience == 'group':
                if conv.conversation_type != 'group':
                    raise ValueError('Not a group')
            elif audience == 'private':
                actor = ActorKey(self.tenant_id, conv.channel_id, owners['actor_id'])
                stable_person = self.runtime.identity.memory_person(actor)
                if owners['person_id'] and owners['person_id'] != stable_person:
                    raise ValueError('Session person does not match actor')
                owners['person_id'] = stable_person
        origin = body.get('origin_conversation', owners['conversation_key'])
        if origin:
            self._conversation(origin)
        content = validate_fields(body.get('kind', 'note'), body.get('content', ''),
                                  body.get('confidence', 1.0), body.get('pinned', False))
        item = MemoryItem(id=uuid.uuid4().hex, tenant_id=self.tenant_id, layer=layer, **owners,
                          audience=audience, kind=body.get('kind', 'note'), content=content, source='admin',
                          confidence=body.get('confidence', 1.0), created_at=time.time(),
                          origin_conversation=origin, evidence=('admin.manual',), pinned=body.get('pinned', False),
                          supersedes=body.get('supersedes'), importance=body.get('importance', 0.5),
                          importance_source='admin')
        self._validate(item)
        return item

    async def _check_supersedes(self, item):
        if item.supersedes:
            old = await self._get(item.supersedes)
            if not old or old.id == item.id or memory_owner_key(old) != memory_owner_key(item):
                raise ValueError('Invalid supersedes target')

    async def save_memory(self, body, item_id=None):
        if not isinstance(body, dict):
            raise ValueError('Invalid memory')
        if item_id:
            body = dict(body)
            expected = body.pop('revision', None)
            existing = await self._get(item_id)
            if not existing:
                raise ValueError('Unknown memory')
            if expected is not None and expected != self.runtime.store.memory_revision(item_id):
                raise MemoryConflict('记忆已被其他核心修改，请刷新后重试')
            if set(body) - {'content', 'kind', 'audience', 'confidence', 'pinned', 'importance'}:
                raise ValueError('Memory ownership is immutable')
            item = replace(existing, **body)
            if 'importance' in body:
                item = replace(item, importance_source='admin')
            item = replace(item, content=self._validate(item))
        else:
            item = self._build(body)
            from core.services.memory_confirmation import confirmation
            candidates = await self._items()
            superseded = {m.supersedes for m in candidates}
            for existing in candidates:
                if existing.id in superseded:
                    continue
                confirmed = confirmation(existing,item)
                if confirmed is not None:
                    item = replace(confirmed,last_confirmed_at=max(confirmed.last_confirmed_at,item.created_at))
                    break
        await self._check_supersedes(item)
        result = await self._write([item], manual=True)
        fresh = await self._get(item.id) or item
        return {'item': self._view(fresh), **result}

    async def delete_memory(self, mid, expected_revision=None):
        item = await self._get(mid)
        if not item:
            raise ValueError('Unknown memory')
        if expected_revision is not None and expected_revision != self.runtime.store.memory_revision(mid):
            raise MemoryConflict('记忆已被其他核心修改，请刷新后重试')
        if self.settings()['backend'] == 'builtin':
            self.runtime.store.commit_job('admin-delete:' + uuid.uuid4().hex, [{'op': 'memory.delete', 'id': mid}])
        else:
            with self.runtime.store.transaction():
                self.runtime.store.enqueue('external_delete', {'settings': plain(self.settings()), 'id': mid})
                self.runtime.store.audit('memory.delete', {'id': mid, 'layer': item.layer})

    async def compose(self, layer, persona_id, description):
        if layer != 'world':
            raise ValueError('Compose is only available for world and persona')
        if not isinstance(description, str) or not description.strip() or len(description) > 8000:
            raise ValueError('Invalid description')
        if not self.runtime.config.values['llm']['providers']:
            raise ValueError('需要配置真实模型提供商')
        if layer == 'world' and persona_id:
            raise ValueError('World memory has no persona')
        persona = self.runtime.personas.resolve(persona_id) if layer == 'persona' and persona_id else None
        if layer == 'persona' and not persona:
            raise ValueError('persona_id is required')
        ctx = SimpleNamespace(turn_id='compose:' + uuid.uuid4().hex, trace=[], config=self.runtime.config.snapshot())
        value = await self.runtime.aux.run('compose_' + layer, {'description': description, 'persona': persona.name if persona else ''}, ctx)
        if not isinstance(value, dict) or set(value) != {'items'} or not isinstance(value['items'], list) or len(value['items']) > 100:
            raise ValueError('Invalid composed items')
        drafts = []
        for raw in value['items']:
            if not isinstance(raw, dict) or set(raw) - {'kind', 'content', 'confidence', 'pinned'}:
                raise ValueError('Invalid composed item')
            content = validate_fields(raw.get('kind', 'note'), raw.get('content', ''), raw.get('confidence', .9), raw.get('pinned', False))
            drafts.append({'kind': raw.get('kind', 'note'), 'content': content,
                           'confidence': raw.get('confidence', .9), 'pinned': raw.get('pinned', False)})
        self.runtime.store.audit('memory.compose', {'layer': layer, 'persona_id': persona.id if persona else '', 'count': len(drafts)})
        return {'layer': layer, 'persona_id': persona.id if persona else '', 'items': drafts,
                'warnings': [] if drafts else ['模型未生成可导入条目']}

    def _preview(self, items, **extra):
        now = time.time()
        self.previews = {k: v for k, v in self.previews.items() if now - v['at'] < 600}
        if len(self.previews) >= 100:
            self.previews.pop(next(iter(self.previews)))
        token, hash_value = uuid.uuid4().hex, digest(plain(items))
        self.previews[token] = {'at': now, 'items': items, 'hash': hash_value,
                                'generation': self.runtime.config.generation, **extra}
        return token, hash_value

    async def import_preview(self, document, source='import'):
        if not isinstance(document, dict) or set(document) != {'schema_version', 'items'} or type(document['schema_version']) is not int or document['schema_version'] != 1:
            raise ValueError('Invalid import document')
        if len(json.dumps(document, ensure_ascii=False).encode()) > 1024 * 1024:
            raise ValueError('Import exceeds 1 MB')
        raw_items = document['items']
        if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= 500 or source not in ('import', 'compose', 'legacy'):
            raise ValueError('Invalid import items')
        items = []
        for raw in raw_items:
            item = self._build(raw)
            if source == 'compose' and item.layer not in ('world', 'persona'):
                raise ValueError('Compose layer is invalid')
            item = replace(item, source=source, evidence=('admin.compose' if source == 'compose' else 'import',))
            await self._check_supersedes(item)
            items.append(item)
        existing = await self._items()
        identities = {(memory_owner_key(i), memory_content_hash(i.content)) for i in existing}
        duplicates = 0
        for item in items:
            identity = (memory_owner_key(item), memory_content_hash(item.content))
            duplicates += identity in identities
            identities.add(identity)
        groups = {layer: sum(i.layer == layer for i in items) for layer in LAYERS}
        token, hash_value = self._preview(items)
        return {'token': token, 'hash': hash_value, 'count': len(items), 'duplicates': duplicates,
                'conflicts': duplicates, 'groups': groups, 'items': [self._view(i) for i in items]}

    def _consume(self, token, expected_hash):
        preview = self.previews.get(token)
        if not preview or preview['hash'] != expected_hash or time.time() - preview['at'] > 600 or preview['generation'] != self.runtime.config.generation:
            raise PreviewConflict('Preview expired or configuration changed')
        return preview

    async def import_execute(self, token, expected_hash, on_conflict='skip'):
        preview = self._consume(token, expected_hash)
        if on_conflict not in ('skip', 'replace', 'supersede'):
            raise ValueError('Invalid conflict policy')
        existing = await self._items()
        by_identity = {(memory_owner_key(i), memory_content_hash(i.content)): i for i in existing}
        writes = []
        for item in preview['items']:
            identity = (memory_owner_key(item), memory_content_hash(item.content))
            old = by_identity.get(identity)
            if old:
                if on_conflict == 'skip':
                    continue
                if on_conflict == 'replace':
                    item = replace(item, id=old.id, created_at=old.created_at, supersedes=old.supersedes)
                else:
                    item = replace(item, supersedes=old.id)
            writes.append(item)
            by_identity[identity] = item
        result = await self._write(writes, 'memory-import:' + token)
        self.runtime.store.audit('memory.import', {'count': len(writes), 'hash': expected_hash, 'on_conflict': on_conflict})
        self.previews.pop(token, None)
        return {**result, 'skipped': len(preview['items']) - len(writes)}

    def relationship_report(self):
        """Read-only view of the v4 relationship migration: no secrets, no payloads."""
        return {'migration': self.runtime.store.migration_report('memory_v4'),
                'legacy_tables': self.runtime.store.legacy_relationship_tables(),
                'hint': '旧关系无法从摘要键还原到 persona；已隔离保存，需人工确认归属。'}

    async def export_document(self, filters=None):
        items = await self.list_memory({**(filters or {}), 'limit': 10000})
        keys = ('layer', 'persona_id', 'person_id', 'conversation_key', 'actor_id', 'origin_conversation',
                'audience', 'kind', 'content', 'confidence', 'pinned', 'importance')
        return {'schema_version': 1, 'items': [{k: i[k] for k in keys} for i in items]}

    def legacy_list(self):
        # Legacy owner hashes cannot reliably reveal tenant/persona/actor. Only entries
        # with a verified tenant or an existing default-tenant origin are shown locally.
        db = self.runtime.store.db
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='memories_legacy' AND type='table'").fetchone():
            return []
        items = []
        for row in db.execute('SELECT payload FROM memories_legacy'):
            item = json.loads(row[0])
            origin = item.get('origin_conversation', '')
            tenant = item.get('tenant_id')
            if origin:
                try:
                    tenant = json.loads(origin)[0]
                except (ValueError, TypeError, IndexError):
                    continue
            elif item.get('scope') == 'tenant':
                tenant = item.get('scope_key')
            elif item.get('scope') == 'person':
                try:
                    tenant = json.loads(item.get('scope_key', ''))[0]
                except (ValueError, TypeError, IndexError):
                    continue
            if tenant != self.tenant_id:
                continue
            item['suggested_layer'] = {'tenant': 'world', 'person': 'user'}.get(item.get('scope'), 'session')
            items.append(item)
        return items

    async def legacy_preview(self, body):
        legacy = {i['id']: i for i in self.legacy_list()}
        if not isinstance(body, dict) or not isinstance(body.get('assignments'), list) or not body['assignments']:
            raise ValueError('Assignments required')
        assigned = []
        ids = []
        for assignment in body['assignments']:
            old = legacy.get(assignment.get('legacy_id'))
            if not old:
                raise ValueError('Unknown legacy memory')
            raw = {k: v for k, v in assignment.items() if k != 'legacy_id'}
            raw.update(content=old['content'], kind=old.get('kind', 'note'), confidence=old.get('confidence', 1), pinned=old.get('pinned', False))
            assigned.append(raw)
            ids.append(old['id'])
        result = await self.import_preview({'schema_version': 1, 'items': assigned}, source='legacy')
        self.runtime.store.audit('memory.legacy.preview', {'ids': ids, 'hash': result['hash']})
        return result

    async def promote(self, mid, target_layer, confirm):
        item = await self._get(mid)
        if not item or confirm is not True:
            raise ValueError('Promotion requires confirmation')
        if target_layer == 'user' and item.layer == 'session' and item.actor_id:
            conv = self._conversation(item.conversation_key)
            person = self.runtime.identity.memory_person(ActorKey(item.tenant_id, conv.channel_id, item.actor_id))
            promoted = replace(item, id=uuid.uuid4().hex, layer=target_layer, person_id=person,
                               conversation_key='', actor_id='', audience='private', supersedes=None, created_at=time.time())
        elif target_layer == 'world' and item.layer in ('session', 'user'):
            # User-attributed facts are personal by construction; do not publish them as a persona setting.
            if item.person_id or item.actor_id or item.source == 'extractor':
                raise ValueError('User-specific facts cannot become persona settings')
            promoted = replace(item, id=uuid.uuid4().hex, layer='world', persona_id='', conversation_key='',
                               actor_id='', audience='shareable', supersedes=None, created_at=time.time())
        else:
            raise ValueError('Invalid promotion')
        self._validate(promoted)
        result = await self._write([promoted])
        self.runtime.store.audit('memory.promote', {'from': item.id, 'to': promoted.id, 'layer': target_layer})
        return {**result, 'item': self._view(promoted)}
