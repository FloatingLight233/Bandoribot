from __future__ import annotations
import argparse
import asyncio
import copy
import json
from pathlib import Path
from urllib.parse import urlsplit
import uuid
import logging
import yaml
from aiohttp import web
from jsonschema import Draft202012Validator, ValidationError
from core.bootstrap import Application
from core.contracts import ConversationKey, RawInput, digest, plain, TrustedInvocation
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
    except ValidationError as exc:
        event('请求校验失败', level=logging.WARNING, method=request.method, path=request.path)
        return web.json_response({'error': validation_message(exc)}, status=400)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        event('请求无效', level=logging.WARNING, method=request.method, path=request.path, error=type(exc).__name__)
        # Do not echo submitted config, provider errors or arbitrary user text.
        return web.json_response({'error': '请求无效：' + type(exc).__name__}, status=400)


def create_app(runtime):
    app = web.Application(middlewares=[boundary], client_max_size=2 * 1024 * 1024)
    tasks, results = {}, {}
    app[web.AppKey('runtime', Application)] = runtime
    prefix = '/api/v1'

    def json_response(value, status=200):
        return web.json_response(plain(value), status=status)

    def conversation(cid):
        if not any(r['key'] == cid for r in runtime.store.conversations()):
            raise web.HTTPNotFound()
        data = json.loads(cid)
        if len(data) != 5 or data[0] != 'default':
            raise web.HTTPForbidden()
        return ConversationKey(*data)

    async def status(request):
        return json_response({**runtime.store.stats(), 'demo': not runtime.config.values['llm']['providers'],
                              'config_generation': runtime.config.generation, 'active_turns': sum(not t.done() for t in tasks.values()),
                              'failed_commits': list(runtime.kernel.failed_commits),
                              'active_stages': [{'turn_id': turn, 'stage': stage}
                                                for turn, stage in runtime.kernel.active_stages.items()]})

    async def flow(request):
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
            'active': [{'turn_id': turn, 'stage': stage}
                       for turn, stage in runtime.kernel.active_stages.items()],
            'generation': runtime.plugins.generation,
        })

    async def usage(request):
        return json_response(runtime.store.usage_summary())

    async def config(request):
        if request.method == 'GET':
            return json_response({'values': runtime.config.public_values(), 'schema': SCHEMA})
        runtime.update_config(await request.json())
        await runtime.mcp.refresh(runtime.config.values['mcp']['servers'])
        return json_response({'generation': runtime.config.generation})

    async def provider_test(request):
        from core.services.provider_probe import probe_provider
        body = await request.json()
        Draft202012Validator({
            'type': 'object', 'required': ['provider'], 'additionalProperties': False,
            'properties': {'provider': {'type': 'object'},
                           'timeout': SCHEMA['properties']['llm']['properties']['timeout']},
        }).validate(body)
        candidate = copy.deepcopy(runtime.config.values)
        candidate['llm']['providers'] = [body['provider']]
        # Auxiliary references are unrelated to this isolated test.
        candidate['aux'] = {key: '' for key in candidate['aux']}
        checked = runtime.config.validate(runtime.config.prepare_update(candidate))
        return json_response(await probe_provider(checked['llm']['providers'][0],
                                                 body.get('timeout', checked['llm']['timeout'])))

    async def personas(request):
        if request.method=='POST':
            body=await request.json()
            if not isinstance(body,dict):raise ValueError('人格数据格式无效')
            detail=runtime.personas.create(body.get('name'),body.get('files'),body.get('trigger_names'),body.get('id'))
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
        runtime.update_config(values)
        runtime.store.audit('persona.default', {'id': pid})
        return json_response({'default': pid})

    async def persona_item(request):
        pid = request.match_info['pid']
        if request.method == 'GET':
            try:
                return json_response(runtime.personas.details(pid))
            except ValueError:
                raise web.HTTPNotFound() from None
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError('Invalid persona')
        files = body.get('files', {})
        trigger_names = body.get('trigger_names')
        runtime.personas.save(pid, files, trigger_names)
        runtime.store.audit('persona.update', {
            'id': pid, 'files': sorted(files), 'hash': digest(files),
            'trigger_names': trigger_names if trigger_names is not None else 'unchanged'})
        return json_response(runtime.personas.details(pid))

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
            preview.reload(settings)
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
        runtime.update_config(values)
        runtime.store.audit('plugin.update', {'id': pid, 'enabled': body['enabled']})
        return json_response({'ok': True})

    async def reload_plugins(request):
        runtime.update_config(copy.deepcopy(runtime.config.values))
        return json_response({'generation': runtime.plugins.generation})

    async def conversations(request):
        if request.method == 'GET':
            return json_response([{**r, 'persona': runtime.store.binding('conversation', r['key']) or '',
                                   'channel': json.loads(r['key'])[1], 'conversation_type': json.loads(r['key'])[2],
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
        if conv.key in runtime.kernel.active:
            raise web.HTTPConflict(text='会话有进行中的回合')
        for tid, context in list(runtime.kernel.failed_commits.items()):
            if context.conversation.key == conv.key:
                runtime.kernel.failed_commits.pop(tid, None)
        external_deletes = []
        settings = runtime.management.settings()
        if settings['backend'] == 'provider':
            items = await runtime.memory.listing(settings)
            external_deletes = [(plain(settings), item.id) for item in items
                                if item.tenant_id == conv.tenant_id and item.layer == 'persona_session'
                                and item.conversation_key == conv.key]
            if conv.key in runtime.kernel.active:
                raise web.HTTPConflict(text='会话有进行中的回合')
        runtime.store.delete_conversation(conv, external_deletes)
        return json_response({'ok': True})

    async def submit(request):
        body = await request.json()
        conv = conversation(body['conversation_key'])
        if conv.channel_id != 'web':
            raise web.HTTPForbidden(text='外部通道会话仅供查看，请从原通道发送消息')
        text = body['text']
        if not isinstance(text, str) or not text.strip() or len(text) > 50000:
            raise ValueError('Invalid message')
        tid = uuid.uuid4().hex
        raw = RawInput('web', body.get('message_id') or tid, conv.conversation_type,
                       conv.conversation_id, 'local', text)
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
        value = runtime.store.trace(tid)
        if value is None and tid in runtime.kernel.failed_commits:
            value = runtime.kernel.failed_commits[tid].trace
        if value is None:
            raise web.HTTPNotFound()
        return json_response(value)

    routes = [('GET', '/status', status), ('GET', '/flow', flow), ('GET', '/usage', usage),
              ('GET', '/config', config), ('PUT', '/config', config), ('POST', '/providers/test', provider_test),
              ('GET', '/personas', personas), ('POST', '/personas', personas), ('GET', '/personas/default', persona_default),
              ('PUT', '/personas/default', persona_default), ('PUT', '/personas/binding', bind),
              ('GET', '/personas/{pid}', persona_item), ('PUT', '/personas/{pid}', persona_item),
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--log-level', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'], default='INFO')
    args = parser.parse_args()
    configure_logging(args.log_level)
    runtime = Application(args.root, args.config)
    event('WebUI 启动', address=f'http://127.0.0.1:{args.port}', log_level=args.log_level)
    if not runtime.config.values['llm']['providers']:
        event('未配置真实模型，使用演示模式', level=logging.WARNING)
    try:
        web.run_app(create_app(runtime), host='127.0.0.1', port=args.port, access_log=None)
    finally:
        event('WebUI 停止')
        runtime.close()


if __name__ == '__main__':
    main()
