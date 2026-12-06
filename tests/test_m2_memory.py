import asyncio
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import time
import uuid
import pytest
from core.contracts import *
from core.services.memory import _visible
from types import SimpleNamespace
from core.services.storage import SQLiteStore
from core.services.relationship import EMOTIONS, infer_emotion
from core.sdk import Hook
from conftest import raw


@pytest.mark.parametrize('mode',['separate','hybrid','same'])
def test_identity_modes_and_tenant_isolation(app,mode):
    config=plain(app.config.snapshot().values);config['identity']['link_mode']=mode
    a=ActorKey('default','web','alice')
    conv1=ConversationKey('default','web','private','private:a');conv2=replace(conv1,conversation_id='private:b')
    p1,_,_=app.identity.resolve(conv1,a,config);p2,_,_=app.identity.resolve(conv2,a,config)
    assert (p1==p2)==(mode!='separate')
    other,_,_=app.identity.resolve(replace(conv1,tenant_id='other'),replace(a,tenant_id='other'),config)
    assert other!=p1


@pytest.mark.parametrize('mode',['separate','hybrid','same'])
@pytest.mark.parametrize('audience',['private','shareable'])
def test_visibility_matrix(app,mode,audience):
    conv=conversation_of(raw(kind='group'));actor=ActorKey('default','cli','alice')
    ctx=SimpleNamespace(config=app.config.snapshot(),conversation=conv,actor=actor,persona=SimpleNamespace(id='mashiro'),state={'memory_person_id':'cli:alice','link_mode':mode})
    item=MemoryItem('one','default','persona_person',persona_id='mashiro',person_id='cli:alice',audience=audience,content='fact',evidence=('admin.manual',))
    assert _visible(item,ctx)==(audience=='shareable')
    ctx.actor=replace(actor,platform_user_id='bob');ctx.state['memory_person_id']='cli:bob'
    assert not _visible(item,ctx)
    ctx.actor=actor;ctx.state['memory_person_id']='cli:alice';ctx.conversation=replace(conv,conversation_type='private')
    assert _visible(item,ctx)
    assert not _visible(replace(item,tenant_id='other'),ctx)


async def test_memory_crud_evidence_retrieval_and_supersedes(app):
    await app.kernel.handle(raw())
    context=app.management.context(conversation_of(raw()).key,'alice')
    first=(await app.management.save_memory({'layer':'persona_session','persona_id':context.persona.id,'conversation_key':context.conversation.key,'actor_id':'alice','content':'我喜欢红茶','kind':'preference'}))['item']
    hits=await app.memory.retrieve(context,'红茶')
    assert hits and hits[0].item.content=='我喜欢红茶'
    updated=replace(app.store.memory_get(first['id']),id='second',content='我喜欢绿茶',supersedes=first['id'])
    app.store.commit_job('supersede',[{'op':'memory.upsert','item':plain(updated)}])
    assert [h.item.id for h in await app.memory.retrieve(context,'茶')]==['second']
    await app.management.delete_memory('second')
    assert all(m.id!='second' for m in app.store.memory_list())


async def test_extract_five_turns_and_idempotent_commit(app):
    async def aux(kind,data,ctx):
        if kind=='extract':return {'facts':[{'kind':'preference','scope':'conversation','audience':'private','content':'喜欢茶','confidence':.9,'evidence':[data[-1]['id']]}]}
        return {'summary':''}
    app.aux.run=aux
    for i in range(5):assert (await app.kernel.handle(raw('喜欢茶'))).outcome=='ok'
    assert any(j['kind']=='extract' for j in app.store.jobs())
    while await app.worker.tick():pass
    assert len(app.store.memory_list())==1
    job=next(j for j in app.store.jobs() if j['kind']=='extract')
    assert not app.store.commit_job(job['id'],[])
    assert len(app.store.memory_list())==1


async def test_group_extractor_cannot_use_another_actor_evidence(app):
    first=raw('!bob likes tea',kind='group',uid='bob');await app.kernel.handle(first)
    second=raw('!alice likes music',kind='group');await app.kernel.handle(second)
    ctx=app.management.context(conversation_of(second).key,'alice')
    payload=app.management.payload(ctx)
    bob_id=next(m['id'] for m in app.store.messages(ctx.conversation.key) if m['role']=='user' and 'bob' in m['content'])
    facts={'facts':[{'kind':'profile','scope':'person','content':'wrong fact','confidence':1,'evidence':[bob_id]}]}
    assert app.memory.parse_facts(facts,payload,app.config.values)==[]


async def test_provider_switch_and_preview_migration(app):
    await app.kernel.handle(raw())
    key=conversation_of(raw()).key
    await app.management.save_memory({'layer':'persona_session','persona_id':'mashiro','conversation_key':key,'actor_id':'alice','content':'provider fact'})
    values=plain(app.config.snapshot().values)
    values['plugins']['example.memory']={'enabled':True,'config':{}}
    app.update_config(values)
    exported=await app.management.export_document()
    values['memory'].update(backend='provider',provider='example');app.update_config(values)
    preview=await app.management.import_preview(exported)
    await app.management.import_execute(preview['token'],preview['hash'])
    while await app.worker.tick():pass
    assert len(await app.memory.listing({'backend':'provider','provider':'example'}))==1
    context=app.management.context(key,'alice')
    assert (await app.memory.retrieve(context,'fact'))[0].item.content=='provider fact'
    assert len(app.store.memory_list())==1


async def test_identity_link_override_and_shareable_promotion(app):
    await app.kernel.handle(raw());key=conversation_of(raw()).key
    saved=await app.management.save_memory({'layer':'persona_session','persona_id':'mashiro','conversation_key':key,'actor_id':'alice','content':'public preference','audience':'private'})
    actor=ActorKey('default','cli','alice');app.store.identity_link(actor,'person-one')
    ctx=app.management.context(key,'alice')
    result=await app.management.promote(saved['item']['id'],'persona_person',True)
    assert result['item']['person_id']=='person-one'
    app.store.identity_override('person',ctx.state['shared_key'],'hybrid')
    assert app.management.context(key,'alice').state['link_mode']=='hybrid'
    assert len(app.store.memory_list())==2


async def test_compression_retains_original_and_uses_fallback(app):
    app.config.values['compression'].update(after_rounds=4,keep_recent=2,minimum_rounds=2,interval_s=1)
    for i in range(5):await app.kernel.handle(raw('round '+str(i)))
    while await app.worker.tick():pass
    key=conversation_of(raw()).key
    summary=app.store.read_json('summaries','conversation_key',key,{})
    assert summary['summary'].startswith('[会话摘要]') and summary['fallback']
    assert len(summary['source_range'])>=2
    assert len(app.store.messages(key))==10
    seen=[]
    async def observe(snapshot,frame):seen.extend(snapshot.history)
    app.plugins.hooks=(Hook('observe','context','observe',observe,'post'),)
    await app.kernel.handle(raw('next'))
    assert not any(m.turn_id in summary['source_range'] for m in seen)


def test_migration_backups_existing_database_and_preserves_rows(tmp_path):
    path=tmp_path/'old.sqlite3';store=SQLiteStore(path)
    store.db.execute('PRAGMA user_version=0')
    store.db.execute("INSERT INTO conversations VALUES('old-key','old-title',1)")
    store.close()
    updated=SQLiteStore(path)
    try:
        assert updated.db.execute('PRAGMA user_version').fetchone()[0]==3
        assert updated.conversations()[0]['title']=='old-title'
        backups=list(tmp_path.glob('*.bak'));assert backups
        conn=sqlite3.connect(backups[0]);assert conn.execute('SELECT title FROM conversations').fetchone()[0]=='old-title';conn.close()
    finally:updated.close()


async def test_relationship_floors_and_emotion_absence(app):
    assert len(EMOTIONS)==13 and infer_emotion('plain neutral text') is None
    app.config.values['relationship'].update(preset='lover',enforce_floor=True)
    await app.kernel.handle(raw('讨厌你'))
    state=app.relationships.current(app.management.context(conversation_of(raw()).key,'alice'))
    assert state.affection==state.trust==state.familiarity==100
    assert not state.mood
    async def happy(packet,frame):return LLMResponse('今天很开心')
    app.plugins.hooks=(Hook('happy','llm.invoke','replace',happy),)
    result=await app.kernel.handle(raw('hello'))
    assert result.committed.accepted.emotion=='happy'


def test_task_outbox_and_ledger_rollback_together(app):
    original=app.store.audit
    def fail(action,detail):
        if action=='job.commit':raise RuntimeError('simulated disk failure')
        original(action,detail)
    app.store.audit=fail
    effects=[{'op':'enqueue','kind':'external_memory','id':'child','payload':{'settings':{'backend':'builtin'},'items':[]}}]
    with pytest.raises(RuntimeError):app.store.commit_job('parent',effects)
    assert not app.store.db.execute('SELECT 1 FROM jobs WHERE id=?',('child',)).fetchone()
    assert not app.store.db.execute('SELECT 1 FROM effect_ledger WHERE id=?',('parent',)).fetchone()
    app.store.audit=original
    assert app.store.commit_job('parent',effects)
    assert not app.store.commit_job('parent',effects)
    assert len(app.store.jobs())==1


async def test_low_confidence_no_evidence_and_cross_group_are_filtered(app):
    await app.kernel.handle(raw('!hello',kind='group'))
    ctx=app.management.context(conversation_of(raw(kind='group')).key,'alice')
    other=replace(ctx.conversation,conversation_id='group:other').key
    cases=[('low',.1,('manual',),ctx.conversation.key),('no-proof',1,(),ctx.conversation.key),('other-group',1,('manual',),other)]
    for mid,confidence,evidence,conv in cases:
        item=MemoryItem(mid,'default','persona_session',persona_id=ctx.persona.id,conversation_key=conv,
                        actor_id='alice',audience='private',content='tea '+mid,confidence=confidence,
                        origin_conversation=conv,evidence=evidence)
        app.store.commit_job(mid,[{'op':'memory.upsert','item':plain(item)}])
    assert await app.memory.retrieve(ctx,'tea')==[]


async def test_pending_extraction_does_not_read_future_turns(app):
    messages=[]
    async def extract(kind,data,ctx):
        if kind=='extract':messages.extend(m['text'] for m in data);return {'facts':[]}
        return {'summary':''}
    app.aux.run=extract
    for _ in range(5):await app.kernel.handle(raw('earlier'))
    await app.kernel.handle(raw('future-secret'))
    while await app.worker.tick():pass
    assert messages and 'future-secret' not in messages


async def test_extractor_evidence_respects_source_turn(app):
    first=await app.kernel.handle(raw('earlier'))
    await app.kernel.handle(raw('future-secret'))
    key=conversation_of(raw()).key
    ctx=app.management.context(key,'alice')
    payload=app.management.payload(ctx);payload['source_turn']=first.turn_id
    msgs=app.store.messages(key)
    future=next(m['id'] for m in msgs if m['content']=='future-secret')
    earlier=next(m['id'] for m in msgs if m['content']=='earlier')
    def facts(evidence):
        return {'facts':[{'kind':'profile','scope':'conversation','content':'fact','confidence':1,'evidence':[evidence]}]}
    assert app.memory.parse_facts(facts(future),payload,app.config.values)==[]
    assert len(app.memory.parse_facts(facts(earlier),payload,app.config.values))==1
