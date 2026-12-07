import asyncio
from datetime import datetime
import json
import logging
import time
import uuid
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from core.contracts import *
from core.observability import event


class InitiativeScheduler:
    def __init__(self,runtime):self.runtime=runtime;self.task=None
    def start(self):self.task=asyncio.create_task(self.loop())
    async def stop(self):
        if self.task:self.task.cancel();await asyncio.gather(self.task,return_exceptions=True);self.task=None
    async def loop(self):
        while True:
            if asyncio.current_task().cancelling():raise asyncio.CancelledError()
            try:await self.tick()
            except asyncio.CancelledError:raise
            except Exception as exc:event('主动调度失败',level=logging.WARNING,error=type(exc).__name__)
            await asyncio.sleep(self.runtime.config.values['proactive']['poll_s'])

    def eligible(self,conv,state,settings,now):
        if not settings['enabled'] or not state.get('enabled') or conv.key in self.runtime.kernel.active:return False
        if now<state.get('next_check',0):return False
        local=datetime.fromtimestamp(now,ZoneInfo(settings['timezone']))
        day=local.date().isoformat();clock=local.strftime('%H:%M')
        start,end=settings['quiet_hours']
        quiet=(start<=clock<end) if start<end else (clock>=start or clock<end) if start!=end else False
        if quiet:return False
        if state.get('day')==day and state.get('count',0)>=settings['daily_cap']:return False
        if now-state.get('last_send',0)<settings['cooldown_min']*60:return False
        idle=now-state.get('last_input',now)
        timed=clock in state.get('times',[]) and state.get('time_slot')!=day+' '+clock
        return bool(state.get('sense_pending') or timed or idle>=state.get('idle_seconds',1800)
                    or (state.get('unanswered') and idle>=state.get('unanswered_seconds',1800)))

    async def tick(self,now=None):
        runtime=self.runtime;store=runtime.store;settings=runtime.config.values['proactive'];now=now or time.time()
        if 'proactive' in runtime.plugins.service_owners:return 0
        if not settings['enabled']:return 0
        sent=0
        for row in store.db.execute('SELECT * FROM proactive').fetchall():
            state=json.loads(row['payload']);conv=ConversationKey(*json.loads(row['conversation_key']))
            if not self.eligible(conv,state,settings,now):continue
            state['next_check']=now+settings['backoff_s']
            local=datetime.fromtimestamp(now,ZoneInfo(settings['timezone']))
            state['time_slot']=local.strftime('%Y-%m-%d %H:%M');state['sense_pending']=False
            store.commit_job('proactive-check:'+uuid.uuid4().hex,[{'op':'proactive','key':conv.key,'value':state}])
            if settings['mode']=='planner':
                ctx=SimpleNamespace(turn_id='planner:'+uuid.uuid4().hex,trace=[],config=runtime.config.snapshot())
                try:
                    decision=await runtime.aux.run('planner',{'conversation':conv.key,'idle_seconds':now-state.get('last_input',now)},ctx)
                    from core.contracts.validation import validate_contract
                    validate_contract(InitiativeDecision(**{k:decision[k] for k in ('action','reason','wait_seconds') if k in decision}))
                    if decision.get('action') not in ('observe','wait','send'):raise ValueError('Invalid planner action')
                    store.record_auxiliary(ctx.turn_id,'planner',ctx.trace)
                    if decision['action']!='send':
                        state['next_check']=now+max(settings['backoff_s'],min(86400,int(decision.get('wait_seconds',300))))
                        store.commit_job('proactive-wait:'+uuid.uuid4().hex,[{'op':'proactive','key':conv.key,'value':state}]);continue
                except asyncio.CancelledError:raise
                except Exception as exc:
                    store.record_auxiliary(ctx.turn_id,'planner',ctx.trace,type(exc).__name__)
                    event('主动规划失败',level=logging.WARNING,error=type(exc).__name__);continue
            if 'proactive' in runtime.plugins.service_owners:return sent
            current=store.read_json('proactive','conversation_key',conv.key,{})
            if current.get('last_input')!=state.get('last_input') or conv.key in runtime.kernel.active:continue
            instruction='主动关心当前会话。只在确有合适话题时简短开口，否则只输出 NO_SPEAK。'
            raw=RawInput(conv.channel_id,uuid.uuid4().hex,conv.conversation_type,conv.conversation_id,state.get('actor','local'),instruction,
                         tenant_id=conv.tenant_id,thread_id=conv.thread_id,source='proactive')
            result=await runtime.kernel.handle(raw,invocation=TrustedInvocation('proactive','deny',state.get('last_input')))
            if asyncio.current_task().cancelling():raise asyncio.CancelledError()
            if result.outcome=='ok':sent+=1
        return sent
