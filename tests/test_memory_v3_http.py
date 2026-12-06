from test_http import client
from test_m2_http import context


async def test_v3_http_tenant_owner_compose_and_preview_boundaries(client,app):
    ctx=await context(client)
    for invalid in [
        {'layer':'world','tenant_id':'foreign'},
        {'layer':'world','owner_key':'forged'},
        {'layer':'world','pinned':'false'},
        {'layer':'persona_session','persona_id':'mashiro',**ctx,'person_id':'web:somebody-else'},
        {'layer':'persona_session','persona_id':'mashiro',**ctx,'audience':'group'},
    ]:
        assert (await client.post('/api/v1/memory',json={'content':'safe',**invalid})).status==400
    response=await client.post('/api/v1/memory/compose',json={'layer':'world','description':'setting'})
    assert response.status==400 and '真实模型' in (await response.json())['error']
    doc={'schema_version':1,'items':[{'layer':'world','content':'new world'}]}
    p=await (await client.post('/api/v1/memory/import/preview',json=doc)).json()
    assert await (await client.get('/api/v1/memory')).json()==[]
    assert (await client.post('/api/v1/memory/import',json={'token':p['token'],'hash':'wrong'})).status==409
    assert (await client.post('/api/v1/memory/import',json={'token':p['token'],'hash':p['hash']})).status==200
    counts=await (await client.get('/api/v1/memory/summary')).json()
    assert counts['layers']['world']==1
    assert len(await (await client.get('/api/v1/memory?layer=world&limit=1&offset=0')).json())==1
    assert (await client.get('/api/v1/memory?limit=-1')).status==400
    assert (await client.get('/static/memory.js')).status==200
    assert (await client.get('/api/v1/memory/legacy')).status==200


async def test_provider_conversation_delete_queues_session_cleanup(client,app):
    from core.contracts import plain
    from urllib.parse import quote
    ctx=await context(client)
    await app.worker.stop()
    values=plain(app.config.snapshot().values)
    values['plugins']['example.memory']={'enabled':True,'config':{}}
    values['memory'].update(backend='provider',provider='example')
    app.update_config(values)
    for item in [
        {'layer':'world','content':'retain world'},
        {'layer':'persona_session','persona_id':'mashiro',**ctx,'content':'delete session'},
    ]:
        assert (await client.post('/api/v1/memory',json=item)).status==201
    while await app.worker.tick():pass
    assert len(await app.memory.listing(app.management.settings()))==2
    assert (await client.delete('/api/v1/conversations/'+quote(ctx['conversation_key'],safe=''),json={})).status==200
    while await app.worker.tick():pass
    assert [i.content for i in await app.memory.listing(app.management.settings())]==['retain world']
