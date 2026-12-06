"""Four-layer memory acceptance: exercise storage, runtime prompts, management and HTTP."""
from dataclasses import replace
import json
import sqlite3
import time
import uuid
import pytest
from jsonschema import ValidationError
from core.contracts import *
from core.services.storage import SQLiteStore
from core.services.management import PreviewConflict
from core.sdk import Hook
from conftest import raw


def context(app, cid='room', kind='private', actor='alice', persona='mashiro'):
    conv=ConversationKey('default','cli',kind,kind+':'+cid)
    app.store.create_conversation(conv,cid)
    ctx=app.management.context(conv.key,actor)
    ctx.persona=app.personas.resolve(persona)
    return ctx


async def add(app, layer, content=None, **owners):
    return (await app.management.save_memory({'layer':layer,'content':content or uuid.uuid4().hex,**owners}))['item']


async def texts(app, ctx):
        ctx.config=app.config.snapshot()
        return {h.item.content for h in await app.memory.retrieve(ctx,'tea')}


async def test_four_layers_visibility_across_personas_chats_speakers_and_tenants(app):
    a=context(app);other_chat=context(app,'other');b=context(app,actor='bob');group=context(app,'g','group')
    other_persona=context(app,persona='tomori');group_b=context(app,'g','group','bob')
    await add(app,'world','world')
    await add(app,'persona','self',persona_id='mashiro')
    await add(app,'persona_person','private person',persona_id='mashiro',person_id='cli:alice',audience='private')
    await add(app,'persona_person','shareable person',persona_id='mashiro',person_id='cli:alice',audience='shareable')
    await add(app,'persona_session','private session',persona_id='mashiro',conversation_key=a.conversation.key,actor_id='alice')
    await add(app,'persona_session','group private',persona_id='mashiro',conversation_key=group.conversation.key,actor_id='alice')
    await add(app,'persona_session','group shared',persona_id='mashiro',conversation_key=group.conversation.key,audience='group')
    assert await texts(app,a)=={'world','self','private person','shareable person','private session'}
    assert await texts(app,other_chat)=={'world','self','private person','shareable person'}
    assert await texts(app,b)=={'world','self'}
    assert await texts(app,group)=={'world','self','shareable person','group private','group shared'}
    assert await texts(app,group_b)=={'world','self','group shared'}
    assert await texts(app,other_persona)=={'world'}
    # Provider/local defensive visibility also rejects otherwise matching foreign-tenant data.
    foreign=replace(app.store.memory_get((await add(app,'world','foreign seed'))['id']),id='foreign',tenant_id='foreign',content='foreign secret')
    app.store.commit_job('foreign',[{'op':'memory.upsert','item':plain(foreign)}])
    assert 'foreign secret' not in await texts(app,a)
    assert all(i['tenant_id']=='default' for i in await app.management.list_memory())
    assert await app.management._get('foreign') is None
    app.config.values['memory']['persona_person_enabled']=False
    assert not {'private person','shareable person'} & await texts(app,a)


@pytest.mark.parametrize('mode',['separate','hybrid','same'])
async def test_stable_person_key_ignores_legacy_link_mode(app,mode):
    app.config.values['identity']['link_mode']=mode
    a=context(app);b=context(app,'other')
    assert a.state['memory_person_id']==b.state['memory_person_id']=='cli:alice'
    await add(app,'persona_person','cross-chat tea',persona_id='mashiro',person_id='cli:alice')
    assert await texts(app,a)==await texts(app,b)=={'cross-chat tea'}
    app.store.identity_link(a.actor,'linked-person')
    linked=context(app,'linked')
    assert linked.state['memory_person_id']=='linked-person'


async def test_runtime_group_private_memory_and_persona_switch(app):
    ctx=context(app,'live','group')
    await add(app,'world','stable world')
    await add(app,'persona_session','alice private session',persona_id='mashiro',conversation_key=ctx.conversation.key,actor_id='alice')
    await add(app,'persona_person','alice long term',persona_id='mashiro',person_id='cli:alice',audience='shareable')
    captured=[]
    async def llm(packet,frame):
        captured.append(plain(packet))
        return LLMResponse('ok')
    app.plugins.hooks=(Hook('capture','llm.invoke','replace',llm),)
    first=await app.kernel.handle(raw('!hello',cid='live',kind='group'))
    assert first.outcome=='ok'
    user=captured[-1]['messages'][-1]['content']
    assert 'alice private session' in user and 'alice long term' in user and 'stable world' in user
    await app.kernel.handle(raw('!hello',cid='live',kind='group',uid='bob'))
    assert 'alice private session' not in captured[-1]['messages'][-1]['content']
    assert 'alice long term' not in captured[-1]['messages'][-1]['content']
    app.store.bind('conversation',ctx.conversation.key,app.personas.resolve('tomori'))
    await app.kernel.handle(raw('!hello',cid='live',kind='group'))
    user=captured[-1]['messages'][-1]['content']
    # History legitimately retains delivered group messages, but no memory text was ever an utterance.
    assert 'stable world' in user and 'alice private session' not in user
    assert 'alice private session' not in json.dumps(app.store.trace(first.turn_id),ensure_ascii=False)


async def test_layer_quota_dedupe_and_world_prompt_priority(app):
    ctx=context(app)
    app.config.values['memory']['layer_limits'].update(world=1,persona=1,persona_person=1,persona_session=1)
    await add(app,'world','tea world')
    await add(app,'persona','tea world',persona_id='mashiro')
    await add(app,'persona','unique persona tea',persona_id='mashiro')
    for i in range(4):
        await add(app,'persona_session','session tea '+str(i),persona_id='mashiro',conversation_key=ctx.conversation.key,actor_id='alice')
    ctx.config=app.config.snapshot()
    hits=await app.memory.retrieve(ctx,'tea')
    assert [h.item.layer for h in hits]==['world','persona','persona_session']
    assert len({h.item.content for h in hits})==3
    app.config.values['memory']['total_top_k']=2
    ctx.config=app.config.snapshot()
    assert [h.item.layer for h in await app.memory.retrieve(ctx,'tea')]==['world','persona']
    app.config.values['budget']['dynamic']=30
    app.config.values['memory']['total_top_k']=12
    captured=[]
    async def capture(packet,frame):captured.append(packet);return LLMResponse('ok')
    app.plugins.hooks=(Hook('capture','llm.invoke','replace',capture),)
    result=await app.kernel.handle(raw('hello',cid='room'))
    assert result.outcome=='ok'
    assert 'tea world' in captured[-1].messages[-1]['content']
    assert 'session tea' not in captured[-1].messages[-1]['content']
    assert any(e['event']=='memory.retrieve' for e in app.store.trace(result.turn_id))


@pytest.mark.parametrize('changes',[
    {'layer':'world','persona_id':'mashiro'}, {'layer':'persona','persona_id':'missing'},
    {'layer':'persona','persona_id':'mashiro','audience':'private'},
    {'layer':'persona_person','persona_id':'mashiro','person_id':'cli:alice','audience':'group'},
    {'layer':'world','pinned':'false'}, {'layer':'world','confidence':True},
    {'layer':'world','content':'a'*501}, {'layer':'world','tenant_id':'foreign'},
    {'layer':'world','owner_key':'forged'}, {'layer':'world','confidence':float('nan')},
])
async def test_strict_admin_validation(app,changes):
    with pytest.raises((ValueError,TypeError,ValidationError)):
        await app.management.save_memory({'content':'valid',**changes})
    assert app.store.memory_list()==[]


async def test_session_owner_and_origin_validation(app):
    ctx=context(app);group=context(app,'g','group')
    for fields in [
        {'conversation_key':ctx.conversation.key,'audience':'group'},
        {'conversation_key':ctx.conversation.key,'audience':'shareable','actor_id':'alice'},
        {'conversation_key':group.conversation.key,'audience':'group','actor_id':'alice'},
        {'conversation_key':ctx.conversation.key,'actor_id':'alice','person_id':'cli:bob'},
        {'conversation_key':ctx.conversation.key,'actor_id':'alice','origin_conversation':'missing'},
        {'conversation_key':replace(ctx.conversation,tenant_id='foreign').key,'actor_id':'alice'},
    ]:
        with pytest.raises((ValueError,TypeError,ValidationError)):
            await add(app,'persona_session','invalid',persona_id='mashiro',**fields)
    assert app.store.memory_list()==[]


async def test_import_four_layers_roundtrip_conflicts_and_generation(app):
    ctx=context(app)
    document={'schema_version':1,'items':[
        {'layer':'world','content':'world'},
        {'layer':'persona','persona_id':'mashiro','content':'persona'},
        {'layer':'persona_person','persona_id':'mashiro','person_id':'cli:alice','audience':'shareable','content':'person'},
        {'layer':'persona_session','persona_id':'mashiro','conversation_key':ctx.conversation.key,'actor_id':'alice','content':'session'},
    ]}
    preview=await app.management.import_preview(document)
    assert app.store.memory_list()==[] and preview['groups']==dict.fromkeys(('world','persona','persona_person','persona_session'),1)
    result=await app.management.import_execute(preview['token'],preview['hash'])
    assert result['count']==4
    with pytest.raises(PreviewConflict):await app.management.import_execute(preview['token'],preview['hash'])
    exported=await app.management.export_document()
    assert exported['schema_version']==1 and len(exported['items'])==4
    for policy in ('skip','replace','supersede'):
        p=await app.management.import_preview(exported)
        assert p['duplicates']==4
        r=await app.management.import_execute(p['token'],p['hash'],policy)
        assert r['count']==(0 if policy=='skip' else 4)
    assert len(await texts(app,ctx))==4
    assert len(app.store.memory_list())==8  # superseded predecessors remain for audit
    p=await app.management.import_preview(document)
    app.update_config(plain(app.config.snapshot().values))
    with pytest.raises(PreviewConflict):await app.management.import_execute(p['token'],p['hash'])


async def test_supersedes_owner_and_capacity_atomicity(app):
    a=await add(app,'world','old',pinned=True)
    with pytest.raises(ValueError):await add(app,'persona','new',persona_id='mashiro',supersedes=a['id'])
    app.config.values['memory']['max_items']=1
    with pytest.raises(ValueError):await add(app,'world','second',pinned=True)
    assert [i.id for i in app.store.memory_list()]==[a['id']]
    with pytest.raises(ValueError):await app.management.save_memory({'layer':'persona'},a['id'])


async def test_compose_is_draft_and_source_is_preserved(app):
    with pytest.raises(ValueError,match='真实模型'):await app.management.compose('world','','description')
    app.config.values['llm']['providers']=[{'id':'test'}]
    async def generate(kind,data,ctx):return {'items':[{'kind':'note','content':'explicit setting','confidence':.9,'pinned':False}]}
    app.aux.run=generate
    result=await app.management.compose('persona','mashiro','explicit setting')
    assert app.store.memory_list()==[]
    document={'schema_version':1,'items':[{'layer':result['layer'],'persona_id':result['persona_id'],**i} for i in result['items']]}
    p=await app.management.import_preview(document,'compose')
    await app.management.import_execute(p['token'],p['hash'])
    assert app.store.memory_list()[0].source=='compose'
    assert app.store.memory_list()[0].evidence==('admin.compose',)
    for bad in [dict(content='a'*501,kind='note'),dict(content='x',kind='note',pinned='false'),dict(content='x',kind='note',layer='world')]:
        async def invalid(kind,data,ctx):return {'items':[bad]}
        app.aux.run=invalid
        with pytest.raises(ValueError):await app.management.compose('world','','setting')


async def test_extract_only_session_overrides_model_owners_and_cutoff(app):
    first=await app.kernel.handle(raw('tea'))
    ctx=app.management.context(conversation_of(raw()).key,'alice')
    payload=app.management.payload(ctx)
    evidence=next(m['id'] for m in app.store.messages(ctx.conversation.key) if m['role']=='user')
    facts={'facts':[{'kind':'preference','content':'tea preference','confidence':1,'audience':'group',
                     'layer':'world','persona_id':'tomori','person_id':'cli:bob','actor_id':'bob','evidence':[evidence]}]}
    items=app.memory.parse_facts(facts,payload,app.config.values)
    assert len(items)==1
    item=items[0]
    assert (item.layer,item.persona_id,item.actor_id,item.person_id,item.audience)==('persona_session','mashiro','alice','cli:alice','private')
    payload['source_turn']='deleted-source'
    assert app.memory.parse_facts(facts,payload,app.config.values)==[]
    captured=[]
    async def aux(kind,data,ctx):captured.extend(data);return {'facts':[]}
    app.aux.run=aux
    await app.worker.process('extract',payload,ctx)
    assert captured==[]


async def test_delete_conversation_preserves_other_layers(app):
    ctx=context(app);other=context(app,'other')
    await add(app,'world','world')
    await add(app,'persona','persona',persona_id='mashiro')
    await add(app,'persona_person','person',persona_id='mashiro',person_id='cli:alice',origin_conversation=ctx.conversation.key)
    await add(app,'persona_session','session',persona_id='mashiro',conversation_key=ctx.conversation.key,actor_id='alice')
    await add(app,'persona_session','other session',persona_id='mashiro',conversation_key=other.conversation.key,actor_id='alice')
    app.store.delete_conversation(ctx.conversation)
    assert {i.content for i in app.store.memory_list()}=={'world','persona','person','other session'}
    view=next(i for i in await app.management.list_memory() if i['layer']=='persona_person')
    assert view['origin_conversation_missing']


def test_real_v2_upgrade_backup_and_legacy_quarantine(tmp_path):
    path=tmp_path/'v2.sqlite3'
    db=sqlite3.connect(path)
    db.executescript('CREATE TABLE memories(id TEXT PRIMARY KEY,scope TEXT,scope_key TEXT,content_hash TEXT,payload TEXT); PRAGMA user_version=2;')
    legacy={'id':'old','scope':'tenant','scope_key':'default','content':'legacy world','kind':'note','confidence':1,'origin_conversation':''}
    db.execute('INSERT INTO memories VALUES(?,?,?,?,?)',('old','tenant','default','hash',json.dumps(legacy)));db.commit();db.close()
    store=SQLiteStore(path)
    try:
        assert store.db.execute('PRAGMA user_version').fetchone()[0]==3
        assert store.memory_list()==[]
        assert json.loads(store.db.execute('SELECT payload FROM memories_legacy').fetchone()[0])==legacy
        backups=list(tmp_path.glob('*.pre-memory-v3-*.bak'));assert len(backups)==1
        backup=sqlite3.connect(backups[0]);assert backup.execute('PRAGMA user_version').fetchone()[0]==2
        assert backup.execute('SELECT id FROM memories').fetchone()[0]=='old';backup.close()
    finally:store.close()
    reopened=SQLiteStore(path);reopened.close()
    assert len(list(tmp_path.glob('*.pre-memory-v3-*.bak')))==1


async def test_legacy_preview_requires_explicit_assignment(app):
    legacy={'id':'old','scope':'tenant','scope_key':'default','content':'old setting','kind':'note','confidence':1}
    app.store.db.execute('INSERT INTO memories_legacy VALUES(?,?,?,?,?)',('old','tenant','default','h',json.dumps(legacy)))
    assert len(app.management.legacy_list())==1
    assert await texts(app,context(app))==set()
    p=await app.management.legacy_preview({'assignments':[{'legacy_id':'old','layer':'world'}]})
    assert app.store.memory_list()==[]
    await app.management.import_execute(p['token'],p['hash'])
    assert await texts(app,context(app))=={'old setting'}
    assert app.store.db.execute('SELECT count(*) FROM memories_legacy').fetchone()[0]==1
