"""Local administrator API for every registered tool task, not only timed tasks."""
import uuid
from aiohttp import web
from core.contracts import ConversationKey, plain, digest
from core.services.tasks import TaskConflict, encode


def add_routes(app, runtime):
    service = runtime.tasks

    async def listing(request):
        items = service.listing(service.admin())
        for field in ('source_tool', 'state', 'task_type'):
            if request.query.get(field): items = [i for i in items if i[field] == request.query[field]]
        return web.json_response(items)

    async def detail(request):
        return web.json_response(service.get(request.match_info['tid'], service.admin()))

    async def create(request):
        body = await request.json()
        operation_id = body.get('operation_id') or uuid.uuid4().hex
        cache_key = digest(['local-task-create', operation_id])
        request_hash = digest(body)
        def cached():
            row = runtime.store.db.execute('SELECT * FROM task_http_requests WHERE id=?',(cache_key,)).fetchone()
            if row:
                if row['request_hash'] != request_hash:
                    raise TaskConflict('同一操作 ID 的内容不一致')
                import json
                return json.loads(row['result'])
        old = cached()
        if old is not None: return web.json_response(old, status=201)
        ctx = runtime.management.context(body['conversation'])
        ctx.state['source'] = 'user'
        ctx.state['task_local_admin'] = True
        if 'plan' in body: plan = body['plan']
        else:
            parsed = await service.parse(body['description'], ctx)
            runtime.store.audit('task.parse', {'trace_id': ctx.turn_id, 'trace': ctx.trace})
            if parsed.get('clarification'): return web.json_response({**parsed, 'error': parsed['clarification']}, status=422)
            plan = parsed['plan']
        service.prepare(ctx, 'create', plan=plan, operation_id=operation_id)
        intent = ctx.state['task_intents'][-1]
        intent['who'] = service.admin()
        with runtime.store.transaction():
            item = cached()
            if item is None:
                item = service.apply(intent)
                runtime.store.db.execute('INSERT INTO task_http_requests VALUES(?,?,?)', (cache_key,request_hash,encode(item)))
        return web.json_response(item, status=201)

    async def control(request):
        body = await request.json()
        try:
            task_id = request.match_info['tid']
            item = service.get(task_id, service.admin(), detail=False)
            ctx = runtime.management.context(ConversationKey(**item['target']).key)
            result = service.manage(task_id, body['operation'], service.admin(),
                operation_id=body['operation_id'], expected_version=body['expected_version'], plan=body.get('plan'), ctx=ctx)
            return web.json_response(result)
        except TaskConflict as exc: return web.json_response({'error': exc.public_message}, status=409)

    async def settings(request):
        if request.method == 'GET': return web.json_response(plain(service.settings))
        body = await request.json()
        values = plain(runtime.config.values); values['tasks'] = body
        runtime.update_config(values, expected_revision=request.headers.get('X-Config-Revision'))
        return web.json_response(plain(service.settings))

    app.router.add_get('/api/v1/tasks', listing)
    app.router.add_post('/api/v1/tasks', create)
    app.router.add_get('/api/v1/task-settings', settings)
    app.router.add_put('/api/v1/task-settings', settings)
    app.router.add_get('/api/v1/tasks/{tid}', detail)
    app.router.add_post('/api/v1/tasks/{tid}', control)
