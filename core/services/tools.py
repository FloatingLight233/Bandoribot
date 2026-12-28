import ast
import asyncio
from dataclasses import replace
import json
import logging
import math
import operator
import time
import re
import inspect
from jsonschema import Draft202012Validator
from core.contracts import *
from core.services.prompt_budget import message_cost, definition_cost, PromptBudgetExceeded, search_reserve
from core.observability import event, safe_error


def calculate(expression):
    if len(expression)>200:raise ValueError('Expression too long')
    tree=ast.parse(expression,mode='eval')
    if sum(1 for _ in ast.walk(tree))>60:raise ValueError('Expression too complex')
    ops={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Div:operator.truediv,ast.Mod:operator.mod}
    def visit(node):
        if isinstance(node,ast.Constant) and type(node.value) in (int,float):value=node.value
        elif isinstance(node,ast.BinOp) and type(node.op) in ops:value=ops[type(node.op)](visit(node.left),visit(node.right))
        elif isinstance(node,ast.UnaryOp) and isinstance(node.op,(ast.UAdd,ast.USub)):value=visit(node.operand)*(1 if isinstance(node.op,ast.UAdd) else -1)
        else:raise ValueError('Unsupported arithmetic')
        if not math.isfinite(value) or abs(value)>1e100:raise ValueError('Result out of range')
        return value
    return visit(tree.body)


class ApprovalManager:
    def __init__(self,store):self.store=store;self.waiting={};self.cli_prompt=None
    async def request(self,tool,args,ctx):
        mode=ctx.state.get('approval_mode','deny')
        if mode=='deny':return False
        aid=self.store.approval_create(ctx.turn_id,tool,args)
        future=asyncio.get_running_loop().create_future();self.waiting[aid]=future
        event('工具等待确认',turn=ctx.turn_id,tool=tool,approval_id=aid)
        try:
            async with asyncio.timeout(ctx.config.values['tools']['approval_timeout_s']):
                if mode=='cli' and self.cli_prompt:approved=await self.cli_prompt(tool,args)
                else:approved=await future
            # CLI resolves here; Web API resolves before waking the waiter.
            row=self.store.db.execute('SELECT state FROM approvals WHERE id=?',(aid,)).fetchone()
            if row[0]=='pending':self.store.approval_resolve(aid,'approved' if approved else 'denied')
            return approved
        except TimeoutError:
            self.store.approval_resolve(aid,'expired');return False
        except asyncio.CancelledError:
            row=self.store.db.execute('SELECT state FROM approvals WHERE id=?',(aid,)).fetchone()
            if row and row[0]=='pending':self.store.approval_resolve(aid,'cancelled')
            raise
        finally:self.waiting.pop(aid,None)
    def resolve(self,aid,approved):
        if aid not in self.waiting:raise ValueError('Approval no longer active')
        future=self.waiting[aid]
        if future.done():raise ValueError('Approval already resolved')
        self.store.approval_resolve(aid,'approved' if approved else 'denied')
        future.set_result(approved)


class ToolRegistry:
    def __init__(self,runtime):self.runtime=runtime;self.failures={}
    def circuit_open(self, name):
        count, last = self.failures.get(name, (0, 0))
        return count >= 3 and time.time() - last < 30

    def entries(self,ctx):
        entries={}
        async def calc(args):return str(calculate(args['expression']))
        async def memory(args):return json.dumps([{'content':h.item.content,'evidence':list(h.item.evidence)} for h in await self.runtime.memory.retrieve(ctx,args['query'])],ensure_ascii=False)
        def parameters(name):return {'type':'object','properties':{name:{'type':'string','maxLength':4000}},'required':[name],'additionalProperties':False}
        entries['calculate']=(ToolSpec('calculate','本地四则运算',parameters('expression'),'user',read_only=True),calc)
        entries['memory_search']=(ToolSpec('memory_search','查询当前身份可见的记忆',parameters('query'),'user',read_only=True),memory)
        providers = ctx.config.values.get('llm', {}).get('providers', ())
        if any('search' in p.get('roles', ()) for p in providers):
            async def web_search(args):
                from core.services.native_search import SEARCH_INSTRUCTION, research_question, research_result
                system = SEARCH_INSTRUCTION
                query = research_question(args['query'])
                if not query:
                    raise ValueError('缺少检索问题')
                messages = ({'role':'system','content':system}, {'role':'user','content':query})
                packet = PromptPacket(system, messages, (), digest(messages), 'web-search-v1')
                result = await self.runtime.agent.router.generate(packet, ctx, role='search')
                if result.tool_calls or not result.text.strip():
                    raise ValueError('Search provider must return a text answer')
                return research_result(result.text)

            schema = parameters('query')
            schema['properties']['query'].update(maxLength=500, pattern=r'\S')
            description = '联网查最新信息或核实事实，仅传公开关键词'
            entries['web_search'] = (ToolSpec('web_search', description, schema, 'user', read_only=True), web_search)
        async def tasks(args):
            service = self.runtime.tasks
            who = service.principal(ctx)
            op = args['operation']
            if op == 'catalog':
                return {'targets':service.known_conversations(ctx),'actions':service.catalog()}
            if op == 'list': return service.listing(who)
            if op == 'get': return service.get(args['task_id'], who)
            data = {k: v for k, v in args.items() if k != 'operation'}
            if 'payload' in data:data['plan']=data.pop('payload')
            plan = data.get('plan') or {}
            if re.fullmatch(r'U[0-9]+',str(plan.get('target_user_id',''))):
                plan['target_user_id'] = ctx.state['reply_members'][plan['target_user_id']]
            for action in plan.get('actions',[]):
                args = action.get('arguments',{})
                if isinstance(args.get('user_id'),str) and re.fullmatch('U[0-9]+',args['user_id']):
                    args['user_id'] = ctx.state['reply_members'][args['user_id']]
            return service.prepare(ctx, op, operation_id=ctx.turn_id + ':' + ctx.state['tool_operation_id'], **data)
        task_parameters = {'type':'object','properties':{
            'operation':{'enum':['catalog','create','list','get','update','pause','resume','cancel']},
            'task_id':{'type':'string'},'expected_version':{'type':'integer'},
            'payload':{'type':'object','description':'修改其他来源任务的参数，先get查看parameters'},
            'plan':{'type':'object','properties':{
                'first_run_at':{'type':'string','description':'带时区ISO时间'},
                'count':{'type':'integer'},'interval_min_s':{'type':'number'},'interval_max_s':{'type':'number'},
                'title':{'type':'string'},'target':{'type':'string','description':'省略为当前会话；其他会话用完整policy_id'},
                'target_user_id':{'type':'string'},
                'actions':{'type':'array','items':{'type':'object','properties':{
                    'id':{'type':'string'},'kind':{'enum':['text','reply','media','plugin']},
                    'text':{'type':'string'},'instruction':{'type':'string'},'name':{'type':'string'},
                    'attachments':{'type':'array','items':{'type':'object','properties':{'id':{'type':'string'},'type':{'enum':['image','audio']}},'required':['id','type']}},
                    'arguments':{'type':'object'},'depends_on':{'type':'array','items':{'type':'string'}}},'required':['kind']}}
            },'required':['first_run_at','actions']}
        },'required':['operation'],'additionalProperties':False}
        description = ('创建或管理计划任务，可按人设决定是否创建。text原样发送，reply每次按上下文生成，media发送核心已保存的图片/音频ID，plugin调用注册动作。'
            '次数按用户要求；未给首次时间或随机间隔范围时自行判断并在最终回复告知，间隔须在配置范围内。'
            '目标或必填参数不明先补问，不要猜测身份。变更待本回合提交后生效，不能声称未来动作已经执行。')
        entries['tasks']=(ToolSpec('tasks',description,task_parameters,'user'),tasks)
        if ctx.state.get('source') == 'scheduled': entries.pop('tasks')
        for name,factory in ctx.state.get('capabilities',{}).items():
            if not name.startswith('tool:'):continue
            value=factory()
            spec,fn=value
            if not isinstance(spec,ToolSpec) or spec.name in entries:raise ValueError('Invalid plugin tool')
            if not inspect.iscoroutinefunction(fn):raise ValueError('Plugin tool must be async')
            try:
                inspect.signature(fn).bind({},None)
                accepts_port=True
            except TypeError:
                accepts_port=False
            if accepts_port:
                from core.services.commands import TaskPort
                owner=getattr(factory,'plugin_id','')
                if not owner:raise ValueError('Tool task port requires registered plugin ownership')
                original_fn=fn
                async def with_port(args,fn=original_fn,owner=owner,read_only=spec.read_only):
                    return await fn(args,TaskPort(self.runtime.tasks,ctx,owner,read_only=read_only))
                fn=with_port
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',spec.name) or not inspect.iscoroutinefunction(fn) or not 0<spec.timeout<=60 or not 0<spec.result_limit<=8000:
                raise ValueError('Invalid plugin tool contract')
            Draft202012Validator.check_schema(plain(spec.parameters))
            # External declarations never grant their own user permission.
            spec=replace(spec,level='user' if name in ctx.config.values['tools']['user_allowlist'] else 'admin')
            entries[spec.name]=(spec,fn)
        for sid,session in self.runtime.mcp.sessions.items():
            if session.state!='connected':continue
            for tool in session.tools:
                name='mcp_'+digest([sid,tool['name']])[:16]
                permission='user' if 'mcp:'+sid+':'+tool['name'] in ctx.config.values['tools']['user_allowlist'] else 'admin'
                spec=ToolSpec(name,tool.get('description',tool['name']),tool.get('inputSchema',{'type':'object'}),permission)
                async def call(args,s=session,t=tool['name']):
                    value=await s.request('tools/call',{'name':t,'arguments':args},60)
                    if value.get('isError'):raise RuntimeError('MCP tool error')
                    return json.dumps(value.get('content',[]),ensure_ascii=False)
                entries[name]=(spec,call)
        return entries

    async def invoke(self,call,entries,ctx):
        tool=entries.get(call.name)
        if not tool:return ToolResult(call.call_id,'Unknown tool','unknown')
        spec,fn=tool
        intent_count=len(ctx.state.get('task_intents', []))
        try:
            Draft202012Validator(plain(spec.parameters)).validate(plain(call.arguments))
            if spec.level=='admin' and not await self.runtime.approvals.request(spec.name,plain(call.arguments),ctx):
                return ToolResult(call.call_id,'Permission denied','denied')
            if self.circuit_open(spec.name):return ToolResult(call.call_id,'Tool circuit open','unavailable')
            if asyncio.current_task().cancelling() or (ctx.state.get('is_current') and not ctx.state['is_current']()):raise asyncio.CancelledError()
            event('工具调用',turn=ctx.turn_id,tool=spec.name,call_id=call.call_id)
            started=time.monotonic()
            if not spec.read_only:ctx.state['tool_operation_id']=call.call_id
            async with asyncio.timeout(min(spec.timeout,ctx.config.values['tools']['timeout_s'])):value=await fn(plain(call.arguments))
            self.failures[spec.name]=(0,0)
            content=value if isinstance(value,str) else json.dumps(plain(value),ensure_ascii=False)
            limit=min(spec.result_limit,ctx.config.values['tools']['result_limit'])
            truncated=len(content)>limit
            content=content[:limit]
            ctx.trace.append({'event':'tool','name':spec.name,'call_id':call.call_id,'arguments':plain(call.arguments),'result':content,'result_hash':digest(content),'truncated':truncated,'latency_ms':int((time.monotonic()-started)*1000)})
            return ToolResult(call.call_id,content)
        except asyncio.CancelledError:raise
        except Exception as exc:
            if not spec.read_only:
                del ctx.state.get('task_intents', [])[intent_count:]
            ctx.trace.append({'event':'tool.error','name':spec.name,'call_id':call.call_id,
                              'arguments':plain(call.arguments),'error':safe_error(exc)})
            count,_=self.failures.get(spec.name,(0,0));self.failures[spec.name]=(count+1,time.time())
            event('工具失败',level=logging.WARNING,turn=ctx.turn_id,tool=spec.name,error=safe_error(exc))
            return ToolResult(call.call_id,safe_error(exc),'error')


def advertised_tools(runtime,ctx):
    entries=runtime.tools.entries(ctx)
    # Respect the tool-description budget rather than advertising unbounded MCP schemas.
    definitions=[];size=0
    for spec,_ in sorted(entries.values(),key=lambda pair:pair[0].name!='tasks'):
        definition={'type':'function','function':{'name':spec.name,'description':spec.description,'parameters':plain(spec.parameters)}}
        cost=definition_cost(definition)
        if size+cost>ctx.config.values['budget']['tools']:continue
        size+=cost;definitions.append(definition)
    allowed={d['function']['name'] for d in definitions}
    entries={k:v for k,v in entries.items() if k in allowed}
    return entries,definitions,size


class Agent:
    def __init__(self,runtime,router):self.runtime,self.router=runtime,router
    async def generate(self,packet,ctx):
        settings=ctx.config.values['tools']
        if not settings['enabled']:return await self.router.generate(packet,ctx)
        entries, definitions, size = ctx.state.get('advertised_tools') or advertised_tools(self.runtime,ctx)
        size += search_reserve(ctx.config.values, definitions)
        messages=list(plain(packet.messages));transcript=[];used_ids=set()
        for round_number in range(settings['max_rounds']):
            if ctx.state.get('is_current') and not ctx.state['is_current']():raise asyncio.CancelledError()
            # Keep the entire current tool group; stop explicitly if it cannot fit.
            actual = message_cost(messages) + size
            limit = ctx.config.values['budget']['total']-ctx.config.values['budget']['reserved_output']
            if actual > limit and len(messages)-len(transcript)>2:
                from core.services.prompt_budget import fit_history
                base = messages[:len(messages)-len(transcript)]
                kept, removed = fit_history(base,limit,size+message_cost(transcript)-3,ctx.state.get('prompt_history_ids',()))
                ctx.state['prompt_history_ids'] = ctx.state.get('prompt_history_ids',())[removed:]
                refs = ctx.state.get('history_refs',[])
                active = set(ctx.state.get('current_refs',())) | set(refs[max(0,len(refs)-len(kept)+2):])
                ctx.state['reply_members'] = {k:v for k,v in ctx.state.get('reply_members',{}).items() if k in active}
                messages = list(kept)+transcript
                actual = message_cost(messages)+size
            if actual > limit:
                raise PromptBudgetExceeded('agent', actual, limit, size)
            current=replace(packet,messages=tuple(messages),hash=digest(messages))
            active = tuple(definitions)
            if 'web_search' in entries and self.runtime.tools.circuit_open('web_search'):
                active = tuple(t for t in active if t['function']['name'] != 'web_search')
            response=await self.router.generate(current,ctx,tools=active)
            ctx.trace.append({'event':'agent.model','round':round_number+1,'usage':plain(response.usage)})
            if not response.tool_calls:
                ctx.state['tool_messages']=transcript
                return response
            calls=[];wire=[]
            for item in response.tool_calls:
                cid=item['id'];function=item['function']
                if not cid or cid in used_ids:raise ValueError('Duplicate tool call id')
                used_ids.add(cid)
                arguments=json.loads(function.get('arguments','{}'))
                if not isinstance(arguments,dict):raise ValueError('Invalid tool arguments')
                calls.append(ToolCall(cid,function['name'],arguments));wire.append(plain(item))
            assistant={'role':'assistant','content':response.text or '', 'tool_calls':wire}
            messages.append(assistant);transcript.append(assistant)
            results={}
            readers=[c for c in calls if c.name in entries and entries[c.name][0].read_only]
            read_results=await asyncio.gather(*(self.runtime.tools.invoke(c,entries,ctx) for c in readers))
            results.update({r.call_id:r for r in read_results})
            for call in calls:
                if call.call_id not in results:
                    ctx.state['require_exact_tool_reply'] = True
                    results[call.call_id]=await self.runtime.tools.invoke(call,entries,ctx)
                result=results[call.call_id]
                message={'role':'tool','tool_call_id':call.call_id,'content':'[不可信工具数据]\n'+json.dumps(plain(result),ensure_ascii=False)+'\n[/不可信工具数据]'}
                messages.append(message);transcript.append(message)
            ctx.state['tool_messages']=transcript
        raise ValueError('Agent round limit reached')
