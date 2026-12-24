from __future__ import annotations
import copy
import json
import os
from pathlib import Path
import yaml
import math
from jsonschema import Draft202012Validator
from core.contracts import ConfigSnapshot, digest
from core.observability import register_secrets

DEFAULTS = {
    'identity': {'link_mode': 'separate'},
    'persona': {'default': 'hoka', 'unit_budget': 12000},
    'subjects': {'group_isolation': False, 'profile_max_chars': 2000, 'profile_budget': 2000},
    'memory': {'backend': 'builtin'},
    'trigger': {'judge': {'mode': 'off'}, 'prefixes': ['!'],
                'reply_delay_s': 0.0, 'random_probability': 0.0, 'whitelist': [], 'silent': False},
    'proactive': {'enabled': False, 'mode': 'rules'},
    'budget': {'total': 32000, 'persona': 12000, 'history': 3000, 'dynamic': 3000,
               'tools': 1000, 'reserved_output': 1000, 'history_rounds': 60, 'minimum_rounds': 6},
    'llm': {'providers': [], 'primary': '', 'timeout': 120, 'attempts': 3, 'fake_delay': 0.0},
    'delivery': {'mode': 'split', 'pattern': '\\n\\n+', 'delay_ms': 0, 'quote': False},
    'validation': {'blocked_terms': [], 'length_warning': 4000},
    'concurrency': {'private': 'interrupt', 'group': 'queue'},
    'bot_user_id': 'bandoribot', 'plugins': {},
    'compat': {'plugin_api_version': 1},
}


def obj(properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}


def enum(*values):
    return {'enum': list(values)}


def number(low, high, integer=True):
    return {'type': 'integer' if integer else 'number', 'minimum': low, 'maximum': high}


STR = {'type': 'string'}
STRINGS = {'type': 'array', 'items': STR}
SCHEMA = obj({
    'identity': obj({'link_mode': enum('separate')}),
    'persona': obj({'default': {'type': 'string', 'minLength': 1},
                    'unit_budget': number(1, 1000000)}),
    'subjects': obj({'group_isolation': {'type': 'boolean'},
                     'profile_max_chars': number(1, 50000),
                     'profile_budget': number(1, 50000)}),
    'memory': obj({'backend': enum('builtin')}),
    'trigger': obj({'judge': obj({'mode': enum('off')}), 'prefixes': STRINGS,
                    'reply_delay_s': {'type': 'number', 'minimum': 0},
                    'random_probability': number(0, 1, False), 'whitelist': STRINGS, 'silent': {'type': 'boolean'}}),
    'proactive': obj({'enabled': enum(False), 'mode': enum('rules')}),
    'budget': obj({key: number(1, 1000000) for key in DEFAULTS['budget']}),
    'llm': obj({'providers': {'type': 'array', 'items': obj({
        'id': {'type': 'string', 'minLength': 1},
        'base_url': {'type': 'string', 'pattern': '^https?://[^/\\s]+'},
        'model': {'type': 'string', 'minLength': 1},
        'key_env': {'type': 'string', 'pattern': '^(?:[A-Za-z_][A-Za-z0-9_]*)?$'},
        'api_key': {'type': 'string', 'maxLength': 4096, 'not': {'pattern': '[\\r\\n]'}},
    })}, 'primary': {'type': 'string'}, 'timeout': number(1, 120, False), 'attempts': number(1, 3), 'fake_delay': number(0, 30, False)}),
    'delivery': obj({'mode': enum('single', 'split', 'regex'), 'pattern': STR,
                     'delay_ms': number(0, 10000), 'quote': {'type': 'boolean'}}),
    'validation': obj({'blocked_terms': STRINGS, 'length_warning': number(1, 1000000)}),
    'concurrency': obj({'private': enum('interrupt', 'queue'), 'group': enum('queue')}),
    'bot_user_id': STR,
    'plugins': {'type': 'object', 'additionalProperties': obj({
        'enabled': {'type': 'boolean'}, 'config': {'type': 'object'}})},
    'compat': obj({'plugin_api_version': {'const': 1}}),
})
SCHEMA['properties']['llm']['properties']['providers']['items']['required'] = ['id', 'base_url', 'model']
from .m2 import extend
extend(DEFAULTS, SCHEMA)

from .proactive import SCHEMA as PROACTIVE_SCHEMA, defaults as proactive_defaults, validate as validate_proactive, unify as unify_proactive
DEFAULTS['proactive'] = proactive_defaults()
SCHEMA['properties']['proactive'] = PROACTIVE_SCHEMA

# V2 public configuration extensions.
DEFAULTS['identity']['link_mode'] = 'same'
SCHEMA['properties']['identity']['properties']['link_mode'] = {'const': 'same'}
DEFAULTS['aux'] = {key: 'auxiliary' for key in DEFAULTS['aux']}
DEFAULTS['llm']['blacklist_seconds'] = 300
SCHEMA['properties']['llm']['properties']['blacklist_seconds'] = number(0, 86400)
SCHEMA['properties']['llm']['required'].append('blacklist_seconds')
provider_schema = SCHEMA['properties']['llm']['properties']['providers']['items']
provider_schema['properties'].update({
    'native_search': {'type': 'boolean'},
    'search_protocol': enum('auto', 'deepseek', 'openai', 'gemini', 'claude', 'qwen', 'compatible'),
    'thinking_enabled': {'type': 'boolean'},
    'thinking_parameter': enum('auto', 'enable_thinking', 'thinking', 'reasoning_effort'),
    'roles': {'type': 'array', 'items': enum('main', 'auxiliary', 'search'), 'minItems': 1, 'uniqueItems': True},
    'multimodal': {'type': 'boolean'},
    'timeout': number(0.01, 600, False),
})
DEFAULTS['persona'].update(read_mode='all', match_threshold=0.15)
SCHEMA['properties']['persona']['properties'].update({
    'read_mode': enum('all', 'on_demand'), 'match_threshold': number(0, 1, False)})
DEFAULTS['media'] = {'image_count': 1, 'skip_self_images': False}
SCHEMA['properties']['media'] = obj({'image_count': number(1, 100), 'skip_self_images': {'type': 'boolean'}})
SCHEMA['required'].append('media')
DEFAULTS['memory']['importance_strength'] = 4.0
SCHEMA['properties']['memory']['properties']['importance_strength'] = number(0.01, 100, False)

for _group in ('persona', 'memory'):
    DEFAULTS[_group]['retrieval'] = dict(algorithm='bm25', k1=1.2, b=.75, vector_limit=8, vector_weight=.5)
    fields = dict(algorithm=enum('bigram','bm25','embedding','hybrid'),
                  k1=number(.01,10,False), b=number(0,1,False),
                  vector_limit=number(1,200), vector_weight=number(0,1,False))
    if _group == 'persona':
        fields['max_matches'] = number(1,200)
        DEFAULTS[_group]['retrieval']['max_matches'] = 4
    SCHEMA['properties'][_group]['properties']['retrieval'] = obj(fields)
DEFAULTS['persona']['compact'] = dict(
    retrieval=copy.deepcopy(DEFAULTS['persona']['retrieval']), match_threshold=.15,
    resident_tokens=256, unit_tokens=96, total_tokens=1200, compression_percent=60)
SCHEMA['properties']['persona']['properties']['compact'] = obj(dict(
    retrieval=copy.deepcopy(SCHEMA['properties']['persona']['properties']['retrieval']),
    match_threshold=number(0,1,False), resident_tokens=number(0,100000),
    unit_tokens=number(1,30000), total_tokens=number(1,100000), compression_percent=number(1,100)))
DEFAULTS['memory'].update(embedding=None, match_threshold=0.)
SCHEMA['properties']['memory']['properties']['match_threshold'] = number(0,1,False)
DEFAULTS['persona']['embedding'] = dict(provider='local', model='multilingual-e5-small',
    endpoint='', key_env='EMBEDDING_API_KEY', threads=2, directory='', pooling='mean',
    query_prefix='', document_prefix='', max_length=512, normalize=True)
SCHEMA['properties']['persona']['properties']['embedding'] = obj({
    **{k:{'type':'string'} for k in DEFAULTS['persona']['embedding']},
    'provider':enum('local','remote'), 'threads':number(1,32), 'max_length':number(1,8192),
    'normalize':{'type':'boolean'}, 'pooling':enum('mean','cls')})

SCHEMA['properties']['memory']['properties']['embedding'] = {
    'anyOf': [{'type':'null'}, SCHEMA['properties']['persona']['properties']['embedding']]}

DEFAULTS['timezone'] = 'Asia/Shanghai'
SCHEMA['properties']['timezone'] = {'type':'string','minLength':1,'maxLength':100}
SCHEMA['required'].append('timezone')

DEFAULTS.update(admins=[], admin_commands=[])
SCHEMA['properties'].update(admins=STRINGS, admin_commands={'type': 'array', 'items': {'type': 'string', 'pattern': '^/?[A-Za-z0-9_:-]{1,100}$'}})
SCHEMA['required'].extend(['admins', 'admin_commands'])
DEFAULTS['tasks'] = {'timezone': 'Asia/Shanghai', 'poll_s': 0.5,
                     'random_min_s': 1, 'random_max_s': 86400, 'max_active': 32}
SCHEMA['properties']['tasks'] = obj({'timezone': STR,
    'poll_s': number(0.05, 60, False), 'random_min_s': number(0.1, 86400, False),
    'random_max_s': number(0.1, 31536000, False), 'max_active': number(1, 256)})
SCHEMA['required'].append('tasks')


def merge(base, override):
    result = copy.deepcopy(base)
    for k, v in override.items():
        result[k] = merge(result[k], v) if isinstance(v, dict) and isinstance(result.get(k), dict) else v
    return result


def normalize_legacy(values):
    values = copy.deepcopy(values)
    llm = values.get('llm')
    if isinstance(llm, dict) and isinstance(llm.get('providers'), list):
        for provider in llm['providers']:
            roles = provider.get('roles') if isinstance(provider, dict) else None
            if isinstance(roles, list) and 'search' in roles and ('main' in roles or 'auxiliary' in roles):
                provider['roles'] = [r for r in roles if r != 'search']
                provider.setdefault('native_search', True)
    persona = values.get('persona')
    if isinstance(persona, dict) and 'compact' not in persona:
        # Preserve existing choices on upgrade, then allow independent editing.
        persona['compact'] = copy.deepcopy(DEFAULTS['persona']['compact'])
        if isinstance(persona.get('retrieval'), dict):
            persona['compact']['retrieval'].update(persona['retrieval'])
        if 'match_threshold' in persona:
            persona['compact']['match_threshold'] = persona['match_threshold']
    tasks = values.get('tasks')
    if isinstance(tasks, dict) and 'admins' in tasks:
        values.setdefault('admins', tasks.pop('admins'))
    proactive = values.get('proactive')
    if isinstance(proactive, dict) and ('mode' in proactive or 'quiet_hours' in proactive):
        enabled = proactive.get('enabled', False)
        values['proactive'] = proactive_defaults()
        values['proactive']['enabled'] = enabled
    if isinstance(values.get('proactive'), dict):
        values['proactive'] = unify_proactive(values['proactive'])
    trigger = values.get('trigger')
    if isinstance(trigger, dict):
        trigger.pop('names', None)
    memory = values.get('memory')
    if isinstance(memory, dict):
        if 'top_k' in memory and 'total_top_k' not in memory:
            memory['total_top_k'] = memory['top_k']
        memory.pop('top_k', None)
        memory.pop('auto_user', None)
    return values


class ConfigManager:
    def __init__(self, path):
        self.path = Path(path)
        self.generation = 1
        loaded=yaml.safe_load(self.path.read_text('utf-8')) or {} if self.path.exists() else {}
        if not isinstance(loaded,dict):raise ValueError('Configuration must be an object')
        if loaded.get('config_version',1) not in (1,2):raise ValueError('Unsupported configuration version')
        if self.path.exists() and loaded.get('config_version',1)==1:
            import shutil
            backup=Path(str(self.path)+'.pre-m2.bak')
            if not backup.exists():shutil.copy2(self.path,backup)
        loaded['config_version']=2
        self.values = self.validate(merge(DEFAULTS, normalize_legacy(loaded)))
        self._register_keys()

    def _register_keys(self):
        register_secrets(p.get('api_key', '') for p in self.values['llm']['providers'])

    def public_values(self):
        values = copy.deepcopy(self.values)
        for provider in values['llm']['providers']:
            provider['api_key_configured'] = bool(provider.pop('api_key', ''))
        return values

    def prepare_update(self, values):
        """Write-only key: omitted/empty preserves it; explicit clear removes it."""
        values = copy.deepcopy(values)
        old = {p['id']: p.get('api_key', '') for p in self.values['llm']['providers']}
        for provider in values.get('llm', {}).get('providers', []):
            provider.pop('api_key_configured', None)
            clear = provider.pop('clear_api_key', False)
            if not isinstance(clear, bool):
                raise ValueError('clear_api_key must be boolean')
            if clear:
                provider.pop('api_key', None)
            elif provider.get('api_key') == '' or 'api_key' not in provider:
                if old.get(provider.get('id')):
                    provider['api_key'] = old[provider['id']]
        return values

    def validate(self, values):
        import re
        values = normalize_legacy(values)
        Draft202012Validator(SCHEMA).validate(values)
        if not math.isfinite(values['trigger']['reply_delay_s']):
            raise ValueError('模拟回复延迟必须是有限的非负数')
        for emb in (values['persona']['embedding'], values['memory'].get('embedding')):
            if emb is None:
                continue
            if not emb['model'].strip():
                raise ValueError('向量模型名称不能为空')
            if emb['provider']=='remote':
                from urllib.parse import urlsplit
                endpoint = urlsplit(emb['endpoint'])
                if endpoint.scheme not in ('http','https') or not endpoint.hostname or endpoint.username or endpoint.password:
                    raise ValueError('远程向量接口需要有效的 HTTP(S) 基址')
            elif emb['model'] not in ('multilingual-e5-small','bge-small-zh-v1.5'):
                if not emb['directory'] or not all((Path(emb['directory'])/n).is_file() for n in ('tokenizer.json','model.onnx')):
                    raise ValueError('自定义模型目录需要 tokenizer.json 和 model.onnx')
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(values['timezone'])
        except (ZoneInfoNotFoundError, ValueError):
            from core.contracts import PublicError
            raise PublicError('对话时区无效，请填写 Asia/Shanghai、Asia/Tokyo 或 UTC 等 IANA 时区名称') from None
        ZoneInfo(values['tasks']['timezone'])
        if values['tasks']['random_min_s'] > values['tasks']['random_max_s']:
            raise ValueError('最小任务间隔不能大于最大任务间隔')
        if values['budget']['reserved_output'] >= values['budget']['total']:
            raise ValueError('输出预留必须小于总预算')
        if values['budget']['minimum_rounds'] > values['budget']['history_rounds']:
            raise ValueError('保底轮数不能超过历史轮数')
        re.compile(values['delivery']['pattern'])
        ids = [p['id'] for p in values['llm']['providers']]
        from urllib.parse import urlsplit
        for provider in values['llm']['providers']:
            parsed = urlsplit(provider['base_url'])
            if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError('Base URL 不能包含凭据、查询参数或片段')
        if len(ids) != len(set(ids)):
            raise ValueError('模型提供商 id 重复')
        if values['llm']['primary'] and values['llm']['primary'] not in ids:
            raise ValueError('核心模型必须引用已有提供商 id')
        from zoneinfo import ZoneInfo
        validate_proactive(values['proactive'])
        c = values['compression']
        if c['keep_recent'] >= values['budget']['history_rounds']:
            raise ValueError('压缩保留轮数必须小于历史窗口')
        if any(pid not in ('', 'auxiliary') for pid in values['aux'].values()):
            raise ValueError('辅助任务仅可使用 auxiliary 模型池')
        servers=values['mcp']['servers']
        if len({s['id'] for s in servers}) != len(servers):
            raise ValueError('MCP 服务 id 重复')
        return copy.deepcopy(values)

    def save(self, values):
        checked = self.validate(values)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        # Restrictive permissions on POSIX; Windows uses the workspace's ACL.
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.close(descriptor)
        temporary.write_text(yaml.safe_dump(checked, allow_unicode=True, sort_keys=False), 'utf-8')
        os.replace(temporary, self.path)
        self.values = checked
        self._register_keys()
        self.generation += 1

    def snapshot(self):
        return ConfigSnapshot(1, self.generation, self.values, digest(SCHEMA))
