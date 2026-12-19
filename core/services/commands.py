"""Exact slash dispatch. Command replies use the normal delivery/history pipeline."""
import inspect
import json
import re
import unicodedata
from copy import copy
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

from core.contracts import ConversationKey, PublicError, PersonaText, PersonaRender, SubjectSnapshot, plain
from core.observability import safe_error


class TaskPort:
    """Turn-bound extension facade: mutations are staged until the turn commits."""
    def __init__(self, service, ctx, plugin_id, read_only=False):
        self._service, self._ctx, self._plugin_id = service, ctx, plugin_id
        self._read_only = read_only

    @property
    def operation_id(self):
        return self._ctx.turn_id + ':' + self._ctx.state.get('tool_operation_id', 'command')

    def register(self, capability, payload, *, operation_id, target=None, title='工具任务'):
        if self._read_only: raise PublicError('只读工具不能登记任务')
        if not capability.startswith('task:' + self._plugin_id + ':'):
            raise PublicError('只能登记本插件的任务来源')
        return self._service.register_task(self._ctx, capability, payload,
            operation_id=operation_id, target=target, title=title)

    def list(self):
        return self._service.listing(self._service.principal(self._ctx))


class CommandService:
    def __init__(self, runtime):
        self.runtime = runtime
        self.validate(runtime.plugins.capabilities)
        runtime.store.db.execute('CREATE TABLE IF NOT EXISTS command_executions(input_key TEXT PRIMARY KEY,result TEXT NOT NULL)')
        if 'fallback' not in {r['name'] for r in runtime.store.db.execute('PRAGMA table_info(command_executions)')}:
            runtime.store.db.execute("ALTER TABLE command_executions ADD COLUMN fallback TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def validate(capabilities):
        names = {'help', 'persona', 'task'}
        result = {}
        for key, factory in capabilities.items():
            if not key.startswith('command:'): continue
            spec, handler = factory()
            spec = plain(spec)
            spec = {**spec, '_plugin_id': key.split(':')[1], '_canonical': key.split(':', 1)[1]}
            canonical = key.split(':', 1)[1]
            if not inspect.iscoroutinefunction(handler): raise ValueError('Command handler must be async')
            for name in [canonical, *spec.get('aliases', [])]:
                if not re.fullmatch(r'[A-Za-z0-9_:-]{1,100}', name) or name in names:
                    raise ValueError('Command name or alias conflict: ' + name)
                names.add(name); result[name] = (spec, handler)
        return result

    def catalog(self):
        restricted = {s.lstrip('/') for s in self.runtime.config.values['admin_commands']}
        descriptions = {'help': '指令帮助', 'persona': 'list 或 [会话ID] <人设名称、ID 或 reset>（指定会话仅限管理员）',
                        'task': '<自然语言描述> — 强制创建任务\n/task list | show <ID> | pause/resume/cancel <ID>\n/task update <ID> <自然语言修改要求>\n/task discard — 放弃当前待补充请求'}
        entries = {name: ({'description': desc}, None) for name, desc in descriptions.items()}
        entries.update(self.validate(self.runtime.plugins.capabilities))
        locked = {spec.get('_canonical', name) for name, (spec, _) in entries.items() if name in restricted or spec.get('admin')}
        return {name: ({**spec, '_required': bool(spec.get('admin')), 'admin': spec.get('_canonical', name) in locked}, fn) for name, (spec, fn) in entries.items()}

    def pending(self, ctx, payload):
        ctx.state.setdefault('command_pending_ops', []).append(dict(
            owner=self.runtime.tasks.principal(ctx)['id'], conversation=ctx.conversation.key, payload=payload))

    def command_text(self, message, ctx):
        """Commands must start the text or immediately follow bot addressing."""
        text=message.text.strip()
        if message.modality=='audio_transcription':return text
        masked=re.sub(r'```[\s\S]*?(?:```|$)|`[^`\n]*`|“[^”]*”|「[^」]*」|‘[^’]*’|"[^"\n]*"|https?://\S+|(?m:^[ \t]*>[^\n]*)',
                      lambda match:' '*len(match.group()),text)
        prefixes=set(ctx.config.values['trigger']['prefixes'])
        triggers={*ctx.persona.trigger_names,*prefixes}
        names={ctx.persona.name,*ctx.persona.aliases,*ctx.persona.trigger_names}
        tokens={t for t in triggers if t}
        tokens.update('@'+n for n in names if n)
        bot_ids={ctx.config.values['bot_user_id'],str(ctx.raw.raw_meta.get('self_id',''))}
        names.update(bot_ids)
        tokens.update('@'+n for n in bot_ids if n)
        def separator(char):
            return char.isspace() or char in "～~" or (unicodedata.category(char).startswith('P') and char not in '/`\"\'“”‘’「」『』>')
        for found in re.finditer(r'/[A-Za-z0-9_:-]+(?=\s|$)',masked):
            offset=found.start()
            if offset==0:return text
            end=offset
            ends=[end]
            while end and separator(text[end-1]):
                end-=1
                ends.append(end)
            for token in sorted(tokens,key=len,reverse=True):
                for end in ends:
                    start=end-len(token)
                    if start>=0 and text[start:end].casefold()==token.casefold() and masked[start:end]==text[start:end]:
                        if token in prefixes and token not in ctx.persona.trigger_names and text[:start].strip():continue
                        if start and token[0].isascii() and token[0].isalnum() and (text[start-1].isascii() and (text[start-1].isalnum() or text[start-1]=='_')):continue
                        return text[offset:]
            # Textual @ mentions may include a space after @; accept full-width @ too.
            for name in sorted(names,key=len,reverse=True):
                for end in ends:
                    start=end-len(name)
                    if start<0 or text[start:end].casefold()!=name.casefold() or masked[start:end]!=text[start:end]:continue
                    at_end=start
                    while at_end and text[at_end-1].isspace():at_end-=1
                    if at_end and text[at_end-1] in ('@','＠'):
                        at_start=at_end-1
                        if at_start==0 or not (text[at_start-1].isalnum() or text[at_start-1]=='_'):
                            return text[offset:]
            # Platform @ segments have no text; adapters record their text offsets.
            for position in ctx.raw.raw_meta.get('bot_mention_offsets',()):
                if type(position) is int and position>=0:
                    # Offset counts literal text before the mention. Strip only text
                    # removed from that prefix, not whitespace following the mention.
                    prefix=message.text[:position]
                    adjusted=position-(len(prefix)-len(prefix.lstrip()))
                    if adjusted<=offset and all(separator(c) for c in text[max(0,adjusted):offset]):
                        return text[offset:]
        return None

    async def dispatch(self, message, ctx):
        command_text=self.command_text(message,ctx)
        if command_text is not None and command_text!=message.text.strip():
            ctx.trace.append({'event':'command.extract','original':message.text,'command_text':command_text})
            message=replace(message,text=command_text)
        input_key=self.runtime.store.input_key(ctx.raw)
        cached=self.runtime.store.db.execute('SELECT result,fallback FROM command_executions WHERE input_key=?',(input_key,)).fetchone()
        if cached:
            ctx.state.update(command_executed=True,command_result=cached['result'],command_reply_fallback=cached['fallback'] or '指令已处理。',
                             command_hide_receipt=bool(cached['fallback'] and cached['fallback']!=cached['result']))
            ctx.trace.append({'event':'command.execute','execution_persona':'','recovered':True,'result':cached['result']})
            return cached['result']
        neutral=copy(ctx)
        neutral.persona=PersonaText('command_executor','指令执行器','1','')
        neutral.hooks=()
        neutral.state=dict(ctx.state)
        neutral.state.update(persona_render=PersonaRender('command_executor','指令执行器','1','legacy',''),
                             subject=SubjectSnapshot(),subject_block='',task_intents=[],command_pending_ops=[])
        result=await self._dispatch(message,neutral,allow_command=command_text is not None)
        if result is None:return None
        fallback=result
        if not ctx.state['is_current']():
            import asyncio
            raise asyncio.CancelledError()
        # Explicit commands execute before persona expression. A refused, failed or
        # cancelled expression must never undo an already authorized command.
        try:
            with self.runtime.store.transaction():
                self.runtime.tasks.commit(neutral)
                intents=neutral.state.get('task_intents',[])
                if intents:
                    fallback={'create':'任务已安排。','update':'任务安排已更新。','pause':'任务已暂停。',
                              'resume':'任务已恢复。','cancel':'任务已取消。'}[intents[-1]['operation']]
                binding=neutral.state.get('persona_binding')
                target=neutral.state.get('persona_target', ctx.conversation.key)
                if binding=='reset':
                    self.runtime.store.db.execute("DELETE FROM persona_bindings WHERE scope='conversation' AND scope_key=?",(target,))
                elif binding is not None:
                    self.runtime.store.db.execute('INSERT OR REPLACE INTO persona_bindings VALUES(?,?,?,?)',
                        ('conversation',target,binding.id,binding.version))
                self.runtime.store.audit('command.execute',{'turn_id':ctx.turn_id,'result':result,
                    'intents':neutral.state.get('task_intents',[]),'execution_persona':''})
                self.runtime.store.db.execute('INSERT INTO command_executions(input_key,result,fallback) VALUES(?,?,?)',
                    (input_key,result.replace('（本轮提交后生效）','（已提交）'),fallback))
        except PublicError as exc:result=fallback=exc.public_message
        result=result.replace('（本轮提交后生效）','（已提交）')
        ctx.state.update(command_executed=True,command_result=result,command_reply_fallback=fallback,
                         command_hide_receipt=fallback!=result)
        ctx.trace.append({'event':'command.execute','execution_persona':'','reply_persona':ctx.persona.id,
                          'intents':plain(neutral.state.get('task_intents',[])),'result':result})
        return result

    async def _dispatch(self, message, ctx, *, allow_command=True):
        if message.modality == 'audio_transcription':
            return None
        text = message.text.strip()
        who = self.runtime.tasks.principal(ctx)
        existing = self.runtime.store.db.execute('SELECT payload FROM command_pending WHERE owner=? AND conversation=?',
                                                (who['id'], ctx.conversation.key)).fetchone()
        if not allow_command or not text.startswith('/'):
            if existing and not who['admin'] and self.catalog()['task'][0]['admin']:
                return '此命令仅限管理员'
            if existing:
                pending = json.loads(existing[0])
                pending['description'] += '\n补充说明：' + text
                return await self.create(pending, ctx)
            return None
        # Split tabs/newlines as well, without matching /personality as /persona.
        parts = text.split(maxsplit=1)
        name, argument = parts[0][1:], parts[1] if len(parts) > 1 else ''
        ctx.trace.append({'event': 'command', 'name': name, 'argument': argument})
        old_intents = list(ctx.state.get('task_intents', []))
        old_pending = list(ctx.state.get('command_pending_ops', []))
        try:
            commands = self.catalog()
            entry = commands.get(name)
            if entry and entry[0]['admin'] and not who['admin']:
                raise PublicError('此命令仅限管理员')
            if name == 'help':
                return '\n'.join('/' + n + ' — ' + str(spec.get('description', ''))
                                 for n, (spec, _) in commands.items() if who['admin'] or not spec['admin'])
            if name == 'persona':
                if not argument or argument == 'list':
                    return '\n'.join(p['id'] + ' · ' + p['name'] for p in self.runtime.personas.listing())
                prefix = ''
                fields = argument.split(maxsplit=1)
                if re.fullmatch(r'[^:]+:(group|private):.+', fields[0]):
                    if not who['admin']:
                        raise PublicError('指定会话仅限管理员')
                    if len(fields) != 2:
                        raise PublicError('用法：/persona 会话ID 人设名称或reset')
                    policy_id, argument = fields
                    matches = []
                    for row in self.runtime.store.conversations():
                        try:
                            conv = ConversationKey(*json.loads(row['key']))
                            if conv.tenant_id == ctx.conversation.tenant_id and conv.policy_id == policy_id:
                                matches.append(row['key'])
                        except (TypeError, ValueError, AttributeError):
                            continue  # Legacy rows can have unstructured keys.
                    if len(matches) != 1:
                        raise PublicError('目标会话不存在或不唯一，请核对会话 ID')
                    ctx.state['persona_target'] = matches[0]
                    prefix = '会话 ' + policy_id + ' '
                if argument in ('reset', '跟随默认人设'):
                    ctx.state['persona_binding'] = 'reset'
                    return prefix + '已切换为默认人设，下一轮生效。'
                try:
                    persona = self.runtime.personas.resolve(argument)
                except ValueError:
                    raise PublicError('未知人设，请使用 /persona list 查看可用人设')
                ctx.state['persona_binding'] = persona
                return prefix + '已切换为' + persona.name + '，下一轮生效。'
            if name == 'task': return await self.task(argument, ctx)
            if entry:
                spec, fn = entry
                import asyncio
                async with asyncio.timeout(min(60, max(.1, float(spec.get('timeout_s', 30))))):
                    result = await fn({'argument': argument, 'turn_id': ctx.turn_id,
                        'actor': plain(ctx.actor), 'conversation': plain(ctx.conversation)}, TaskPort(self.runtime.tasks, ctx, spec['_plugin_id']))
                if not isinstance(result, str) or not result.strip(): raise PublicError('插件命令未返回回复文本')
                return result
            return '未知指令，请使用 /help 查看可用指令。'
        except PublicError as exc:
            ctx.state['task_intents'],ctx.state['command_pending_ops']=old_intents,old_pending
            return exc.public_message
        except Exception as exc:
            ctx.state['task_intents'],ctx.state['command_pending_ops']=old_intents,old_pending
            ctx.trace.append({'event': 'command.error', 'name': name, 'error': safe_error(exc)})
            return '指令执行失败，请检查参数或查看 trace。'

    async def task(self, argument, ctx):
        service, who = self.runtime.tasks, self.runtime.tasks.principal(ctx)
        parts = argument.split(maxsplit=2)
        if not parts: return '用法：/task <任务描述>；管理指令见 /help。'
        op = parts[0]
        if op == 'discard':
            self.pending(ctx, None)
            return '已放弃待补充的任务请求。'
        if op == 'list':
            return json.dumps([{k: i[k] for k in ('id','title','state','target','next_run','remaining')} for i in service.listing(who)], ensure_ascii=False, indent=2)
        if op in ('show','pause','resume','cancel','update'):
            if len(parts) < 2: raise PublicError('请提供任务 ID')
            task_id = parts[1]
            item = service.get(task_id, who)
            if op == 'show': return json.dumps(item, ensure_ascii=False, indent=2)
            if op == 'update':
                if len(parts) < 3: raise PublicError('请提供修改要求')
                if item['task_type'] != 'scheduled':
                    service.prepare(ctx, 'update', task_id=task_id, plan=json.loads(parts[2]),
                                    operation_id=ctx.turn_id + ':command', expected_version=item['version'])
                    return '已提交任务修改，来源工具将处理变更。'
                return await self.create(dict(description='修改原计划：' + json.dumps(item['payload'], ensure_ascii=False) + '\n修改要求：' + parts[2],
                                              operation='update', task_id=task_id, expected_version=item['version']), ctx)
            service.prepare(ctx, op, task_id=task_id, operation_id=ctx.turn_id + ':command', expected_version=item['version'])
            return {'pause':'已暂停','resume':'已恢复','cancel':'已取消'}[op] + '任务 ' + task_id + '（本轮提交后生效）。'
        description = argument[len('create '):] if op == 'create' else argument
        return await self.create(dict(description=description, operation='create'), ctx)

    async def create(self, request, ctx):
        try:
            parsed = await self.runtime.tasks.parse(request['description'], ctx)
            if parsed.get('clarification'):
                self.pending(ctx, request)
                return parsed['clarification'] + '\n可直接补充说明，或用 /task discard 放弃。'
            kwargs = dict(plan=parsed['plan'], operation_id=ctx.turn_id + ':command')
            if request['operation'] == 'update':
                kwargs.update(task_id=request['task_id'], expected_version=request['expected_version'])
            result = self.runtime.tasks.prepare(ctx, request['operation'], **kwargs)
            self.pending(ctx, None)
            at = datetime.fromtimestamp(result['first_run_at'], ZoneInfo(self.runtime.tasks.settings['timezone'])).isoformat()
            target = self.runtime.tasks.target(parsed['plan'].get('target'), ctx)
            return (f"任务 {result['id']} 已安排（本轮提交后生效）。\n首次：{at}\n"
                    f"次数：{result['count']}；间隔：{result['interval_min_s']}–{result['interval_max_s']} 秒\n"
                    f"目标：{ConversationKey(**target).policy_id}")
        except PublicError as exc:
            self.pending(ctx, request)
            return exc.public_message + '\n请补充必要信息，或用 /task discard 放弃。'
