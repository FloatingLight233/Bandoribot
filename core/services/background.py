import asyncio
from datetime import datetime
from dataclasses import replace
import json
import logging
import time
from types import SimpleNamespace
from core.contracts import *
from core.observability import event, safe_error


class BackgroundWorker:
    def __init__(self,runtime):self.runtime=runtime;self.task=None
    def start(self):
        self.runtime.store.recover_jobs()
        self.task=asyncio.create_task(self.loop())
    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task,return_exceptions=True)
            self.task=None
    async def loop(self):
        while True:
            if not await self.tick():await asyncio.sleep(.5)

    async def tick(self):
        store=self.runtime.store
        job=store.claim_job()
        if not job:return False
        payload=json.loads(job['payload']);trace=[]
        ctx=SimpleNamespace(turn_id=job['id'],config=self.runtime.config.snapshot(),trace=trace)
        ctx.usage_source = 'background'
        if payload.get('conversation'):
            ctx.conversation = ConversationKey(**payload['conversation'])
        try:
            effects=await self.process(job['kind'],payload,ctx)
            store.commit_job(job['id'],effects,trace=trace)
            event('后台任务完成',job=job['id'],kind=job['kind'])
        except asyncio.CancelledError:
            store.job_state(job['id'],'pending',trace=trace)
            raise
        except Exception as exc:
            state='failed' if job['attempts']+1>=3 else 'pending'
            store.job_state(job['id'],state,safe_error(exc),trace,retry_at=time.time()+min(300,10*2**job['attempts']))
            event('后台任务失败',level=logging.WARNING,job=job['id'],kind=job['kind'],error=safe_error(exc))
        return True

    async def process(self,kind,payload,ctx):
        runtime=self.runtime;store=runtime.store;config=ctx.config.values
        if kind=='external_memory':
            items=[MemoryItem(**i) for i in payload['items']]
            await runtime.memory.apply_external(payload['settings'],items,ctx.turn_id)
            return []
        if kind=='external_delete':
            backend=runtime.memory.backend(payload['settings'])
            async with asyncio.timeout(30):await backend.delete(payload['id'])
            return []
        conv=ConversationKey(**payload['conversation'])
        messages=store.messages(conv.key)
        if payload.get('source_turn'):
            cutoff=[i for i,m in enumerate(messages) if m['turn_id']==payload['source_turn']]
            messages=messages[:cutoff[-1]+1] if cutoff else []
        if kind=='extract':
            # Only this actor's utterances are evidence for their personal facts.
            actor=payload['actor']['platform_user_id']
            rows=[m for m in messages if m['role']=='user' and json.loads(m['actor'])['platform_user_id']==actor][-config['memory']['extract_after_turns']:]
            data=[{'id':m['id'],'text':m['content']} for m in rows]
            value=await runtime.aux.run('extract',data,ctx)
            items=runtime.memory.parse_facts(value,payload,config)
            settings={'backend':payload['backend'],'provider':payload['provider'],'max_items':config['memory']['max_items']}
            if settings['backend']=='provider':
                # Durable external outbox, deterministic id survives retries/restarts.
                return [{'op':'enqueue','kind':'external_memory','payload':{'settings':settings,'items':plain(items)},'id':ctx.turn_id+':external'}]
            return [{'op':'memory.upsert','item':plain(item),'maximum':config['memory']['max_items']} for item in items]
        if kind=='compress':
            c=config['compression']
            old=store.read_json('summaries','conversation_key',conv.key,{})
            if not payload.get('force') and time.time()-old.get('at',0)<c['interval_s']:return []
            old_ids=set(old.get('source_range',[]))
            rows=[m for m in messages if m['turn_id'] not in old_ids]
            turns=list(dict.fromkeys(m['turn_id'] for m in rows))
            if not payload.get('force') and len(turns)<c['after_rounds']:return []
            source=turns[:-c['keep_recent']]
            if len(source)<c['minimum_rounds']:return []
            selected=[dict(m) for m in rows if m['turn_id'] in source]
            for m in selected:
                row = store.db.execute('SELECT payload FROM message_metadata WHERE message_id=?', (m['id'],)).fetchone()
                attachments = json.loads(row[0]).get('attachments', []) if row else []
                m['content'] = runtime.media.view(m['content'], attachments,
                    own=is_self_speaker(json.loads(m['actor'])['platform_user_id'], config['bot_user_id'], m['role']),
                    skip_self_images=config['media']['skip_self_images'])
            fallback=False
            try:
                value=await runtime.aux.run('summary',{'previous':old.get('summary',''),'messages':[{'role':m['role'],'text':m['content']} for m in selected]},ctx)
                summary=value.get('summary','')
                if not isinstance(summary,str) or not summary.strip():raise ValueError('Empty summary')
            except asyncio.CancelledError:raise
            except Exception:
                summary=old.get('summary','')+'\n'+'\n'.join(m['role']+': '+m['content'][:120] for m in selected)
                fallback=True
            summary='[会话摘要]\n'+summary.removeprefix('[会话摘要]\n')[-2200:]
            result=CompressionResult(summary,len(source),len(turns)-len(source),tuple(dict.fromkeys([*old.get('source_range',[]),*source])))
            return [{'op':'summary','conversation':conv.key,'value':{**plain(result),'at':time.time(),'fallback':fallback}}]
        if kind=='relation':
            from core.services.relationship import RelationshipService
            key=RelationshipService.key_for(payload['person']['tenant_id'],
                                            payload['person']['person_id'],
                                            payload.get('persona_id', ''))
            value=await runtime.aux.run('relation',[m['content'] for m in messages[-4:]],ctx)
            current=store.read_json('relationships','scope_key',key,{'affection':0,'trust':0,'familiarity':0})
            bounds={'affection':(-5,5),'trust':(-3,3),'familiarity':(0,3)}
            for name,(low,high) in bounds.items():
                delta=value.get(name,0)
                if not isinstance(delta,int):raise ValueError('Invalid relation delta')
                floor=config['relationship']['floors'][name] if config['relationship']['enforce_floor'] else 0
                if config['relationship']['preset']=='lover' and config['relationship']['enforce_floor']:floor=100
                current[name]=max(floor,min(100,current[name]+max(low,min(high,delta))))
            return [{'op':'relation','key':key,'value':current}]
        raise ValueError('Unknown background job')
