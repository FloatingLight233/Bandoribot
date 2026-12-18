import json
import time
import uuid
from aiohttp import web
from core.contracts import *
from core.services.relationship import EMOTIONS


def add_routes(app,runtime):
    management=runtime.management;store=runtime.store
    def response(value,status=200):return web.json_response(plain(value),status=status)
    def ctx(request,body=None):
        value=body or request.query
        return management.context(value['conversation_key'],value.get('actor_id','local'))

    async def memory(request):
        if request.method == 'GET':
            filters = {key: request.query.get(key) for key in
                       ('layer', 'persona_id', 'person_id', 'conversation_key', 'actor_id', 'q', 'limit', 'offset')}
            return response(await management.list_memory(filters))
        return response(await management.save_memory(await request.json()), 201)

    async def memory_item(request):
        from core.services.management import MemoryConflict
        try:
            if request.method == 'DELETE':
                body = await request.json() if request.can_read_body else {}
                expected = body.get('revision') if isinstance(body, dict) else None
                await management.delete_memory(request.match_info['mid'], expected_revision=expected)
                return response({'ok': True})
            return response(await management.save_memory(await request.json(), request.match_info['mid']))
        except MemoryConflict as exc:
            return response({'error': exc.public_message, 'code': 'memory_revision_conflict'}, 409)

    async def memory_summary(request):
        return response(await management.summary())

    async def memory_preview(request):
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError('Invalid preview')
        context = ctx(request, body)
        if body.get('persona_id'):
            context.persona = runtime.personas.resolve(body['persona_id'])
        if body.get('person_id') and body['person_id'] != context.state['memory_person_id']:
            raise ValueError('person_id does not match actor')
        if not isinstance(body.get('text', ''), str):
            raise ValueError('Invalid preview text')
        hits = await runtime.memory.retrieve(context, body.get('text', ''))
        if body.get('layer'):
            from core.services.memory_validation import LAYERS
            if body['layer'] not in LAYERS:
                raise ValueError('Invalid layer')
            hits = [h for h in hits if h.item.layer == body['layer']]
        return response(hits)

    async def memory_compose(request):
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError('Invalid compose request')
        if not runtime.config.values['llm']['providers']:
            return response({'error': '需要配置真实模型提供商'}, 400)
        return response(await management.compose(body.get('layer'), body.get('persona_id', ''), body.get('description', '')))

    async def memory_import_preview(request):
        body = await request.json()
        document = body.get('document', body) if isinstance(body, dict) else body
        return response(await management.import_preview(document, body.get('source', 'import') if isinstance(body, dict) else 'import'))

    async def memory_import(request):
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError('Invalid import request')
        from core.services.management import PreviewConflict
        try:
            return response(await management.import_execute(body.get('token'), body.get('hash'), body.get('on_conflict', 'skip')))
        except PreviewConflict:
            return response({'error': '预览已失效，请重新预览'}, 409)

    async def memory_export(request):
        filters = {key: request.query.get(key) for key in
                   ('layer', 'persona_id', 'person_id', 'conversation_key', 'actor_id', 'q', 'limit', 'offset')}
        return response(await management.export_document(filters))

    async def memory_legacy(request):
        return response(management.legacy_list())

    async def memory_legacy_preview(request):
        return response(await management.legacy_preview(await request.json()))

    async def memory_promote(request):
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError('Invalid promotion')
        return response(await management.promote(request.match_info['mid'], body.get('target_layer'), body.get('confirm')))

    async def identity(request):
        if request.method=='GET':
            context=ctx(request)
            return response({'actor':context.actor,'person':context.person,'mode':context.state['link_mode'],'shared_key':context.state['shared_key'],'memory_person_id':context.state['memory_person_id'],'user_enabled':runtime.config.values['memory']['user_enabled']})
        body=await request.json();context=ctx(request,body);scope=body.get('scope','conversation')
        if body['mode'] not in ('same', 'reset'):
            raise ValueError('V2 uses stable users across conversations')
        store.identity_override(scope,context.conversation.key if scope=='conversation' else context.state['shared_key'],body['mode'])
        return response({'ok':True})
    async def links(request):
        if request.method=='GET':return response([dict(r) for r in store.db.execute(f'SELECT * FROM {store._table("account_links")} WHERE tenant=?', (management.tenant_id,))])
        body=await request.json()
        if body.get('confirmed') is not True:raise ValueError('Account ownership must be confirmed by administrator')
        if body.get('tenant_id', 'default') != management.tenant_id:raise ValueError('Unknown tenant')
        actor=ActorKey(management.tenant_id,body['channel'],body['user_id'])
        store.identity_link(actor,body['person_id']);return response({'ok':True})
    async def relationships(request):
        if request.method=='GET':return response(runtime.relationships.current(ctx(request)))
        body=await request.json();context=ctx(request,body)
        values={k:body[k] for k in ('affection','trust','familiarity')}
        if any(type(v) is not int or not 0<=v<=100 for v in values.values()):raise ValueError('Relation out of range')
        config=context.config.values['relationship']
        if config['enforce_floor']:
            for key in values:values[key]=max(values[key],100 if config['preset']=='lover' else config['floors'][key])
        effects=[{'op':'relation','key':runtime.relationships.key(context),'value':values}]
        if 'mood' in body:
            if body['mood'] and body['mood'] not in EMOTIONS:raise ValueError('Unknown mood')
            intensity=body.get('mood_intensity',60)
            if type(intensity) is not int or not 0<=intensity<=100:raise ValueError('Invalid mood intensity')
            effects.append({'op':'mood','key':context.conversation.key,'value':{'emotion':body['mood'],'intensity':intensity}})
        store.commit_job('relation-admin:'+uuid.uuid4().hex,effects)
        return response({'ok':True})
    async def summaries(request):
        context=ctx(request) if request.method=='GET' else ctx(request,await request.json())
        if request.method=='GET':
            return response({'summary':store.read_json('summaries','conversation_key',context.conversation.key,{}),
                             'cold_history':store.messages(context.conversation.key),
                             'tool_groups':[{'turn_id':r['turn_id'],'messages':json.loads(r['payload'])} for r in store.db.execute('SELECT * FROM tool_history WHERE conversation_key=?',(context.conversation.key,))]})
        with store.transaction():jid=store.enqueue('compress',{**management.payload(context),'force':True})
        return response({'job_id':jid},202)
    async def extract(request):
        context=ctx(request,await request.json())
        with store.transaction():jid=store.enqueue('extract',management.payload(context))
        return response({'job_id':jid},202)
    async def proactive(request):
        if request.method=='GET':return response([{'conversation_key':r['conversation_key'],**json.loads(r['payload'])} for r in store.db.execute('SELECT * FROM proactive')])
        raise ValueError('旧会话级主动设置已移除，请在核心主动回复页面配置')

    async def tools(request):
        context=ctx(request)
        return response([spec for spec,fn in runtime.tools.entries(context).values()])
    async def mcp(request):
        if request.method=='POST':await runtime.mcp.refresh(runtime.config.values['mcp']['servers'],force=True)
        return response(runtime.mcp.status())
    async def approvals(request):
        return response([{**dict(r),'args':json.loads(r['args'])} for r in store.db.execute('SELECT * FROM approvals ORDER BY created_at DESC LIMIT 100')])
    async def approval(request):
        body=await request.json()
        if type(body.get('approved')) is not bool:raise ValueError('Invalid approval')
        runtime.approvals.resolve(request.match_info['aid'],body['approved']);return response({'ok':True})
    async def jobs(request):return response(store.jobs())
    async def job_trace(request):
        row = store.job_trace(request.match_info['jid'])
        if row is None:
            return response({'error': '后台任务不存在'}, 404)
        # The trace is stored as JSON already. Avoid re-encoding megabytes of text.
        return web.Response(text=row['trace'] or '[]', content_type='application/json')
    async def retry_job(request):
        jid=request.match_info['jid']
        store.retry_job(jid)
        return response({'ok':True})
    async def conversations(request):return response([r for r in store.conversations() if json.loads(r['key'])[0] == management.tenant_id])
    async def backends(request):
        return response([{'id':'builtin','label':'内置 SQLite'}]+[{'id':'provider:'+name[7:],'label':name} for name in runtime.plugins.capabilities if name.startswith('memory:')])
    async def audit(request):
        return response([{**dict(r),'detail':json.loads(r['detail'])} for r in store.db.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 200')])

    definitions=[('GET','/memory',memory),('POST','/memory',memory),('PUT','/memory/{mid}',memory_item),('DELETE','/memory/{mid}',memory_item),
      ('GET','/memory/legacy',memory_legacy),('POST','/memory/legacy/preview',memory_legacy_preview),
       ('POST','/memory/{mid}/promote',memory_promote),('GET','/memory/summary',memory_summary),('POST','/memory/preview',memory_preview),
      ('POST','/memory/compose',memory_compose),
      ('POST','/memory/import/preview',memory_import_preview),('POST','/memory/import',memory_import),
      ('GET','/memory/export',memory_export),('GET','/memory-export',memory_export),('POST','/memory-extract',extract),
      ('GET','/identity',identity),('PUT','/identity',identity),('GET','/account-links',links),('POST','/account-links',links),
      ('GET','/relationships',relationships),('PUT','/relationships',relationships),('GET','/summaries',summaries),('POST','/summaries',summaries),
      ('GET','/proactive',proactive),('PUT','/proactive',proactive),('GET','/tools',tools),('GET','/mcp',mcp),('POST','/mcp',mcp),
      ('GET','/jobs/{jid}/trace',job_trace),
      ('GET','/approvals',approvals),('POST','/approvals/{aid}',approval),('GET','/jobs',jobs),('POST','/jobs/{jid}/retry',retry_job),('GET','/admin/conversations',conversations),('GET','/memory-backends',backends),('GET','/audit',audit)]
    for method,path,handler in definitions:app.router.add_route(method,'/api/v1'+path,handler)
