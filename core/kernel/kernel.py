from __future__ import annotations
import asyncio
from random import uniform
from collections import defaultdict
from dataclasses import dataclass, field, replace
import time
import uuid
import logging
from core.contracts import *
from core.observability import payload_summary, safe_error, event
from core.contracts.validation import validate_contract
from core.services.prompt_budget import PromptBudgetExceeded


class ContractViolation(Exception):
    pass


class StageAbort(Exception):
    pass


@dataclass
class TurnContext:
    turn_id: str
    trace_id: str
    raw: RawInput
    conversation: ConversationKey
    actor: ActorKey
    person: PersonKey
    config: ConfigSnapshot
    persona: PersonaText
    hooks: tuple
    plugin_generation: int
    trace: list = field(default_factory=list)
    state: dict = field(default_factory=dict)
    outcome: str = 'ok'
    accepted: AcceptedOutput | None = None
    plan: DeliveryPlan | None = None
    receipts: tuple = ()


def check_type(value, expected):
    if not isinstance(value, expected):
        raise ContractViolation('Stage contract type mismatch')
    if isinstance(value, Contract) and value.schema_version != 1:
        raise ContractViolation('Unsupported schema version')
    try:
        validate_contract(value)
    except Exception:
        raise ContractViolation('JSON Schema validation failed') from None


class Kernel:
    def __init__(self, stages, config, plugins, personas, store, guard, identity=None, subjects=None):
        self.stages = tuple(stages)
        self.config, self.plugins, self.personas, self.store = config, plugins, personas, store
        self.guard = guard
        self.identity=identity
        self.subjects=subjects
        self.locks, self.active = {}, {}
        self.active_stages = {}
        self.seen_inflight = set()
        self.failures = defaultdict(int)
        self.failed_commits = {}
        self.epochs={}

    async def call_hook(self, hook, payload, ctx, next_call=None):
        frame = Frame(ctx.trace_id, ctx.turn_id, hook.stage, hook.plugin_id,
                      persona_id=ctx.persona.id, persona_name=ctx.persona.name)
        start = time.monotonic()
        before_hash = digest(payload) if hook.op != 'provide' else digest(sorted(payload))
        after_hash = before_hash
        key = (ctx.plugin_generation, hook.plugin_id)
        if self.failures[key] >= 3:
            if hook.error_policy == 'abort':
                raise StageAbort('Plugin circuit open')
            return await next_call(payload) if next_call else payload
        try:
            args = (payload, next_call, frame) if hook.op == 'around' else (payload, frame)
            async with asyncio.timeout(hook.timeout):
                result = await hook.fn(*args)
            if hook.op in ('observe', 'provide'):
                if result is not None:
                    raise ContractViolation('Observer/provider must return None')
                return payload
            if hook.op in ('transform',) and type(result) is not type(payload):
                raise ContractViolation('Transform changed schema')
            after_hash = digest(result) if hook.op != 'provide' else digest(sorted(payload))
            self.failures[key] = 0
            return result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.failures[key] += 1
            ctx.trace.append({'event': 'plugin.error', 'plugin_id': hook.plugin_id,
                              'error': safe_error(exc), 'circuit_open': self.failures[key] >= 3})
            event('插件异常', level=logging.WARNING, turn=ctx.turn_id, plugin=hook.plugin_id,
                  stage=hook.stage, error=safe_error(exc), circuit_open=self.failures[key] >= 3)
            if isinstance(exc, ContractViolation) or (hook.error_policy == 'abort' and hook.op != 'observe'):
                raise
            return await next_call(payload) if next_call else payload
        finally:
            ctx.trace.append({'event': 'plugin', 'stage': hook.stage, 'plugin_id': hook.plugin_id,
                              'op': hook.op, 'input_hash': before_hash, 'output_hash': after_hash,
                              'input': plain(payload) if hook.op != 'provide' else sorted(payload),
                              'output': plain(locals().get('result')),
                              'changed': before_hash != after_hash,
                              'latency_ms': int((time.monotonic()-start)*1000)})

    async def substeps(self, ctx):
        result = {}
        planned=self.store.prepare_substeps(ctx) if hasattr(self.store,'prepare_substeps') else {}
        for name in ('commit.memory', 'commit.relation', 'commit.audit'):
            payload = freeze({'turn_id': ctx.turn_id, 'outcome': ctx.outcome, 'items': planned.get(name,())})
            for hook in ctx.hooks:
                if hook.stage == name:
                    if hook.op not in ('observe', 'transform'):
                        raise ContractViolation('S10 hook prohibited')
                    payload = await self.call_hook(hook, payload, ctx)
                    if not isinstance(payload, Mapping) or payload.get('turn_id') != ctx.turn_id or payload.get('outcome') != ctx.outcome:
                        raise ContractViolation('Commit identity changed')
                    payload = freeze(payload)
            if hasattr(self.store,'apply_substep'):self.store.apply_substep(name,payload,ctx)
            result[name] = digest(payload)
        ctx.state['commit_substeps'] = result

    async def run_stage(self, spec, payload, ctx):
        check_type(payload, spec.input_type)
        hooks = [h for h in ctx.hooks if h.stage == spec.name]
        if not spec.replaceable and hooks:
            raise ContractViolation('S10 cannot have stage hooks')
        start = time.monotonic()
        before = plain(payload)
        previous_stage = self.active_stages.get(ctx.turn_id)
        self.active_stages[ctx.turn_id] = spec.name
        try:
            for h in hooks:
                if h.op == 'provide':
                    await self.call_hook(h, ctx.state.setdefault('capabilities', {}), ctx)
                if h.phase == 'pre' and h.op in ('observe', 'transform'):
                    payload = await self.call_hook(h, payload, ctx)
                    check_type(payload, spec.input_type)
            replacements = [h for h in hooks if h.op == 'replace']
            if len(replacements) > 1 or (replacements and not spec.replaceable):
                raise ContractViolation('Invalid replacement')
            async def core(p):
                if not replacements:
                    return await spec.default(p, ctx)
                async def fallback(q):
                    return await spec.default(q, ctx)
                return await self.call_hook(replacements[0], p, ctx, fallback)
            invoke = core
            for hook in reversed([h for h in hooks if h.op == 'around']):
                next_call = invoke
                async def wrapper(p, h=hook, nxt=next_call):
                    count = 0
                    cached = []
                    async def once(q):
                        nonlocal count
                        count += 1
                        if count > 1:
                            raise ContractViolation('around call_next invoked twice')
                        try:
                            result = await nxt(q)
                            cached.append((True, result))
                            return result
                        except BaseException as exc:
                            cached.append((False, exc))
                            raise
                    async def safe_next(q):
                        if cached:
                            ok, value = cached[0]
                            if ok:
                                return value
                            raise value
                        return await once(q)
                    return await self.call_hook(h, p, ctx, safe_next)
                invoke = wrapper
            result = await invoke(payload)
            protocol = ctx.state.get('capabilities',{}).get('core:reply')
            if protocol and spec.name=='llm.invoke':
                result = protocol().extract(result,ctx)
                # Decoding can empty a nonempty command response after the router fallback.
                if ctx.state.get('command_executed') and not result.text.strip() and not result.tool_calls:
                    ctx.trace.append({'event':'command.expression_fallback','error':'EmptyDecodedReply'})
                    result = LLMResponse(ctx.state['command_reply_fallback'], model='command')
            if spec.name == 'llm.invoke' and isinstance(result.text, str) and result.text.strip() == 'NO_SPEAK':
                ctx.state['no_speak'] = True
            if spec.name!='commit' and ctx.state.get('is_current') and not ctx.state['is_current']():raise asyncio.CancelledError()
            check_type(result, spec.output_type)
            for h in hooks:
                if h.phase == 'post' and h.op in ('transform', 'observe'):
                    result = await self.call_hook(h, result, ctx)
                    check_type(result, spec.output_type)
            if protocol and spec.name=='prompt.compile':
                result = protocol().prepare(result,ctx)
            result = await self.guard(spec.name, result, ctx)
            check_type(result, spec.output_type)
            ctx.trace.append({'event': 'stage.output', 'stage': spec.name, 'output': plain(result)})
            return result
        except BaseException as exc:
            from core.observability import redact
            ctx.trace.append({'event': 'stage.error', 'stage': spec.name, 'type': type(exc).__name__, 'message': redact(str(exc))})
            raise
        finally:
            if previous_stage:
                self.active_stages[ctx.turn_id] = previous_stage
            else:
                self.active_stages.pop(ctx.turn_id, None)
            ctx.trace.append({'event': 'stage', 'stage': spec.name, 'input': before,
                              'latency_ms': int((time.monotonic()-start)*1000)})
            if hasattr(self, 'trace_root'):
                from core.observability import redact
                path = self.trace_root / (digest(ctx.turn_id) + '.json')
                path.write_text(redact(json.dumps(plain(ctx.trace), ensure_ascii=False)), encoding='utf-8')
            event('阶段执行', level=logging.DEBUG, turn=ctx.turn_id, stage=spec.name,
                  latency_ms=int((time.monotonic()-start)*1000))

    async def handle(self, raw, *, turn_id=None, invocation=None):
        check_type(raw, RawInput)
        if raw.conversation_type not in ('private', 'group') or not all(isinstance(x, str) and x for x in
            (raw.tenant_id, raw.channel, raw.message_id, raw.conversation_id, raw.user_id)) or not isinstance(raw.text, str):
            raise ValueError('Invalid RawInput')
        conv = conversation_of(raw)
        raw = replace(raw, received_at=raw.received_at or time.time())
        invocation=invocation or TrustedInvocation()
        if raw.source!=invocation.source:raise ValueError('Input source requires trusted adapter invocation')
        key = conv.key if invocation.source != 'scheduled' else 'scheduled:' + (invocation.occurrence_id or raw.message_id) + ':' + invocation.action_id
        event('消息接收', channel=raw.channel, conversation=conv.conversation_id,
              actor=raw.user_id, message_id=raw.message_id, text=raw.text)
        if self.store.seen(raw) or self.store.input_key(raw) in self.seen_inflight:
            event('重复消息跳过', message_id=raw.message_id)
            return TurnResult(turn_id or uuid.uuid4().hex, 'skipped')
        task = asyncio.current_task()
        snapshot = self.config.snapshot()
        # Group queue never cancels; private cancels its predecessor and waits for its error commit.
        previous = self.active.get(key)
        if previous and previous is not task and invocation.source!='proactive' and snapshot.values['concurrency'][raw.conversation_type] == 'interrupt':
            self.epochs[key]=self.epochs.get(key,0)+1
            previous.cancel()
        self.active[key] = task
        lock = self.locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                if invocation.source=='proactive' and invocation.expected_activity is not None:
                    current=self.store.read_json('proactive','conversation_key',conv.key,{})
                    if current.get('last_input')!=invocation.expected_activity:
                        return TurnResult(turn_id or uuid.uuid4().hex,'skipped')
                if self.store.seen(raw) or self.store.input_key(raw) in self.seen_inflight:
                    return TurnResult(turn_id or uuid.uuid4().hex, 'skipped')
                input_key = self.store.input_key(raw)
                self.seen_inflight.add(input_key)
                try:
                    snapshot = self.config.snapshot()
                    self.personas.reload()
                    actor = ActorKey(raw.tenant_id, raw.channel, raw.user_id)
                    person = PersonKey(raw.tenant_id, digest([conv.key, raw.user_id]))
                    mode='separate'
                    if self.identity:person,mode,_=self.identity.resolve(conv,actor,snapshot.values)
                    persona = self.personas.select(self.store, conv, person, snapshot.values['persona']['default'])
                    generation, hooks = self.plugins.snapshot()
                    if hasattr(self, 'initiative'):
                        hooks = (*hooks, *self.initiative.hooks_for(snapshot))
                    tid = turn_id or uuid.uuid4().hex
                    ctx = TurnContext(tid, tid, raw, conv, actor, person, snapshot, persona, hooks, generation)
                    ctx.state['capabilities'] = dict(self.plugins.capabilities)
                    ctx.state.update(source=invocation.source,approval_mode=invocation.approval_mode,link_mode=mode,
                                     memory_person_id=self.identity.memory_person(actor) if self.identity else f'{actor.channel_id}:{actor.platform_user_id}')
                    if invocation.source == 'scheduled':
                        ctx.state.update(task_id=invocation.task_id, occurrence_id=invocation.occurrence_id,
                                         action_id=invocation.action_id, fixed_text=invocation.fixed_text,
                                         output_attachments=invocation.output_attachments,
                                         memory_person_id='')
                        if invocation.fixed_text is not None:
                            ctx.state['command'] = invocation.fixed_text
                    epoch=self.epochs.setdefault(key,0)
                    ctx.state['is_current']=lambda:self.epochs.get(key)==epoch and not task.cancelling() and (invocation.current is None or invocation.current())
                    # Freeze persona render and the current chat subject once per turn so
                    # UI saves, binding changes or plugin hooks cannot change them mid-turn.
                    scene = str(raw.raw_meta.get('scene') or conv.conversation_type)
                    unit_budget = self.personas.unit_budget(
                        persona.id, snapshot.values['persona'].get('unit_budget'))
                    cfg = snapshot.values['persona']
                    recent = self.store.history(conv,2)
                    quote = next((m.text for m in recent if raw.reply_to and raw.reply_to in (m.id,m.metadata.get('message_id'))), '')
                    prior = '\n'.join([*(m.text for m in recent if m.source=='user'),quote]).strip()
                    ctx.state['index_scope'] = digest(str(self.store.path))+':'+digest([conv.key,persona.id])
                    ctx.state['retrieval_previous'] = prior
                    profile = cfg['compact'] if persona.persona_mode == 'compact' else cfg
                    render = await asyncio.to_thread(self.personas.render, persona,
                                                  resident_tokens=profile.get('resident_tokens', 256),
                                                  retrieval=profile['retrieval'], algorithm=profile['retrieval']['algorithm'], embedding=cfg['embedding'],
                                                  scope=ctx.state['index_scope']+(':compact' if persona.persona_mode == 'compact' else ':persona'), previous=prior, scene=scene, audience='model',
                                                  now=time.time(), budget=unit_budget, query=raw.text,
                                                  read_mode=snapshot.values['persona'].get('read_mode', 'all'),
                                                  match_threshold=profile['match_threshold'])
                    ctx.state['persona_render'] = render
                    subject = SubjectSnapshot()
                    if self.subjects and invocation.source == 'user':
                        subject_id = self.subjects.subject_id(
                            conv, actor, ctx.state['memory_person_id'],
                            bot_user_id=snapshot.values.get('bot_user_id', ''),
                            group_isolation=snapshot.values['subjects']['group_isolation'])
                        subject = self.subjects.snapshot(subject_id)
                    elif invocation.source in ('proactive', 'scheduled'):
                        # A proactive turn has no unique current speaker; never inject a
                        # personal profile into a conversation (especially a group).
                        ctx.state['subject_suppressed'] = invocation.source
                    ctx.state['subject'] = subject
                    event('回合开始', turn=tid, persona=persona.id, config_generation=snapshot.generation)
                    ctx.trace.append({'event': 'turn.start', 'config_generation': snapshot.generation,
                                      'source': invocation.source, 'task_id': invocation.task_id,
                                      'occurrence_id': invocation.occurrence_id, 'action_id': invocation.action_id,
                                      'plugin_generation': generation, 'persona': persona.id + '@' + persona.version,
                                      'persona_mode': persona.persona_mode,
                                      'persona_render_hash': render.render_hash,
                                      'persona_units': list(render.unit_ids),
                                      'persona_filtered': len(render.filtered),
                                      'subject_hash': subject.subject_hash,
                                      'subject_profile_version': subject.version,
                                      'subject_suppressed': ctx.state.get('subject_suppressed', '')})
                    contexts = self.__dict__.setdefault('contexts', {})
                    contexts[tid] = ctx
                    try:
                        return await self._execute(ctx)
                    finally:
                        contexts.pop(tid, None)
                finally:
                    self.seen_inflight.discard(input_key)
        finally:
            if self.active.get(key) is task:
                self.active.pop(key, None)
            # Locks retained for queued waiters, reclaimed when no active/waiting turn remains.
            if not lock.locked() and not getattr(lock, '_waiters', None):
                self.locks.pop(key, None)
                self.epochs.pop(key,None)

    async def _execute(self, ctx):
        payload = ctx.raw
        error = ''
        try:
            for spec in self.stages[:-1]:
                if not ctx.state['is_current']():raise asyncio.CancelledError()
                if ctx.state['source'] in ('proactive','scheduled') and spec.name in ('ingress','normalize','session','trigger'):
                    if spec.name=='ingress':
                        # Metadata consumers (voice, tracing, etc.) also need trusted proactive inputs.
                        # Never run ingress transforms/defaults or normal wake policies here.
                        for hook in ctx.hooks:
                            if hook.stage=='ingress' and hook.op=='observe':
                                await self.call_hook(hook, ctx.raw, ctx)
                    if spec.name=='trigger':
                        ctx.state['message']=Message(ctx.raw.message_id,ctx.conversation,ctx.actor,ctx.raw.text,source=ctx.state['source'])
                        payload=TurnDecision('respond',ctx.state['source'])
                    continue
                if spec.name == 'trigger' and ctx.state['source'] == 'user' and hasattr(self, 'commands'):
                    reply = await self.commands.dispatch(payload, ctx)
                    if ctx.state.get('unaddressed_command'):
                        ctx.outcome = 'silent'
                        break
                    if reply is not None: ctx.state['command'] = reply
                payload = await self.run_stage(spec, payload, ctx)
                if spec.name == 'ingress' and ctx.state.get('skip'):
                    return TurnResult(ctx.turn_id, 'skipped', trace_id=ctx.trace_id)
                if spec.name == 'trigger':
                    if payload.action != 'respond':
                        ctx.outcome = payload.action
                        break
                    limit = ctx.config.values['trigger']['reply_delay_s']
                    if limit > 0:
                        delay = uniform(0, limit)
                        ctx.trace.append({'event': 'reply.delay', 'seconds': delay})
                        self.active_stages[ctx.turn_id] = 'reply.delay'
                        try:
                            await asyncio.sleep(delay)
                        finally:
                            self.active_stages.pop(ctx.turn_id, None)
                if spec.name == 'validate':
                    if payload.outcome in ('blocked', 'empty') and not ctx.state.get('command') and not ctx.state.get('no_speak'):
                        ctx.trace.append({'event': 'validation.retry'})
                        response = await self.run_stage(self.stages[6], ctx.state['prompt'], ctx)
                        payload = await self.run_stage(spec, response, ctx)
                    ctx.accepted = payload
                    if payload.outcome != 'ok':
                        ctx.outcome = payload.outcome
                        break
                if spec.name == 'delivery':
                    ctx.plan = payload
                if spec.name == 'send':
                    ctx.receipts = payload
                    if any(r.status != 'delivered' for r in payload):
                        ctx.outcome = 'error'
        except asyncio.CancelledError:
            ctx.outcome, error = 'interrupted', '回合已中断'
            event('回合中断', level=logging.WARNING, turn=ctx.turn_id)
        except Exception as exc:
            ctx.outcome, error = 'error', safe_error(exc)
            if isinstance(exc, PromptBudgetExceeded):
                detail = dict(stage=exc.stage, actual=exc.actual, limit=exc.limit, tool_cost=exc.tool_cost)
                ctx.trace.append({'event':'prompt.budget_exceeded', **detail})
                event('提示词预算不足', level=logging.ERROR, turn=ctx.turn_id, **detail)
            ctx.trace.append({'event': 'turn.error', 'error': error})
            event('回合异常', level=logging.ERROR, turn=ctx.turn_id, error=error)
        try:
            await self.substeps(ctx)
            ctx.trace.append({'event': 'stage', 'stage': 'commit', 'status': 'transaction.begin'})
            committed = await self.run_stage(self.stages[-1], ctx.accepted, ctx)
            if ctx.plan:
                for part, receipt in zip(ctx.plan.parts, ctx.receipts):
                    event('聊天回复' if receipt.status == 'delivered' else '发送未确认',
                          level=logging.INFO if receipt.status == 'delivered' else logging.WARNING,
                          turn=ctx.turn_id, channel=part.channel, status=receipt.status,
                          text=part.text if receipt.status == 'delivered' else '', error=receipt.error)
            if ctx.state.get('no_speak') and ctx.outcome == 'empty':
                event('按回复指令静默', turn=ctx.turn_id, source=ctx.state['source'])
            elif ctx.outcome in ('blocked', 'empty'):
                event('输出未发送', level=logging.WARNING, turn=ctx.turn_id, outcome=ctx.outcome)
            event('回合结束', turn=ctx.turn_id, outcome=ctx.outcome)
            return TurnResult(ctx.turn_id, ctx.outcome, committed, ctx.trace_id, error)
        except Exception as exc:
            ctx.trace.append({'event': 'commit_failed', 'error': safe_error(exc)})
            event('提交失败', level=logging.ERROR, turn=ctx.turn_id, error=safe_error(exc),
                  receipts=[r.status for r in ctx.receipts])
            self.failed_commits[ctx.turn_id] = ctx
            # This is an observable recovery record, never re-run S9.
            return TurnResult(ctx.turn_id, 'commit_failed', trace_id=ctx.trace_id,
                              error='提交失败；发送可能已完成，不会自动重复发送。' + safe_error(exc))

    async def retry_commit(self, turn_id):
        ctx = self.failed_commits[turn_id]
        result = await self.run_stage(self.stages[-1], ctx.accepted, ctx)
        self.failed_commits.pop(turn_id)
        return TurnResult(turn_id, ctx.outcome, result, ctx.trace_id)
