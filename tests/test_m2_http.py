import asyncio
import json
import pytest
from test_http import client


async def context(client):
    created=await (await client.post('/api/v1/conversations',json={'title':'M2 test'})).json()
    return {'conversation_key':created['key'],'actor_id':'local'}


async def test_memory_crud_preview_import_export_and_audit(client):
    ctx=await context(client)
    r=await client.post('/api/v1/memory',json={**ctx,'layer':'persona_session','persona_id':'mashiro','content':'喜欢绿茶','kind':'preference'})
    assert r.status==201
    item=(await r.json())['item']
    preview=await (await client.post('/api/v1/memory/preview',json={**ctx,'text':'绿茶'})).json()
    assert preview[0]['item']['content']=='喜欢绿茶'
    assert (await client.put('/api/v1/memory/'+item['id'],json={'content':'喜欢红茶','pinned':True})).status==200
    exported=await (await client.get('/api/v1/memory-export')).json()
    assert exported['items'][0]['pinned']
    p=await (await client.post('/api/v1/memory/import/preview',json=exported)).json()
    assert p['count']==1
    assert (await client.post('/api/v1/memory/import',json={'token':p['token'],'hash':p['hash']})).status==200
    assert (await client.post('/api/v1/memory/import',json={'token':p['token'],'hash':p['hash']})).status==409
    assert (await client.delete('/api/v1/memory/'+item['id'],json={})).status==200
    assert await (await client.get('/api/v1/memory')).json()==[]
    assert any(row['action']=='memory.import' for row in await (await client.get('/api/v1/audit')).json())


async def test_identity_relationship_and_proactive_management(client):
    ctx=await context(client)
    assert (await client.put('/api/v1/identity',json={**ctx,'scope':'conversation','mode':'hybrid'})).status==200
    current=await (await client.get('/api/v1/identity',params=ctx)).json()
    assert current['mode']=='hybrid'
    assert (await client.post('/api/v1/account-links',json={'channel':'web','user_id':'local','person_id':'same','confirmed':False})).status==400
    assert (await client.post('/api/v1/account-links',json={'channel':'web','user_id':'local','person_id':'same','confirmed':True})).status==200
    assert (await client.put('/api/v1/relationships',json={**ctx,'affection':50,'trust':30,'familiarity':20,'mood':'happy','mood_intensity':60})).status==200
    relation=await (await client.get('/api/v1/relationships',params=ctx)).json()
    assert relation['affection']==50 and relation['mood']=='happy'
    assert (await client.put('/api/v1/proactive',json={**ctx,'enabled':True,'idle_seconds':600,'times':['12:30']})).status==200
    states=await (await client.get('/api/v1/proactive')).json()
    assert states[0]['enabled'] and states[0]['times']==['12:30']
    assert (await client.put('/api/v1/proactive',json={**ctx,'enabled':True,'times':['99:99']})).status==400


async def test_tools_tasks_summaries_and_mcp_endpoints(client):
    ctx=await context(client)
    tools=await (await client.get('/api/v1/tools',params=ctx)).json()
    assert {t['name'] for t in tools}>={'calculate','memory_search'}
    assert (await client.get('/api/v1/mcp')).status==200
    assert (await client.post('/api/v1/mcp',json={})).status==200
    assert (await client.get('/api/v1/approvals')).status==200
    assert (await client.get('/api/v1/memory-backends')).status==200
    assert (await client.get('/api/v1/admin/conversations')).status==200
    assert (await client.post('/api/v1/memory-extract',json=ctx)).status==202
    assert (await client.post('/api/v1/summaries',json=ctx)).status==202
    assert (await client.get('/api/v1/summaries',params=ctx)).status==200
    assert len(await (await client.get('/api/v1/jobs')).json())>=2
    page=await (await client.get('/')).text()
    assert '/static/app.js' in page and '/static/m2.js' not in page
    merged=await client.get('/static/app.js')
    assert merged.status==200 and 'views.identity=' in await merged.text()


async def test_settings_invalid_backend_does_not_replace_current(client,app):
    values=(await (await client.get('/api/v1/config')).json())['values']
    values['memory'].update(backend='provider',provider='missing')
    assert (await client.put('/api/v1/config',json=values)).status==400
    assert app.config.values['memory']['backend']=='builtin'


async def test_http_approval_resumes_only_matching_call(client,app):
    from core.contracts import ToolSpec,LLMResponse
    from test_m2_agent import Sequence,response_call,endpoint
    endpoint(app);executed=[]
    async def tool(args):executed.append(args);return 'done'
    app.plugins.capabilities['tool:approval_demo']=lambda:(ToolSpec('approval_demo','test',{'type':'object'}),tool)
    app.defaults.router.real=Sequence([response_call('approval_demo',{}),LLMResponse('approved')])
    ctx=await context(client)
    tid=(await (await client.post('/api/v1/turns',json={**ctx,'text':'approve'})).json())['turn_id']
    for _ in range(100):
        approvals=await (await client.get('/api/v1/approvals')).json()
        if approvals:break
        await asyncio.sleep(.005)
    assert approvals[0]['turn_id']==tid and not executed
    aid=approvals[0]['id']
    assert (await client.post('/api/v1/approvals/'+aid,json={'approved':True})).status==200
    assert (await client.post('/api/v1/approvals/'+aid,json={'approved':True})).status==400
    for _ in range(100):
        result=await (await client.get('/api/v1/turns/'+tid)).json()
        if result['outcome']!='running':break
        await asyncio.sleep(.005)
    assert result['outcome']=='ok' and executed==[{}]
