from __future__ import annotations
import argparse
import asyncio
import copy
import json
from dataclasses import replace
from pathlib import Path
import time
from urllib.parse import urlsplit
import uuid
import logging
import yaml
from aiohttp import web
from jsonschema import Draft202012Validator, ValidationError
from core.services.tasks import TaskConflict
from core.bootstrap import Application
from core.contracts import (ActorKey, ConversationKey, PublicError, RawInput, digest, plain,
                            TrustedInvocation, Attachment)
from core.config import SCHEMA
from core.observability import configure_logging, event

FLOW_STAGES = [
    ('S0', 'ingress', '接入'), ('S1', 'normalize', '归一化'), ('S2', 'session', '身份'),
    ('S3', 'trigger', '触发'), ('S4', 'context', '上下文'), ('S5', 'prompt.compile', 'Prompt'),
    ('S6', 'llm.invoke', '模型'), ('S7', 'validate', '校验'), ('S8', 'delivery', '分段'),
    ('S9', 'send', '发送'), ('S10', 'commit', '提交'),
]


def validation_message(exc):
    """Describe known fields without echoing submitted values or schema errors."""
    path = list(exc.absolute_path)
    if len(path) == 4 and path[:2] == ['llm', 'providers'] and isinstance(path[2], int):
        label = {'id': '标识', 'model': '模型名称', 'base_url': 'Base URL',
                 'key_env': '密钥环境变量名'}.get(path[3])
        if label:
            prefix = f'第 {path[2] + 1} 个模型提供商的「{label}」'
            if path[3] == 'key_env':
                return prefix + '应填写 DEEPSEEK_API_KEY 这样的环境变量名，不能填写 API Key 正文；仅允许字母、数字、下划线，且不能以数字开头。'
            return prefix + '格式无效或为空，请检查输入。'
    labels = {'total': '总 token 预算', 'history': '历史预算', 'history_rounds': '历史轮数',
              'minimum_rounds': '保底轮数', 'timeout': '模型超时', 'attempts': '模型调用次数'}
    if len(path) == 2 and path[0] in ('budget', 'llm') and path[1] in labels:
        return '配置字段「' + labels[path[1]] + '」的类型或取值范围无效。'
    return '配置格式无效，请检查字段类型、必填项与允许的取值。'


@web.middleware
async def boundary(request, handler):
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        origin = request.headers.get('Origin')
        host = request.headers.get('Host', '')
        # Non-browser clients omit Origin but must use JSON. Cross-origin forms cannot write.
        if origin and origin != request.scheme + '://' + host:
            raise web.HTTPForbidden(text='同源校验失败')
        if request.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise web.HTTPForbidden(text='同源校验失败')
        if request.content_type != 'application/json':
            raise web.HTTPUnsupportedMediaType(text='需要 application/json')
    if request.host.split(':')[0] not in ('127.0.0.1', 'localhost'):
        raise web.HTTPForbidden(text='不支持此 Host')
    try:
        response = await handler(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'"
        response.headers['Cache-Control'] = 'no-store'
        return response
    except TaskConflict as exc:
        return web.json_response({'error': exc.public_message}, status=409)
    except ValidationError as exc:
        event('请求校验失败', level=logging.WARNING, method=request.method, path=request.path)
        return web.json_response({'error': validation_message(exc)}, status=400)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        event('请求无效', level=logging.WARNING, method=request.method, path=request.path, error=type(exc).__name__)
        if isinstance(exc, PublicError):
            # Explicitly safe validation text for local operator forms; never raw payloads.
            return web.json_response({'error': exc.public_message}, status=getattr(exc, 'status', 400))
        # Do not echo submitted config, provider errors or arbitrary user text.
        return web.json_response({'error': '请求无效：' + type(exc).__name__}, status=400)


def create_app(runtime):
    app = web.Application(middlewares=[boundary], client_max_size=30 * 1024 * 1024)
    tasks, results = runtime.web_tasks, runtime.web_results
    app[web.AppKey('runtime', Application)] = runtime
    prefix = '/api/v1'

    def json_response(value, status=200):
        return web.json_response(plain(value), status=status)

    def public_call(fn, *args, **kwargs):
        """Run a local form operation and expose only its explicitly safe error text."""
        try:
            return fn(*args, **kwargs)
        except PublicError:
            raise
        except ValueError as exc:
            raise PublicError(str(exc)) from None

    def conversation(cid):
        if not any(r['key'] == cid for r in runtime.store.conversations()):
            raise web.HTTPNotFound()
        data = json.loads(cid)
        if len(data) != 5 or data[0] != 'default':
            raise web.HTTPForbidden()
        return ConversationKey(*data)

    async def commands(request):
        return json_response([{'name': name, 'description': spec.get('description', ''), 'admin': spec['admin'],
                               'canonical': spec.get('_canonical', name)}
                              for name, (spec, _) in runtime.commands.catalog().items()])

    async def status(request):
        return json_response({**runtime.store.stats(), 'demo': not runtime.config.values['llm']['providers'],
                              'config_generation': runtime.config.generation, 'active_turns': len(getattr(runtime.kernel, 'contexts', {})),
                              'failed_commits': list(runtime.kernel.failed_commits),
                              'active_stages': [{'turn_id': turn, 'stage': stage}
                                                for turn, stage in runtime.kernel.active_stages.items()]})

    async def flow(request):
        revisions = {'prompt_revision': runtime.prompt_revision, 'plugin_revision': runtime.plugin_revision}
        active = [{'turn_id': turn, 'stage': stage} for turn, stage in runtime.kernel.active_stages.items()]
        latest = request.query.get('latest') == '1'
        unchanged = latest and request.query.get('prompt') == runtime.prompt_revision
        if unchanged and request.query.get('plugins') == runtime.plugin_revision:
            return json_response({**revisions, 'active': active})
        channels = sorted(name[8:] for name in runtime.plugins.capabilities if name.startswith('channel:'))
        plugins = [{
            'id': item['id'], 'name': item['name'], 'version': item['version'],
            'state': item['state'], 'error': item.get('error', ''),
            'attach': item.get('attach', []), 'description': item.get('description', ''),
        } for item in runtime.plugins.items]
        return json_response({
            'stages': [{'id': sid, 'stage': stage, 'label': label} for sid, stage, label in FLOW_STAGES],
            'inputs': ['WebUI', 'CLI'],
            'outputs': ['本地回执', 'WebUI', 'CLI'] + channels,
            'capabilities': channels,
            'plugins': plugins,
            **revisions, 'active': active,
            'reply_prompt_assembly': __import__('core.services.prompt_layout', fromlist=['ASSEMBLY']).ASSEMBLY,
            'main_prompt': None if unchanged else ({'turn_id': next(reversed(runtime.kernel.live_prompts)), **next(reversed(runtime.kernel.live_prompts.values()))} if runtime.kernel.live_prompts else None),
            'prompts': {} if latest else {tid: {**packet, 'sections': [{**section, 'estimated_tokens': __import__('core.services.token_estimator', fromlist=['estimate']).estimate(section['text'])} for section in packet.get('sections', [])]} for tid, packet in runtime.kernel.live_prompts.items()},
            'generation': runtime.plugins.generation,
        })

    async def usage(request):
        return json_response(runtime.store.usage_summary())

    async def usage_calls(request):
        return json_response(runtime.services.usage.calls(
            limit=int(request.query.get('limit', 100)), offset=int(request.query.get('offset', 0)),
            **{key: request.query[key] for key in ('plugin_id', 'source', 'conversation_key') if key in request.query}))

    async def config(request):
        if request.method == 'GET':
            metadata = {}
            if runtime.workspace:
                workspace = runtime.workspace.config
                metadata.update(scopes=workspace.scopes, revision=workspace.revision(runtime.core_id))
            from core.services.retrieval import STATUS
            recent = {}
            for scope, record in STATUS.copy().items():
                if scope.startswith(digest(str(runtime.store.path))+':'):
                    recent[scope.rsplit(':',1)[-1]] = record
            return json_response({'retrieval_status':recent,'values': runtime.config.public_values(), 'schema': SCHEMA, 'plugin_revision': runtime.plugin_revision, **metadata})
        runtime.update_config(await request.json(), expected_revision=request.headers.get('X-Config-Revision'))
        if runtime.started:
            await runtime.mcp.refresh(runtime.config.values['mcp']['servers'])
        return json_response({'generation': runtime.config.generation})

    async def provider_test(request):
        from core.services.provider_probe import probe_provider, probe_search
        body = await request.json()
        Draft202012Validator({
            'type': 'object', 'required': ['provider'], 'additionalProperties': False,
            'properties': {'provider': {'type': 'object'},
                           'search': {'type': 'boolean'},
                           'timeout': SCHEMA['properties']['llm']['properties']['timeout']},
        }).validate(body)
        candidate = copy.deepcopy(runtime.config.values)
        candidate['llm']['providers'] = [body['provider']]
        candidate['llm']['primary'] = ''
        # Auxiliary references are unrelated to this isolated test.
        candidate['aux'] = {key: '' for key in candidate['aux']}
        checked = runtime.config.validate(runtime.config.prepare_update(candidate))
        probe = probe_search if body.get('search') else probe_provider
        return json_response(await probe(checked['llm']['providers'][0],
                                                 body.get('timeout', checked['llm']['timeout']),
                                                 report=lambda usage, status: runtime.services.usage.report(usage, source='provider-test', purpose='search-probe' if body.get('search') else 'probe', provider=body['provider']['id'], status=status)))

    async def personas(request):
        if request.method=='POST':
            body=await request.json()
            if not isinstance(body,dict):raise ValueError('人设数据格式无效')
            detail=runtime.personas.create(body.get('name'),body.get('files'),body.get('trigger_names'),body.get('id'),units=body.get('units'),mode=body.get('persona_mode','unitized'))
            runtime.store.audit('persona.create',{'id':detail['id'],'files':[f['name'] for f in detail['files']]})
            return json_response(detail,201)
        runtime.personas.reload()
        return json_response(runtime.personas.listing())

    async def persona_default(request):
        if request.method == 'GET':
            return json_response({'default': runtime.config.values['persona']['default']})
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError('Invalid persona')
        pid = body.get('persona')
        if not isinstance(pid, str) or not pid:
            raise ValueError('Invalid persona')
        pid = runtime.personas.resolve(pid).id
        values = copy.deepcopy(runtime.config.values)
        values['persona']['default'] = pid
        runtime.update_config(values, expected_revision=request.headers.get('X-Config-Revision'))
        runtime.store.audit('persona.default', {'id': pid})
        return json_response({'default': pid})

    async def persona_item(request):
        pid = request.match_info['pid']
        if request.method == 'GET':
            try:
                return json_response(runtime.personas.details(
                    pid, runtime.personas.unit_budget(
                        pid, runtime.config.values['persona'].get('unit_budget')),
                    runtime.config.values['budget']['persona'],
                    read_mode=runtime.config.values['persona']['read_mode'],
                    compact_config=runtime.config.values['persona']['compact'],
                    match_threshold=runtime.config.values['persona']['match_threshold']))
            except ValueError:
                raise web.HTTPNotFound() from None
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError('Invalid persona')
        files = body.get('files', {})
        trigger_names = body.get('trigger_names')
        if body.get('source_version') and body['source_version'] != runtime.personas.details(pid)['source_version']:
            raise PublicError('人设已被修改，请重新加载后审核')
        public_call(runtime.personas.save, pid, files, trigger_names, body.get('persona_mode'),
                    body.get('units'), body.get('unit_budget'), body.get('unit_sets'), body.get('lora_persona'))
        runtime.store.audit('persona.update', {
            'id': pid, 'files': sorted(files), 'hash': digest(files),
            'trigger_names': trigger_names if trigger_names is not None else 'unchanged',
            'persona_mode': body.get('persona_mode') or 'unchanged',
            'unit_sets': {k: len(v) for k, v in (body.get('unit_sets') or {}).items()},
            'units': len(body.get('units') or []) if body.get('units') is not None else 'unchanged'})
        return json_response(runtime.personas.details(
            pid, runtime.personas.unit_budget(
                pid, runtime.config.values['persona'].get('unit_budget')),
            runtime.config.values['budget']['persona'],
                    read_mode=runtime.config.values['persona']['read_mode'],
                    compact_config=runtime.config.values['persona']['compact'],
                    match_threshold=runtime.config.values['persona']['match_threshold']))

    async def embedding_model(request):
        from core.services.retrieval.downloads import FILES, status
        model = request.match_info['model']
        if model not in FILES:
            raise PublicError('未知的内置模型')
        return json_response(status(model, start=request.method == 'POST'))

    async def persona_transcribe(request):
        from types import SimpleNamespace
        from core.services.persona import normalize_units, MAX_UNITS
        persona = runtime.personas.resolve(request.match_info['pid'])
        body = await request.json()
        if not isinstance(body, dict) or set(body) - {'text', 'count', 'target', 'source_version', 'source'}:
            raise PublicError('转写请求仅支持 text 和 count')
        from core.services.token_estimator import estimate
        text, count = body.get('text'), body.get('count')
        source_tokens = None
        if body.get('source') in ('legacy','unitized'):
            detail = runtime.personas.details(persona.id)
            if detail['source_version'] != body.get('source_version'):
                raise PublicError('来源已变更，请重新加载')
            if body['source']=='legacy':
                text = '\n'.join(f['text'] for f in detail['files'])
            else:
                units = detail['unit_sets']['unitized']
                replaced = {u['supersedes'] for u in units if u['status']=='active'}
                units = [u for u in units if u['status']=='active' and 'model' in u['known_by'] and u['id'] not in replaced]
                source_tokens = sum(estimate(u['text']) for u in units)
                text = '\n'.join(json.dumps({k:u[k] for k in ('text','label','type','scope','valid_from','valid_to','known_by')},
                                           ensure_ascii=False) for u in units)
        if not isinstance(text, str) or not text.strip():
            raise PublicError('请填写待转写的人设文本')
        if count is not None and (type(count) is not int or not 1 <= count <= MAX_UNITS):
            raise PublicError('单元条数须为 1 到 200 的整数，或留空')
        config = runtime.config.snapshot()
        if not config.values['llm']['providers']:
            raise PublicError('请先配置模型提供商再进行 LLM 转写')
        ctx = SimpleNamespace(turn_id='persona-transcribe:' + uuid.uuid4().hex,
                              trace=[], config=config)
        data = dict(text=text, count=count, persona=persona.name)
        compact = body.get('target') == 'compact'
        if compact:
            limits = config.values['persona']['compact']
            source_tokens = source_tokens if source_tokens is not None else estimate(text)
            per_unit = limits['unit_tokens']
            total = min(limits['total_tokens'], max(per_unit, source_tokens * limits['compression_percent'] // 100))
            data.update(compact=True, unit_tokens=per_unit, total_tokens=total)
        for attempt in range(2):
            try:
                value = await runtime.aux.run('transcribe_units', data, ctx)
            except Exception:
                raise PublicError('LLM 转写失败，请检查模型配置或重试') from None
            units = value.get('units') if isinstance(value, dict) else None
            if not compact or not isinstance(units, list) or not 1 <= len(units) <= MAX_UNITS:
                break
            costs = [estimate(u['text'].strip()) for u in units
                     if isinstance(u, dict) and isinstance(u.get('text'), str)]
            if len(costs) != len(units) or (max(costs) <= per_unit and sum(costs) <= total):
                break
            message = f'精简转写超限，最长单元 {max(costs)}/{per_unit}，正文合计 {sum(costs)}/{total} token'
            if attempt:
                raise PublicError(message + '。请减少条数或调整精简转写设置。')
            data = dict(data, feedback=message)
        if not isinstance(units, list) or not units or len(units) > MAX_UNITS:
            raise PublicError('模型未返回有效的人设单元列表，请重试')
        if count is not None and len(units) != count:
            raise PublicError('模型返回的单元条数与指定条数不符，请重试')
        batch = uuid.uuid4().hex[:12]
        drafts = []
        for i, raw in enumerate(units):
            if not isinstance(raw, dict):
                raise PublicError('模型返回的人设单元格式无效，请重试')
            drafts.append({**raw, 'id': f'import-{batch}-{i + 1}', 'source': 'llm-transcription'})
        normalized = public_call(normalize_units, drafts)
        return json_response({'units': normalized})

    async def persona_preview(request):
        from core.services.persona import normalize_units
        pid = request.match_info['pid']
        persona = runtime.personas.resolve(pid)
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError('Invalid persona preview')
        if set(body) - {'units', 'scene', 'unit_budget', 'now', 'query', 'read_mode', 'persona_mode'}:
            raise ValueError('Unsupported persona preview field')
        if body.get('units') is not None:
            persona = replace(persona, units=public_call(normalize_units, body['units']),
                              persona_mode='compact' if body.get('persona_mode')=='compact' else 'unitized')
        scene = body.get('scene') or 'private'
        if not isinstance(scene, str) or not scene or len(scene) > 200:
            raise ValueError('Invalid scene')
        budget = body.get('unit_budget', runtime.personas.unit_budget(
            pid, runtime.config.values['persona'].get('unit_budget')))
        if budget is not None and (isinstance(budget, bool) or not isinstance(budget, int) or not 1 <= budget <= 1000000):
            raise ValueError('Invalid unit budget')
        now = body.get('now') or time.time()
        if not isinstance(now, (int, float)) or now < 0:
            raise ValueError('Invalid preview clock')
        cfg = runtime.config.values['persona']
        profile = cfg['compact'] if persona.persona_mode == 'compact' else cfg
        render = await asyncio.to_thread(public_call, runtime.personas.render, persona, scene=scene, audience='model',
                             algorithm=profile['retrieval']['algorithm'],
                             resident_tokens=profile.get('resident_tokens', 256),
                             retrieval=profile['retrieval'],
                             embedding=runtime.config.values['persona']['embedding'], scope=runtime.core_id+pid,
                             now=now, budget=budget, query=str(body.get('query', '')),
                             read_mode=body.get('read_mode', runtime.config.values['persona']['read_mode']),
                             match_threshold=profile['match_threshold'])
        legacy_chars = runtime.personas.legacy_chars(pid)
        unit_chars = sum(len(unit.text) for unit in persona.units) if persona.units else 0
        persona_cap = runtime.config.values['budget']['persona']
        from core.services.token_estimator import estimate
        over_legacy = runtime.personas.legacy_tokens(pid)>persona_cap
        over_unit = bool(persona.persona_mode!='legacy' and budget and estimate(render.text)>budget)
        return json_response({'render': plain(render), 'budget': budget, 'chars': len(render.text), 'tokens': estimate(render.text),
                              'legacy_chars': legacy_chars, 'unit_chars': unit_chars, 'legacy_tokens':runtime.personas.legacy_tokens(pid),
                              'persona_cap': persona_cap, 'over_legacy_cap': over_legacy,
                              'over_unit_cap': over_unit,
                              'over_all_caps': over_legacy and over_unit})

    async def bind(request):
        body = await request.json()
        conv = conversation(body['conversation_key'])
        persona = runtime.personas.resolve(body['persona']) if body.get('persona') else None
        runtime.store.bind('conversation', conv.key, persona)
        return json_response({'ok': True})

    async def input_channels(request):
        channels = {'web', 'cli'}
        channels.update(runtime.defaults.senders)
        channels.update(name[8:] for name in runtime.plugins.capabilities if name.startswith('channel:'))
        for row in runtime.store.conversations():
            key = json.loads(row['key'])
            if key[0] == 'default':
                channels.add(key[1])
        return json_response(sorted(channels))

    async def plugin_editor(request):
        factory = runtime.plugins.capabilities.get('expression:' + request.match_info['pid'] + '_editor')
        body = await request.json()
        spec = getattr(runtime.plugins, 'editor_specs', {}).get(request.match_info['pid'])
        if spec:
            import importlib.util
            module_spec = importlib.util.spec_from_file_location('plugin_config_editor', spec[0])
            module = importlib.util.module_from_spec(module_spec)
            module_spec.loader.exec_module(module)
            editor = getattr(module, spec[1])(runtime)
            try:
                return json_response(await editor(body['operation'], body))
            except ValueError as exc:
                message = getattr(exc, 'public_message', '插件编辑请求无效，请检查设置。')
                return json_response({'error': message}, status=400)
        if factory is None and body.get('operation') in ('catalog', 'package_models', 'test', 'test_connection', 'load_model', 'unpack'):
            # Configuration inspection/testing must work while reply mirroring is disabled.
            # Build an isolated registry; never start hosts or persist enablement.
            from core.plugins import PluginManager
            pid = request.match_info['pid']
            if not any(item['id'] == pid for item in runtime.plugins.items):
                raise web.HTTPNotFound()
            settings = copy.deepcopy(runtime.config.values['plugins'])
            settings.setdefault(pid, {})['enabled'] = True
            preview = PluginManager(runtime.root / 'plugins')
            preview.reload(settings, previous=runtime.plugins, changed={pid})
            factory = preview.capabilities.get('expression:' + pid + '_editor')
        if factory is None:
            raise web.HTTPBadRequest(text='自然语言生成需要先启用插件；读取模型和测试无需启用。')
        return json_response(await factory()(body['operation'], body))

    async def plugins(request):
        if request.method == 'GET':
            items = []
            for item in runtime.plugins.items:
                value = dict(item)
                value['host'] = runtime.hosts.status.get(item['id'])
                value['failures'] = runtime.kernel.failures[(runtime.plugins.generation, item['id'])]
                if value['failures'] >= 3:
                    value['state'], value['error'] = 'failed', '熔断：连续失败三次，请重载'
                items.append(value)
            return json_response(items)
        body = await request.json()
        values = copy.deepcopy(runtime.config.values)
        pid = body['id']
        if pid not in {p['id'] for p in runtime.plugins.items}:
            raise ValueError('Unknown plugin')
        if not isinstance(body['enabled'], bool) or not isinstance(body.get('config', {}), dict):
            raise ValueError('Invalid plugin settings')
        plugin = next(p for p in runtime.plugins.items if p['id'] == pid)
        config = dict(body.get('config', {}))
        schema = plugin.get('config_schema')
        if schema:
            for key, definition in schema.get('properties', {}).items():
                if 'default' in definition:
                    config.setdefault(key, definition['default'])
            try:
                Draft202012Validator(schema).validate(config)
            except ValidationError as exc:
                label = exc.schema.get('title', '插件配置字段') if isinstance(exc.schema, dict) else '插件配置字段'
                reason = {'maxLength': f'长度超过 {exc.validator_value} 字符',
                          'minLength': '内容过短', 'type': '类型不正确',
                          'additionalProperties': '包含不支持的字段', 'oneOf': 'JSON 结构不符合要求'}.get(exc.validator, '格式或取值不符合要求')
                return json_response({'error': f'「{label}」{reason}，请检查后重试。'}, status=400)
        values['plugins'][pid] = {'enabled': body['enabled'], 'config': config}
        runtime.update_config(values, plugin_id=pid, expected_revision=request.headers.get('X-Config-Revision'))
        runtime.store.audit('plugin.update', {'id': pid, 'enabled': body['enabled']})
        return json_response({'ok': True})

    async def reload_plugins(request):
        runtime.update_config(copy.deepcopy(runtime.config.values), force_reload=True, expected_revision=request.headers.get('X-Config-Revision'))
        return json_response({'generation': runtime.plugins.generation})

    async def conversations(request):
        if request.method == 'GET':
            return json_response([{**r, 'persona': runtime.store.binding('conversation', r['key']) or '',
                                   'channel': json.loads(r['key'])[1], 'conversation_type': json.loads(r['key'])[2],
                                   'policy_id': ':'.join(json.loads(r['key'])[1:2] + json.loads(r['key'])[3:4]),
                                   'can_send': json.loads(r['key'])[1] == 'web'}
                                  for r in runtime.store.conversations() if json.loads(r['key'])[0] == 'default'])
        body = await request.json()
        title = body.get('title', '新会话')
        kind = body.get('type', 'private')
        if not isinstance(title, str) or len(title) > 100 or kind not in ('private', 'group'):
            raise ValueError('Invalid conversation')
        conv = ConversationKey('default', 'web', kind, kind + ':' + uuid.uuid4().hex)
        runtime.store.create_conversation(conv, title or '新会话')
        runtime.store.audit('conversation.create', {'key_hash': __import__('hashlib').sha256(conv.key.encode()).hexdigest()})
        return json_response({'key': conv.key}, 201)

    async def messages(request):
        conv = conversation(request.query['conversation_key'])
        return json_response(runtime.store.messages(conv.key))

    async def conversation_item(request):
        conv = conversation(request.match_info['key'])
        if request.method == 'PUT':
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError('Invalid title')
            title = body.get('title')
            if not isinstance(title, str):
                raise ValueError('Invalid title')
            runtime.store.rename_conversation(conv, title)
            return json_response({'key': conv.key, 'title': title.strip()})
        if conv.key in runtime.kernel.active or any(ctx.conversation.key == conv.key for ctx in getattr(runtime.kernel,'contexts',{}).values()):
            raise web.HTTPConflict(text='会话有进行中的回合')
        for tid, context in list(runtime.kernel.failed_commits.items()):
            if context.conversation.key == conv.key:
                runtime.kernel.failed_commits.pop(tid, None)
        external_deletes = []
        settings = runtime.management.settings()
        if settings['backend'] == 'provider':
            items = await runtime.memory.listing(settings)
            external_deletes = [(plain(settings), item.id) for item in items
                                if item.tenant_id == conv.tenant_id and item.layer == 'session'
                                and item.conversation_key == conv.key]
            if conv.key in runtime.kernel.active or any(ctx.conversation.key == conv.key for ctx in getattr(runtime.kernel,'contexts',{}).values()):
                raise web.HTTPConflict(text='会话有进行中的回合')
        runtime.store.delete_conversation(conv, external_deletes)
        return json_response({'ok': True})

    async def submit(request):
        body = await request.json()
        conv = conversation(body['conversation_key'])
        if conv.channel_id != 'web':
            raise web.HTTPForbidden(text='外部通道会话仅供查看，请从原通道发送消息')
        attachments = tuple(Attachment(**a) for a in body.get('attachments', []))
        for a in attachments:
            runtime.media.info(a.id)
        text = body.get('text', '')
        if not isinstance(text, str) or (not text.strip() and not attachments) or len(text) > 50000:
            raise ValueError('Invalid message')
        tid = uuid.uuid4().hex
        raw = RawInput('web', body.get('message_id') or tid, conv.conversation_type,
                       conv.conversation_id, 'local', text, attachments=attachments)
        async def work():
            try:
                results[tid] = await runtime.kernel.handle(raw, turn_id=tid,invocation=TrustedInvocation('user','web'))
            except asyncio.CancelledError:
                results[tid] = {'turn_id': tid, 'outcome': 'interrupted', 'error': '排队回合已取消'}
            except Exception as exc:
                results[tid] = {'turn_id': tid, 'outcome': 'error', 'error': type(exc).__name__}
            # Completed task/result cache is bounded; persistent traces remain queryable.
            if len(results) > 500:
                for old in list(results)[:len(results)-500]:
                    results.pop(old, None)
                    tasks.pop(old, None)
        tasks[tid] = asyncio.create_task(work())
        return json_response({'turn_id': tid}, 202)

    async def turn(request):
        tid = request.match_info['tid']
        if tid in results:
            return json_response(results[tid])
        if tid not in tasks:
            raise web.HTTPNotFound()
        return json_response({'turn_id': tid, 'outcome': 'running'})

    async def cancel(request):
        task = tasks.get(request.match_info['tid'])
        if not task:
            raise web.HTTPNotFound()
        task.cancel()
        return json_response({'ok': True})

    async def retry_commit(request):
        tid = request.match_info['tid']
        result = await runtime.kernel.retry_commit(tid)
        results[tid] = result
        return json_response(result)

    async def traces(request):
        return json_response(runtime.store.trace_overview())

    async def trace(request):
        tid = request.match_info['tid']
        path = runtime.kernel.trace_root / (digest(tid) + '.json')
        value = json.loads(path.read_text(encoding='utf-8')) if path.exists() else runtime.store.trace(tid)
        if value is None and tid in runtime.kernel.failed_commits:
            value = runtime.kernel.failed_commits[tid].trace
        if value is None:
            raise web.HTTPNotFound()
        return json_response(value)

    def subject_id_for(conv, actor):
        person_id = runtime.identity.memory_person(actor)
        return runtime.subject_profiles.subject_id(
            conv, actor, person_id, bot_user_id=runtime.config.values.get('bot_user_id', ''),
            group_isolation=runtime.config.values['subjects']['group_isolation'])

    async def subjects(request):
        if request.method == 'POST':
            body = await request.json()
            sid = body.get('subject_id', '')
            text = body.get('text', '')
            if not isinstance(sid, str) or not sid or len(sid) > 512 or not (
                    sid.startswith('person:') or sid.startswith('group:')):
                raise PublicError('聊天对象 ID 无效')
            data = public_call(runtime.subject_profiles.save, sid, text,
                               max_chars=runtime.config.values['subjects']['profile_max_chars'])
            runtime.store.audit('subject_profile.create', {'subject_hash': digest(sid), 'chars': len(text)})
            return json_response({'subject_id': sid, 'version': data['version']}, status=201)
        found, profiles = {}, {row['subject_id']: row for row in runtime.subject_profiles.listing()}
        for row in runtime.store.subject_rows():
            try:
                conv = ConversationKey(*json.loads(row['conversation_key']))
                actor = ActorKey(**json.loads(row['actor']))
                sid = subject_id_for(conv, actor)
            except (ValueError, TypeError, KeyError):
                continue
            if not sid:
                continue
            profile = profiles.get(sid)
            found[sid] = {'subject_id': sid, 'channel': conv.channel_id,
                          'conversation_type': conv.conversation_type,
                          'conversation_id': conv.conversation_id,
                          'platform_user_id': actor.platform_user_id,
                          'display_name': actor.platform_user_id,
                          'has_profile': bool(profile and profile['text']),
                          'profile_version': profile['version'] if profile else 0,
                          'deleted': bool(profile and profile['deleted']),
                          'subject_hash': digest(sid)}
        for sid, profile in profiles.items():
            if sid in found:
                found[sid].update(has_profile=bool(profile['text']), profile_version=profile['version'],
                                  deleted=profile['deleted'])
            else:
                kind, _, rest = sid.partition(':')
                found[sid] = {'subject_id': sid, 'channel': '', 'conversation_type': 'private' if kind == 'person' else 'group',
                              'conversation_id': '', 'platform_user_id': rest.rsplit(':', 1)[-1],
                              'display_name': rest.rsplit(':', 1)[-1],
                              'has_profile': bool(profile['text']), 'profile_version': profile['version'],
                              'deleted': profile['deleted'], 'subject_hash': digest(sid)}
        return json_response(sorted(found.values(), key=lambda x: (x['channel'], x['display_name'], x['subject_id'])))

    async def subject_profile(request):
        sid = request.match_info['subject_id']
        if not isinstance(sid, str) or not (sid.startswith('person:') or sid.startswith('group:')):
            raise PublicError('聊天对象 ID 无效')
        if request.method == 'GET':
            data = runtime.subject_profiles.snapshot(sid)
            return json_response({'subject_id': sid, 'text': data.text, 'version': data.version,
                                  'subject_hash': data.subject_hash})
        if request.method == 'DELETE':
            public_call(runtime.subject_profiles.delete, sid)
            runtime.store.audit('subject_profile.delete', {'subject_hash': digest(sid)})
            return json_response({'subject_id': sid, 'deleted': True})
        body = await request.json()
        if set(body) - {'text'}:
            raise PublicError('聊天对象档案只接受正文')
        text = body.get('text', '')
        data = public_call(runtime.subject_profiles.save, sid, text,
                           max_chars=runtime.config.values['subjects']['profile_max_chars'])
        runtime.store.audit('subject_profile.update', {'subject_hash': digest(sid),
                                                       'chars': len(text), 'version': data['version']})
        return json_response({'subject_id': sid, 'text': text, 'version': data['version']})

    async def subject_merge(request):
        body = await request.json()
        if set(body) - {'source', 'target'}:
            raise PublicError('合并请求只接受 source/target')
        source, target = body.get('source'), body.get('target')
        if (not isinstance(source, str) or not isinstance(target, str)
                or not (source.startswith('person:') or source.startswith('group:'))
                or not (target.startswith('person:') or target.startswith('group:'))):
            raise PublicError('聊天对象 ID 无效')
        result = public_call(runtime.subject_profiles.merge, source, target,
                             max_chars=runtime.config.values['subjects']['profile_max_chars'])
        runtime.store.audit('subject_profile.merge', {
            'source_hash': digest(source), 'target_hash': digest(target),
            'conflict': result['conflict'], 'version': result['target']['version']})
        return json_response({'ok': True, 'conflict': result['conflict'],
                              'version': result['target']['version']})

    async def subject_restore(request):
        body = await request.json()
        if set(body) - {'subject_id'}:
            raise PublicError('恢复请求只接受 subject_id')
        sid = body.get('subject_id')
        if (not isinstance(sid, str)
                or not (sid.startswith('person:') or sid.startswith('group:'))):
            raise PublicError('聊天对象 ID 无效')
        data = public_call(runtime.subject_profiles.restore, sid)
        runtime.store.audit('subject_profile.restore', {'subject_hash': digest(sid),
                                                        'version': data['version']})
        return json_response({'ok': True, 'version': data['version']})

    async def relationships_migration(request):
        return json_response(runtime.management.relationship_report())

    async def media_upload(request):
        import base64
        body = await request.json()
        return json_response(runtime.media.save(base64.b64decode(body['data'], validate=True), body['mime']))

    async def media_read(request):
        media_id = request.match_info['media_id']
        info = runtime.media.info(media_id)
        return web.Response(body=runtime.media.read(media_id), content_type=info['mime'],
                            headers={'X-Content-Type-Options': 'nosniff'})

    app.router.add_post(prefix + '/media', media_upload)
    app.router.add_get(prefix + '/media/{media_id}', media_read)

    routes = [('GET', '/commands', commands), ('GET', '/status', status), ('GET', '/flow', flow), ('GET', '/usage', usage), ('GET', '/usage/calls', usage_calls),
              ('GET', '/embedding/models/{model}', embedding_model),
              ('POST', '/embedding/models/{model}', embedding_model),
              ('GET', '/config', config), ('PUT', '/config', config), ('POST', '/providers/test', provider_test),
              ('GET', '/personas', personas), ('POST', '/personas', personas),
              ('GET', '/subjects', subjects), ('POST', '/subjects', subjects),
              ('POST', '/subjects/merge', subject_merge),
              ('POST', '/subjects/restore', subject_restore),
              ('GET', '/subjects/{subject_id}', subject_profile), ('PUT', '/subjects/{subject_id}', subject_profile),
              ('DELETE', '/subjects/{subject_id}', subject_profile),
              ('GET', '/relationships/migration', relationships_migration),
              ('GET', '/personas/default', persona_default),
              ('PUT', '/personas/default', persona_default), ('PUT', '/personas/binding', bind),
              ('GET', '/personas/{pid}', persona_item), ('PUT', '/personas/{pid}', persona_item),
              ('POST', '/personas/{pid}/preview', persona_preview),
              ('POST', '/personas/{pid}/transcribe', persona_transcribe),
              ('POST', '/plugins/{pid}/editor', plugin_editor), ('GET', '/channels', input_channels), ('GET', '/plugins', plugins), ('PUT', '/plugins', plugins), ('POST', '/plugins/reload', reload_plugins),
              ('GET', '/conversations', conversations), ('POST', '/conversations', conversations),
              ('PUT', '/conversations/{key}', conversation_item), ('DELETE', '/conversations/{key}', conversation_item),
              ('GET', '/messages', messages), ('POST', '/turns', submit), ('GET', '/turns/{tid}', turn),
              ('POST', '/turns/{tid}/cancel', cancel), ('POST', '/turns/{tid}/retry-commit', retry_commit),
              ('GET', '/traces', traces), ('GET', '/traces/{tid}', trace)]
    for method, route, handler in routes:
        app.router.add_route(method, prefix + route, handler)
    async def plugin_asset(request):
        key = (request.match_info['pid'], request.match_info['asset'])
        path = runtime.plugins.web_assets.get(key)
        if path is None:
            raise web.HTTPNotFound()
        # Recheck containment in case a declared file became a symlink after reload.
        manifest_root = next((p.parent for p in runtime.plugins.root.glob('*/manifest.yaml')
                              if yaml.safe_load(p.read_text('utf-8')).get('id') == key[0]), None)
        if manifest_root is None or not path.resolve().is_relative_to(manifest_root.resolve()):
            raise web.HTTPNotFound()
        return web.FileResponse(path)
    app.router.add_get(prefix + '/plugins/{pid}/assets/{asset:.+}', plugin_asset)
    webroot = Path(__file__).parent / 'web'
    async def index(request):
        return web.FileResponse(webroot / 'index.html')
    app.router.add_get('/', index)
    app.router.add_static('/static/', webroot, show_index=False)
    from core.m2_http import add_routes
    add_routes(app,runtime)
    from core.task_http import add_routes as add_task_routes
    add_task_routes(app, runtime)

    async def cleanup(application):
        pending = [t for t in tasks.values() if not t.done()]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await runtime.stop()
    async def startup(application):await runtime.start()
    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    return app


def run_service(root, port=8765, config=None, *, log_level='INFO', initial_core=None, on_ready=None):
    """Run the workspace management service in the current process/console."""
    from core.launch import WorkspaceLock, WorkspaceBusy
    from core.multicore import CoreManager
    from core.workspace_http import serve
    root = Path(root).resolve()
    config_path = Path(config).resolve() if config is not None else None
    configure_logging(log_level)
    lock = WorkspaceLock(root, port=port, config=config_path)
    try:
        lock.acquire()
    except WorkspaceBusy:
        event('此工作区已有管理服务或 CLI 在运行', level=logging.ERROR)
        raise
    manager = None
    try:
        manager = CoreManager(root, config_path)
        event('WebUI 启动', address=f'http://127.0.0.1:{port}', log_level=log_level)
        asyncio.run(serve(manager, port, initial_core=initial_core, on_ready=on_ready))
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        event('WebUI 监听失败', level=logging.ERROR, error=type(exc).__name__)
        raise
    finally:
        event('WebUI 停止')
        lock.release()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--log-level', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'], default='INFO')
    args = parser.parse_args()
    from core.launch import WorkspaceBusy
    try:
        run_service(args.root, args.port, args.config, log_level=args.log_level)
    except (WorkspaceBusy, OSError):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
