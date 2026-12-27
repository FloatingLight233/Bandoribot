"""Public workspace routes and per-core API dispatch."""
import asyncio
import sys
import uuid
from pathlib import Path
from aiohttp import web
from yarl import URL
from core.contracts import PublicError, RawInput, TrustedInvocation, plain
from core.launch import workspace_id
from core.multicore import CoreUnavailable
from core.http import boundary, create_app
from core.retention import Retention, DEFAULTS


def create_workspace_app(manager):
    app = web.Application(middlewares=[boundary], client_max_size=30 * 1024 * 1024)
    webroot = Path(__file__).parent / 'web'
    retention = Retention(manager.root)
    app.cleanup_ctx.append(retention.lifecycle)

    async def retention_settings(request):
        if request.method == 'PUT':
            try:
                retention.save(await request.json())
            except ValueError as exc:
                raise PublicError(str(exc)) from exc
        return web.json_response(dict(policy=retention.policy or DEFAULTS, status=retention.status))

    app.router.add_get('/api/v1/workspace/retention', retention_settings)
    app.router.add_put('/api/v1/workspace/retention', retention_settings)

    async def index(request):
        return web.FileResponse(webroot / 'index.html')

    async def cores(request):
        if request.method == 'GET':
            return web.json_response({'cores': [manager.describe(cid) for cid in manager.slots],
                                      'workspace_id': workspace_id(manager.root),
                                      'shared_revision': manager.config.shared_revision,
                                      'warnings': manager.warnings})
        try:
            body = {} if request.method == 'DELETE' else await request.json()
            if not isinstance(body, dict):
                raise PublicError('需要 JSON 对象')
            cid = request.match_info.get('cid')
            action = request.match_info.get('action')
            if cid and cid not in manager.slots:
                raise web.HTTPNotFound()
            if manager.closing:
                raise CoreUnavailable('工作区正在退出')
            if request.method == 'DELETE':
                return web.json_response(await manager.delete(cid))
            if not cid or request.method == 'PATCH':
                name = body.get('name')
                if not isinstance(name, str) or not name.strip() or len(name.strip()) > 64:
                    raise PublicError('请输入 1–64 个字符的核心名称')
                if cid:
                    item = manager.rename(cid, name.strip())
                else:
                    item = manager.create(name.strip(), body.get('copy_from'))
                return web.json_response(item, status=200 if cid else 201)
            if action == 'launcher':
                if manager.slots[cid].state == 'deleting':
                    raise CoreUnavailable('核心正在删除')
                manager.launchers.ensure(cid, manager.config.cores[cid]['name'])
                return web.json_response(manager.describe(cid))
            item = await (manager.start(cid) if action == 'start' else manager.stop(cid))
            return web.json_response(item, status=409 if item['state'] == 'failed' else 200)
        except CoreUnavailable as exc:
            return web.json_response({'error': exc.public_message}, status=409)
        except PublicError:
            raise
        except OSError:
            if request.method == 'DELETE':
                return web.json_response({'error': '核心文件清理或配置保存失败，请检查文件占用和目录权限后重试'}, status=409)
            return web.json_response({'error': '无法写入配置或启动脚本，请检查目录权限及文件占用'}, status=409)
        except ValueError:
            if request.method == 'DELETE':
                return web.json_response({'error': '无法安全删除：请检查启动脚本是否被修改、私有目录是否包含链接，或是否有待恢复的清理记录'}, status=409)
            return web.json_response({'error': '核心名称或配置无效，请检查重名、文件冲突及保留字符'}, status=400)

    async def shutdown(request):
        manager.shutdown.set()
        return web.json_response({'ok': True})

    async def dispatch(request):
        cid = request.match_info.get('cid', 'default')
        if cid not in manager.slots:
            raise web.HTTPNotFound()
        # Preserve percent-encoded slash and JSON conversation keys.
        prefix = '/api/v1' + ('/cores/' + cid if 'cid' in request.match_info else '')
        path = request.rel_url.raw_path[len(prefix):]
        write = request.method not in ('GET', 'HEAD')
        config_write = write and path in ('/config', '/plugins', '/plugins/reload',
                                         '/task-settings', '/personas/default')
        offline_ok = not write or config_write or path == '/personas' or (
            path.startswith('/personas/') and (request.method == 'PUT' or path.endswith('/preview')))
        try:
            async with manager.request(cid, online=not offline_ok) as runtime:
                slot = manager.slots[cid]
                if path == '/cli' and request.method == 'POST':
                    body = await request.json()
                    raw = RawInput('cli', uuid.uuid4().hex, 'private', body['conversation'], 'local', body['text'])
                    result = await runtime.kernel.handle(raw, invocation=TrustedInvocation('user', 'deny'))
                    return web.json_response(plain(result))
                if slot.router is None:
                    slot.router = create_app(runtime).router
                    slot.router.freeze()
                query = request.rel_url.raw_query_string
                url = URL('/api/v1' + path + (('?' + query) if query else ''), encoded=True)
                match = await slot.router.resolve(request.clone(rel_url=url))
                if match.http_exception:
                    raise match.http_exception
                request.match_info.update(match)
                if config_write:
                    await request.read()
                    expected = request.headers.get('X-Config-Revision')
                    if expected and expected != manager.config.revision(cid):
                        return web.json_response({'error': '配置已更新，请重新加载后再保存',
                                                  'code': 'revision_conflict'}, status=409)
                response = await match.handler(request)
                if write and path.startswith('/personas') and response.status < 300:
                    manager.reload_personas()
                if config_write or path in ('/config', '/plugins', '/task-settings', '/personas/default'):
                    response.headers['X-Config-Revision'] = manager.config.revision(cid)
                return response
        except CoreUnavailable as exc:
            return web.json_response({'error': exc.public_message, 'code': 'core_stopped'}, status=409)

    async def cleanup(application):
        await manager.close()

    app.router.add_get('/', index)
    app.router.add_static('/static/', webroot, show_index=False)
    app.router.add_get('/api/v1/cores', cores, allow_head=False)
    app.router.add_post('/api/v1/cores', cores)
    app.router.add_patch('/api/v1/cores/{cid}', cores)
    app.router.add_delete('/api/v1/cores/{cid}', cores)
    app.router.add_post('/api/v1/cores/{cid}/{action:start|stop|launcher}', cores)
    app.router.add_post('/api/v1/workspace/shutdown', shutdown)
    app.router.add_route('*', '/api/v1/cores/{cid}/{tail:.*}', dispatch)
    app.router.add_route('*', '/api/v1/{tail:.*}', dispatch)
    app.on_cleanup.append(cleanup)
    return app


def _finish_reset_close(context):
    """On Windows a peer reset can interrupt Proactor cleanup after protocol notification."""
    exc = context.get('exception')
    if (not isinstance(exc, ConnectionResetError) or getattr(exc, 'winerror', None) != 10054
            or exc.__context__ is not None):
        return False
    tb = exc.__traceback__
    while tb and tb.tb_next:
        tb = tb.tb_next
    if not tb:
        return False
    frame = tb.tb_frame
    if (frame.f_globals.get('__name__') != 'asyncio.proactor_events'
            or frame.f_code.co_qualname != '_ProactorBasePipeTransport._call_connection_lost'):
        return False
    # CPython's shutdown() raised before close() and Server._detach().
    # Do not retry the callback: protocol.connection_lost() has already run.
    transport = frame.f_locals['self']
    sock = getattr(transport, '_sock', None)
    if sock is None or not transport.is_closing():
        return False
    sock.close()
    transport._sock = None
    server = getattr(transport, '_server', None)
    if server is not None:
        server._detach(transport)
        transport._server = None
    transport._called_connection_lost = True
    return True


def _reset_handler(previous):
    def handle(loop, context):
        if _finish_reset_close(context):
            return
        if previous is None:
            loop.default_exception_handler(context)
        else:
            previous(loop, context)
    return handle


async def serve(manager, port, *, initial_core=None, on_ready=None):
    runner = web.AppRunner(create_workspace_app(manager), access_log=None)
    await runner.setup()
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    handler = _reset_handler(previous)
    if sys.platform == 'win32':
        loop.set_exception_handler(handler)
    try:
        manager.management_port = port
        await web.TCPSite(runner, '127.0.0.1', port).start()
        if on_ready is not None:
            on_ready(port)
        if initial_core is not None:
            await manager.start(initial_core)
        await manager.shutdown.wait()
    finally:
        try:
            await runner.cleanup()
        finally:
            if loop.get_exception_handler() is handler:
                loop.set_exception_handler(previous)
