from pathlib import Path
import json
import os
import re
import shutil
import tempfile
import time
import uuid
import yaml
from core.services.token_estimator import estimate
from core.contracts import PERSONA_UNIT_TYPES, PersonaRender, PersonaText, PersonaUnit, digest, plain

# A/soul are immutable prompt content, not a startup-size gate. The active turn's
# configured prompt budget is enforced by S5; unused large personas must still load.
MAX_PERSONA_CHARS = None
MAX_TRIGGER_NAMES = 20
MAX_TRIGGER_NAME_CHARS = 64
MAX_UNITS = 200
MAX_UNIT_TEXT = 20000
MAX_UNIT_SCOPE = 200
UNIT_TYPES = PERSONA_UNIT_TYPES
ALWAYS_READ_TYPES = frozenset({'baseline', 'trait', 'speech', 'value', 'boundary'})
UNIT_TYPE_ORDER = {name: index for index, name in enumerate(UNIT_TYPES)}
UNIT_STATUSES = ('active', 'revoked', 'superseded')
KNOWN_BY = ('model', 'user', 'owner', 'others')
RECOMMENDED_PERSONA_CHARS = 12000


def _atomic_write(path, data):
    target = Path(path)
    temporary = target.with_name(target.name + '.tmp')
    temporary.write_bytes(data)
    os.replace(temporary, target)


def normalize_unit(raw, index=0):
    """Validate and normalize one unit; raises a readable error for bad data."""
    if not isinstance(raw, dict):
        raise ValueError('人设单元必须是对象')
    allowed = {'id', 'type', 'text', 'label', 'scope', 'known_by', 'status', 'priority', 'source',
               'evidence', 'valid_from', 'valid_to', 'supersedes', 'version', 'schema_version', 'loading'}
    extra = set(raw) - allowed
    if extra:
        raise ValueError('人设单元包含未知字段: ' + ', '.join(sorted(map(str, extra))))
    unit_id = raw.get('id') or 'unit-' + str(index + 1)
    if not isinstance(unit_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', unit_id):
        raise ValueError('人设单元 ID 格式无效')
    unit_type = raw.get('type')
    if unit_type not in UNIT_TYPES:
        raise ValueError('人设单元类型无效: ' + str(unit_type))
    text = raw.get('text')
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_UNIT_TEXT:
        raise ValueError('人设单元正文无效或过长')
    label = raw.get('label', '')
    if not isinstance(label, str) or len(label) > 80 or any(ord(ch) < 32 for ch in label):
        raise ValueError('人设单元标签无效（最多 80 字符，不含控制字符）')
    scope = raw.get('scope', 'global')
    if not isinstance(scope, str) or not scope or len(scope) > MAX_UNIT_SCOPE:
        raise ValueError('人设单元范围无效')
    if scope not in ('global', 'default') and not (scope.startswith('scene:') and len(scope) > len('scene:')):
        raise ValueError('人设单元范围应为 global 或 scene:<场景名>')
    known_by = raw.get('known_by', ['model'])
    if (not isinstance(known_by, (list, tuple)) or not known_by
            or any(not isinstance(item, str) or item not in KNOWN_BY for item in known_by)):
        raise ValueError('人设单元知悉边界无效')
    if unit_type == 'baseline' and (scope not in ('global', 'default') or 'model' not in known_by):
        raise ValueError('baseline 单元必须全局可见且对 model 可知')
    status = raw.get('status', 'active')
    if status not in UNIT_STATUSES:
        raise ValueError('人设单元状态无效')
    priority = raw.get('priority', 0)
    if not isinstance(priority, int) or not -1000 <= priority <= 1000:
        raise ValueError('人设单元优先级无效')
    source = raw.get('source', '')
    if not isinstance(source, str) or len(source) > 512:
        raise ValueError('人设单元来源无效')
    evidence = raw.get('evidence', [])
    if not isinstance(evidence, (list, tuple)) or any(not isinstance(item, str) or len(item) > 512 for item in evidence):
        raise ValueError('人设单元证据无效')
    times = []
    for name in ('valid_from', 'valid_to'):
        value = raw.get(name, 0) or 0
        if not isinstance(value, (int, float)) or value < 0 or value > 4102444800:
            raise ValueError('人设单元时效无效')
        times.append(float(value))
    if unit_type == 'baseline' and (status != 'active' or times[0] or times[1]):
        raise ValueError('baseline 单元必须有效且不能设置时效')
    supersedes = raw.get('supersedes', '') or ''
    if not isinstance(supersedes, str) or (supersedes and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', supersedes)):
        raise ValueError('人设单元替代关系无效')
    version = raw.get('version', 1)
    if not isinstance(version, int) or not 1 <= version <= 1000000:
        raise ValueError('人设单元版本无效')
    loading = raw.get('loading', 'default')
    if loading not in ('default','always','match','condition'):
        raise ValueError('无效的加载方式')
    return PersonaUnit(loading=loading, id=unit_id, type=unit_type, text=text, label=label, scope=scope,
                       known_by=tuple(dict.fromkeys(known_by)), status=status,
                       priority=priority, source=source, evidence=tuple(evidence),
                       valid_from=times[0], valid_to=times[1], supersedes=supersedes,
                       version=version)


def normalize_units(raw_units):
    if not isinstance(raw_units, list) or len(raw_units) > MAX_UNITS:
        raise ValueError('人设单元列表无效')
    units = [normalize_unit(raw, index) for index, raw in enumerate(raw_units)]
    ids = [unit.id for unit in units]
    if len(ids) != len(set(ids)):
        raise ValueError('人设单元 ID 重复')
    if not any(unit.type == 'baseline' for unit in units):
        raise ValueError('单元化人设至少需要一个 baseline 单元')
    for unit in units:
        if unit.supersedes and unit.supersedes not in ids:
            raise ValueError('人设单元替代目标不存在: ' + unit.supersedes)
        if unit.supersedes == unit.id:
            raise ValueError('人设单元不能替代自身: ' + unit.id)
        target = next((item for item in units if item.id == unit.supersedes), None)
        if target is not None and target.type == 'baseline':
            raise ValueError('baseline 单元不可被替代: ' + unit.supersedes)
    # Reject supersede cycles: a cycle would make every participant disappear.
    graph = {unit.id: unit.supersedes for unit in units if unit.supersedes}
    for start in graph:
        seen, current = set(), start
        while current in graph:
            if current in seen:
                raise ValueError('人设单元替代关系存在循环')
            seen.add(current)
            current = graph[current]
    return tuple(units)


def render_units(units, scene='', audience='model', now=None, budget=None):
    """Deterministically select and render units for one scene.

    First decide which units are effective (status/scope/known_by/time), then
    let only effective units supersede older ones, then order and cut whole
    units by budget. baseline/boundary units are never dropped by budget, but a
    persona with no effective baseline is rejected instead of silently rendering
    an empty character.
    """
    if now is None:
        now = time.time()
    effective, filtered = set(), []
    for unit in units:
        if unit.status != 'active':
            filtered.append((unit.id, 'status.' + unit.status))
        elif unit.scope not in ('global', 'default') and unit.scope != 'scene:' + scene:
            filtered.append((unit.id, 'scope'))
        elif audience not in unit.known_by:
            filtered.append((unit.id, 'known_by'))
        elif unit.valid_from and now < unit.valid_from:
            filtered.append((unit.id, 'not_yet_valid'))
        elif unit.valid_to and now > unit.valid_to:
            filtered.append((unit.id, 'expired'))
        else:
            effective.add(unit.id)
    # Only units that are themselves effective may replace others. Replacement is
    # transitive along the supersede chain (A replaces B replaces C => A hides both),
    # and units with cycles are rejected by normalize_units.
    target_of = {unit.id: unit.supersedes for unit in units if unit.supersedes}
    superseded = set()
    for unit in units:
        if unit.id not in effective:
            continue
        seen, current = set(), target_of.get(unit.id)
        while current and current not in seen:
            seen.add(current)
            superseded.add(current)
            current = target_of.get(current)
    if superseded:
        filtered = [(unit_id, 'superseded' if unit_id in superseded else reason)
                    for unit_id, reason in filtered]
    selected = []
    for unit in units:
        if unit.id not in effective:
            continue
        if unit.id in superseded:
            filtered.append((unit.id, 'superseded'))
            continue
        selected.append(unit)
    selected.sort(key=lambda unit: (UNIT_TYPE_ORDER[unit.type], -unit.priority, unit.id))
    # Persona units are the locked character definition: never drop a unit because
    # of the unit budget. The caller reports total chars against the cap instead.
    kept = selected
    truncated = ()
    if not any(unit.type == 'baseline' for unit in kept):
        raise ValueError('人设缺少可渲染的 baseline 单元（检查 scope/状态/时效/替代关系）')
    text = '\n\n'.join('[' + unit.type + ']\n' + unit.text for unit in kept)
    render_hash = digest([[(unit.id, unit.version, unit.text) for unit in kept], text])
    return text, tuple(unit.id for unit in kept), tuple(filtered), truncated, render_hash


def unit_file(mode):
    return 'persona_compact.json' if mode == 'compact' else 'persona_units.json'


class PersonaRegistry:
    def __init__(self, root):
        self.root = Path(root)
        # Channel adapters (e.g. napcatqq) register a resolver instead of
        # monkey-patching select(); it is evaluated at turn start, so a change is
        # visible from the next turn and the current turn keeps its frozen persona.
        self.channel_resolvers = {}
        self.reload()

    def set_channel_resolver(self, channel, resolver=None):
        if not isinstance(channel, str) or not channel:
            raise ValueError('通道名称无效')
        if resolver is None:
            self.channel_resolvers.pop(channel, None)
        elif callable(resolver):
            self.channel_resolvers[channel] = resolver
        else:
            raise ValueError('通道人设解析器无效')

    def reload(self):
        personas, aliases, folders, metas = {}, {}, {}, {}
        for path in sorted(self.root.glob('*/persona.yaml')):
            meta = yaml.safe_load(path.read_text('utf-8'))
            if (not isinstance(meta, dict) or not isinstance(meta.get('id'), str) or not meta['id']
                    or not isinstance(meta.get('name'), str) or not meta['name'] or meta.get('version') is None):
                raise ValueError('人设元数据格式无效')
            folder = path.parent

            def read(name):
                target = (folder / name).resolve()
                if not target.is_relative_to(folder.resolve()):
                    raise ValueError('人设路径越界')
                # read_bytes preserves CRLF and trailing whitespace exactly.
                return target.read_bytes().decode('utf-8')

            raw_aliases = meta.get('aliases') or []
            if not isinstance(raw_aliases, list) or any(not isinstance(item, str) for item in raw_aliases):
                raise ValueError('人设别名格式无效')
            mode = meta.get('persona_mode', 'legacy')
            if mode not in ('legacy', 'unitized', 'compact', 'lora'):
                raise ValueError('人设模式无效')
            lora_persona = meta.get('lora_persona', '')
            if not isinstance(lora_persona, str) or chr(0) in lora_persona or len(lora_persona) > 500:
                raise ValueError('LoRA 人设文本无效（最多 500 字）')
            files = sorted(folder.glob('A_*.md'))
            units = ()
            if mode == 'lora':
                text = lora_persona
            elif mode == 'legacy':
                if not files:
                    raise ValueError('人设缺少 A_*.md')
                text = ''.join(read(p.name) for p in files) + read('soul.md')
                # Units may be drafted while the persona is still legacy. They are
                # stored and shown in the editor but never rendered until the mode
                # is explicitly switched to unitized.
                if (folder / 'persona_units.json').exists():
                    try:
                        units = normalize_units(json.loads(read('persona_units.json')))
                    except (ValueError, TypeError):
                        units = ()
            else:
                unit_path = folder / unit_file(mode)
                if not unit_path.exists():
                    raise ValueError('单元化人设缺少 persona_units.json')
                try:
                    raw_units = json.loads(read(unit_path.name))
                except ValueError:
                    raise ValueError('人设单元 JSON 无法解析') from None
                units = normalize_units(raw_units)
                text, _, _, _, _ = render_units(units, scene='', audience='model',
                                                now=time.time(), budget=None)
            raw_trigger = meta.get('trigger_names')
            if raw_trigger is None:
                raw_trigger = [meta['name'], *raw_aliases]
            if not isinstance(raw_trigger, list) or any(not isinstance(item, str) for item in raw_trigger):
                raise ValueError('人设触发名字格式无效')
            trigger = tuple(dict.fromkeys(item.strip() for item in raw_trigger if item.strip()))
            if not trigger:
                trigger = tuple(dict.fromkeys([meta['name'], *raw_aliases]))
            persona = PersonaText(meta['id'], meta['name'], str(meta['version']), text,
                                  tuple(raw_aliases), trigger, mode, units)
            if persona.id in personas:
                raise ValueError('人设 id 冲突')
            personas[persona.id] = persona
            folders[persona.id] = folder
            metas[persona.id] = meta
            for alias in {folder.name, meta['id'], meta['name'], *raw_aliases}:
                if alias in aliases and aliases[alias] != persona.id:
                    raise ValueError('人设别名冲突')
                aliases[alias] = persona.id
        self.personas, self.aliases = personas, aliases
        self.folders, self.metas = folders, metas

    def resolve(self, alias):
        if alias not in self.aliases:
            raise ValueError('未知人设')
        return self.personas[self.aliases[alias]]

    def unit_budget(self, pid, default=None):
        """Per-persona unit budget override, else the configured default."""
        return self.metas.get(pid, {}).get('unit_budget', default)

    def legacy_tokens(self,pid):
        folder = self.folders.get(pid)
        if not folder:
            return 0
        return estimate(''.join(p.read_text('utf8') for p in [*sorted(folder.glob('A_*.md')),folder/'soul.md'] if p.exists()))

    def legacy_chars(self, pid):
        """Length of the legacy A_*.md + soul.md content, even in unitized mode."""
        folder = self.folders.get(pid)
        if folder is None:
            return 0
        total = 0
        for path in [*sorted(folder.glob('A_*.md')), folder / 'soul.md']:
            if path.exists():
                total += len(path.read_bytes().decode('utf-8'))
        return total

    def select(self, store, conv, person, default):
        resolver = self.channel_resolvers.get(conv.channel_id)
        if resolver is not None:
            try:
                alias = resolver(default)
            except Exception:
                alias = None
            if alias:
                return self.resolve(alias)
        alias = store.binding('conversation', conv.key)
        if not alias and conv.conversation_type == 'private':
            alias = store.binding('person', person.person_id)
        alias = alias or store.binding('tenant', conv.tenant_id) or default
        return self.resolve(alias)

    def render(self, persona, scene='', audience='model', now=None, budget=None, query='', read_mode='all', match_threshold=.15, algorithm='bigram', embedding=None, scope='', previous='', retrieval=None, resident_tokens=256):
        """Render one persona snapshot. Legacy personas ignore scene/time."""
        if read_mode not in ('all', 'on_demand'):
            raise ValueError('人设读取方式必须为 all 或 on_demand')
        if persona.persona_mode == 'lora':
            text = self.metas[persona.id].get('lora_persona', '')
            return PersonaRender(persona.id, persona.name, persona.version, 'lora', text,
                                 scene=scene, render_hash=digest(['lora', persona.id, persona.version, text]))
        if persona.persona_mode == 'legacy':
            return PersonaRender(persona.id, persona.name, persona.version, 'legacy', persona.text,
                                 scene=scene,
                                 render_hash=digest(['legacy', persona.id, persona.version, persona.text]))
        from core.services.retrieval import score
        units = persona.units
        initial_filtered = ()
        unselected = []
        clipped = []
        compact = persona.persona_mode == 'compact'
        if compact or read_mode == 'on_demand':
            _, ids, initial_filtered, _, _ = render_units(units, scene, audience, now, budget)
            eligible = [u for u in units if u.id in ids]
            selected, optional, defaults = [], [], []
            for u in eligible:
                mode = u.loading if compact else 'default'
                if u.type == 'baseline' or mode in ('always', 'condition'):
                    selected.append(u)
                elif mode == 'match' or (u.type not in ALWAYS_READ_TYPES and not (compact and u.type == 'state')):
                    optional.append(u)
                elif compact and u.type in ('trait', 'speech', 'value'):
                    defaults.append(u)
                else:
                    selected.append(u)

            def unit_cost(unit):
                return estimate(f'[{unit.type}]\n{unit.text}\n\n')

            # Keep explicit pins and hard boundaries intact. Overflow can still match.
            free = max(0, min(resident_tokens, budget or resident_tokens) - sum(map(unit_cost, selected)))
            for u in sorted(defaults, key=lambda item: (-item.priority, item.id)):
                cost = unit_cost(u)
                if cost <= free:
                    selected.append(u)
                    free -= cost
                else:
                    optional.append(u)
            scores = score(query, {u.id:u.label+' '+u.text for u in optional}, algorithm, embedding, scope, previous, retrieval)
            remaining = (budget or 1000000) - sum(map(unit_cost, selected))
            match_count = 0
            for u in sorted(optional, key=lambda u:(-scores.get(u.id,0),-u.priority,u.id)):
                cost = unit_cost(u)
                if scores.get(u.id,0) < match_threshold:
                    unselected.append(u.id)
                elif (compact and cost > remaining) or match_count >= (retrieval or {}).get('max_matches', 4):
                    clipped.append(u.id)
                else:
                    selected.append(u)
                    match_count += 1
                    remaining -= cost
            units = tuple(selected)
        text, unit_ids, filtered, truncated, render_hash = render_units(
            units, scene=scene, audience=audience, now=now, budget=budget)
        return PersonaRender(persona.id, persona.name, persona.version, persona.persona_mode, text,
                             unit_ids=unit_ids, filtered=tuple(initial_filtered) + tuple(filtered) + tuple((uid, 'match.below_threshold') for uid in unselected), truncated=tuple(clipped)+tuple(truncated),
                             scene=scene, render_hash=render_hash)

    def listing(self):
        return [{'id': p.id, 'name': p.name, 'version': p.version,
                 'aliases': list(p.aliases), 'trigger_names': list(p.trigger_names),
                 'persona_mode': p.persona_mode, **self.length_info(p)}
                for p in self.personas.values()]

    @staticmethod
    def length_info(persona):
        return {'persona_chars': len(persona.text),
                'unit_count': len(persona.units),
                'recommended_persona_chars': RECOMMENDED_PERSONA_CHARS,
                'over_recommended': len(persona.text) > RECOMMENDED_PERSONA_CHARS}

    def create(self, name, files, trigger_names=None, pid=None, *, units=None, mode='unitized'):
        if not isinstance(name,str) or not name.strip() or len(name)>64 or any(ord(c)<32 for c in name):
            raise ValueError('人设名称应为 1–64 个字符')
        name=name.strip()
        pid=pid or 'persona_'+uuid.uuid4().hex[:12]
        if not isinstance(pid,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',pid):raise ValueError('人设 ID 格式无效')
        self.reload()
        if pid in self.aliases or name in self.aliases or (self.root/pid).exists():raise ValueError('人设名称或 ID 已存在')
        if units is not None:
            if mode not in ('unitized','compact'):
                raise ValueError('无效的单元模式')
            normalize_units(units)
            imported = {}
        else:
            if mode not in ('legacy', 'lora'):
                raise ValueError('无效的人设模式')
            if not isinstance(files,dict) or not files:raise ValueError('请导入 .md 或填写人设内容')
            imported={}
            for filename,text in files.items():
                if not isinstance(filename,str) or not filename.lower().endswith('.md') or any(c in filename for c in '/\\:<>"|?*') or any(ord(c)<32 for c in filename) or filename in ('.','..'):
                    raise ValueError('只允许导入当前目录的 .md 文件')
                if not isinstance(text,str) or '\x00' in text:raise ValueError('人设文件内容无效')
                filename=filename[:-3]+'.md'
                if filename == 'user.md':
                    raise ValueError('user.md 属于聊天对象，请在聊天对象档案中编辑')
                target=filename if filename == 'soul.md' or filename.startswith('A_') else 'A_'+filename
                if target.casefold() in {f.casefold() for f in imported}:raise ValueError('导入文件名称冲突')
                imported[target]=text
            if not any(v.strip() for v in imported.values()):raise ValueError('人设内容不能为空')
            if not any(f.startswith('A_') for f in imported):imported['A_persona.md']=''
            imported.setdefault('soul.md','')
        triggers=trigger_names if trigger_names is not None else [name]
        if not isinstance(triggers,list) or len(triggers)>MAX_TRIGGER_NAMES or any(not isinstance(t,str) or not t.strip() or len(t.strip())>MAX_TRIGGER_NAME_CHARS or any(ord(c)<32 for c in t) for t in triggers):
            raise ValueError('触发名字格式无效')
        triggers=list(dict.fromkeys(t.strip() for t in triggers)) or [name]
        self.root.mkdir(parents=True,exist_ok=True)
        staging=Path(tempfile.mkdtemp(prefix='.persona-',dir=self.root))
        try:
            for filename,text in imported.items():(staging/filename).write_bytes(text.encode('utf-8'))
            meta={'id':pid,'name':name,'version':'1.0.0','aliases':[],'trigger_names':triggers,'files':sorted(imported)}
            if mode == 'lora':
                lora_text = ''.join(imported.get(filename, '') for filename in sorted(imported))
                if len(lora_text) > 500:
                    raise ValueError('LoRA 人设文本最多 500 字')
                meta.update(persona_mode='lora', lora_persona=lora_text)
            if units is not None:
                meta['persona_mode'] = mode
                (staging/unit_file(mode)).write_text(json.dumps(units, ensure_ascii=False), 'utf-8')
            (staging/'persona.yaml').write_text(yaml.safe_dump(meta,allow_unicode=True,sort_keys=False),'utf-8')
            staging.rename(self.root/pid)
        finally:
            # Only the exact staging directory created above can be removed here.
            if staging.exists() and staging.resolve().is_relative_to(self.root.resolve()) and staging.name.startswith('.persona-'):
                shutil.rmtree(staging)
        self.reload()
        return self.details(pid)

    def details(self, pid, unit_budget=None, persona_cap=None, read_mode='all', match_threshold=.15, compact_config=None):
        if pid not in self.personas:
            raise ValueError('未知人设')
        folder = self.folders[pid]
        names = ([p.name for p in sorted(folder.glob('A_*.md'))] or ['A_persona.md']) + ['soul.md']
        files = []
        for name in names:
            path = folder / name
            files.append({'name': name,
                          'text': path.read_bytes().decode('utf-8') if path.exists() else '',
                          'max_chars': None})
        persona = self.personas[pid]
        now = time.time()
        override = self.metas[pid].get('unit_budget')
        effective = None
        if persona.persona_mode != 'legacy':
            effective = override if override is not None else unit_budget
        profile = compact_config if compact_config and persona.persona_mode == 'compact' else {}
        match_threshold = profile.get('match_threshold', match_threshold)
        preview = self.render(persona, resident_tokens=profile.get('resident_tokens', 256),
                              retrieval=profile.get('retrieval'), scene='', audience='model', now=now, budget=effective,
                              read_mode=read_mode, match_threshold=match_threshold)
        legacy_chars = self.legacy_chars(pid)
        unit_chars = sum(len(unit.text) for unit in persona.units) if persona.units else 0
        legacy_tokens = self.legacy_tokens(pid)
        unit_tokens = estimate(preview.text) if persona.persona_mode!='legacy' else 0
        over_legacy = bool(persona_cap and legacy_tokens > persona_cap)
        over_unit = bool(effective and unit_tokens > effective)
        known = {path.name for path in folder.glob('A_*.md')} | {'soul.md', 'persona.yaml',
                                                                 'persona_units.json','persona_compact.json'}
        ignored = sorted(path.name for path in folder.iterdir() if path.is_file() and path.name not in known)
        drafts = {}
        for mode in ('compact', 'unitized'):
            path = folder / unit_file(mode)
            try:
                drafts[mode] = plain(normalize_units(json.loads(path.read_text('utf8')))) if path.exists() else []
            except ValueError:
                drafts[mode] = []
        return {'unit_sets': drafts, 'source_version': digest([drafts, self.metas[pid].get('lora_persona', ''), sorted((p.name,p.read_text('utf8')) for p in folder.glob('*.md') if p.name.startswith('A_') or p.name=='soul.md')]), 'id': persona.id, 'name': persona.name, 'version': persona.version,
                'persona_mode': persona.persona_mode, 'lora_persona': self.metas[pid].get('lora_persona', ''),
                'read_mode': read_mode, 'match_threshold': match_threshold,
                'units': [plain(unit) for unit in persona.units],
                'aliases': list(persona.aliases), 'trigger_names': list(persona.trigger_names),
                'files': files, 'max_persona_chars': MAX_PERSONA_CHARS,
                'unit_budget': effective, 'unit_budget_override': override,
                'persona_cap': persona_cap,
                'legacy_chars': legacy_chars, 'unit_chars': unit_chars, 'unit_tokens':unit_tokens, 'legacy_tokens':legacy_tokens,
                'over_legacy_cap': over_legacy, 'over_unit_cap': over_unit,
                'over_all_caps': over_legacy and over_unit,
                'ignored_files': ignored,
                'preview': plain(preview),
                'preview_at': now,
                **self.length_info(persona)}

    def save(self, pid, files=None, trigger_names=None, persona_mode=None, units=None,
             unit_budget=None, unit_sets=None, lora_persona=None):
        if pid not in self.personas:
            raise ValueError('未知人设')
        files = {} if files is None else files
        if not isinstance(files, dict):
            raise ValueError('人设文件格式无效')
        folder = self.folders[pid]
        allowed = ({p.name for p in folder.glob('A_*.md')} or {'A_persona.md'}) | {'soul.md'}
        if any(name not in allowed for name in files):
            raise ValueError('不支持的人设文件')
        if persona_mode is not None and persona_mode not in ('legacy', 'unitized', 'compact', 'lora'):
            raise ValueError('人设模式无效')
        if lora_persona is not None and (not isinstance(lora_persona, str) or '\0' in lora_persona or len(lora_persona) > 500):
            raise ValueError('LoRA 人设文本最多 500 字')
        if unit_sets is None:
            unit_sets = {}
        if not isinstance(unit_sets, dict) or set(unit_sets) - {'unitized', 'compact'}:
            raise ValueError('无效的单元集')
        if units is not None:
            if unit_sets:
                raise ValueError('请勿同时提交 units 和 unit_sets')
            mode = persona_mode or self.metas[pid].get('persona_mode')
            unit_sets = {'compact' if mode == 'compact' else 'unitized': units}
        normalized_sets = {mode: normalize_units(rows) for mode, rows in unit_sets.items()}
        clear_budget = unit_budget == ''
        if unit_budget is not None and not clear_budget and (
                isinstance(unit_budget, bool) or not isinstance(unit_budget, int)
                or not 1 <= unit_budget <= 1000000):
            raise ValueError('单元预算无效')
        if not files and trigger_names is None and persona_mode is None and not normalized_sets and unit_budget is None and lora_persona is None:
            raise ValueError('没有可保存的修改')
        for name, text in files.items():
            if not isinstance(text, str) or '\x00' in text:
                raise ValueError('人设文件内容无效')
        # Validate every input before touching disk so a rejected save never leaves
        # a half-written persona that the next turn would use.
        clean_trigger = None
        if trigger_names is not None:
            if not isinstance(trigger_names, list):
                raise ValueError('触发名字格式无效')
            clean_trigger = []
            for item in trigger_names:
                if not isinstance(item, str):
                    raise ValueError('触发名字格式无效')
                value = item.strip()
                if not value or len(value) > MAX_TRIGGER_NAME_CHARS or any(ord(ch) < 32 for ch in value):
                    raise ValueError('触发名字格式无效')
                if value not in clean_trigger:
                    clean_trigger.append(value)
            if len(clean_trigger) > MAX_TRIGGER_NAMES:
                raise ValueError('触发名字过多')
        meta = dict(self.metas[pid])
        if persona_mode in ('compact','unitized') and persona_mode not in normalized_sets and not (folder / unit_file(persona_mode)).exists():
            raise ValueError('切换到单元化模式前需提供人设单元')
        if persona_mode is not None:
            # Saving units never changes the mode implicitly; only an explicit mode
            # choice switches legacy/unitized.
            meta['persona_mode'] = persona_mode
        if lora_persona is not None:
            meta['lora_persona'] = lora_persona
        if clear_budget:
            meta.pop('unit_budget', None)
        elif unit_budget is not None:
            meta['unit_budget'] = unit_budget
        if clean_trigger is not None:
            meta['trigger_names'] = clean_trigger

        def read(name):
            path = folder / name
            return path.read_bytes().decode('utf-8') if path.exists() else ''

        plan = {}
        for name, text in files.items():
            old = read(name)
            # Textareas normalize CRLF to LF; do not rewrite a file the user did not edit.
            if text == old or text.replace('\r\n', '\n') == old.replace('\r\n', '\n'):
                continue
            plan[folder / name] = text.encode('utf-8')
        if persona_mode == 'legacy' and not any(folder.glob('A_*.md')):
            if not any(text.strip() for text in files.values()):
                raise ValueError('请填写 A/soul 人设内容')
            plan.setdefault(folder / 'A_persona.md', b'')
        for mode, normalized in normalized_sets.items():
            plan[folder / unit_file(mode)] = json.dumps(
                [{k: v for k, v in plain(unit).items() if k != 'schema_version'} for unit in normalized],
                ensure_ascii=False, indent=2).encode('utf-8')
        if meta != self.metas[pid]:
            meta['persona_mode'] = meta.get('persona_mode', 'legacy')
            plan[folder / 'persona.yaml'] = yaml.safe_dump(
                meta, allow_unicode=True, sort_keys=False).encode('utf-8')
        previous = {path: (path.read_bytes() if path.exists() else None) for path in plan}
        try:
            for path, data in plan.items():
                _atomic_write(path, data)
            self.reload()
        except BaseException:
            # Restore the on-disk state so a failed write/reload cannot leak a partial save.
            for path, old in previous.items():
                try:
                    if old is None:
                        path.unlink(missing_ok=True)
                    else:
                        _atomic_write(path, old)
                except OSError:
                    pass
            self.reload()
            raise
        return self.details(pid)
