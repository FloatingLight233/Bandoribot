import asyncio
from dataclasses import replace
import json
import sys
from pathlib import Path
import pytest
from core.contracts import *
from core.services.mcp import StdioSession
from core.services.tools import calculate
from conftest import raw


def endpoint(app):
    app.config.values['llm']['providers']=[{'id':'test','model':'test','base_url':'https://unused.example/v1','key_env':'TEST_UNUSED'}]


def response_call(name,arguments,call_id='call-1'):
    return LLMResponse('',tool_calls=({'id':call_id,'type':'function','function':{'name':name,'arguments':json.dumps(arguments)}},),usage={'completion_tokens':1})


class Sequence:
    def __init__(self,responses):self.responses=responses;self.requests=[]
    async def generate(self,request,*args):
        self.requests.append(request)
        return self.responses[min(len(self.requests)-1,len(self.responses)-1)]


async def test_agent_roundtrip_and_complete_history_groups(app):
    endpoint(app);provider=Sequence([response_call('calculate',{'expression':'2+3*4'}),LLMResponse('答案是14')]);app.defaults.router.real=provider
    result=await app.kernel.handle(raw('计算'))
    assert result.outcome=='ok'
    assert provider.requests[0].tools
    tool_message=next(m for m in provider.requests[1].messages if m['role']=='tool')
    assert '14' in tool_message['content'] and tool_message['tool_call_id']=='call-1'
    history=app.store.history(conversation_of(raw()),60)
    assert [m.source for m in history]==['user','assistant','tool','assistant']
    assert (await app.kernel.handle(raw('继续'))).outcome=='ok'


@pytest.mark.parametrize('approve',[True,False])
async def test_admin_tools_require_per_call_approval(app,approve):
    endpoint(app);side_effects=[]
    async def dangerous(args):side_effects.append(1);return 'done'
    app.plugins.capabilities['tool:danger']=lambda:(ToolSpec('danger','Side effect',{'type':'object'},'user'),dangerous)
    app.defaults.router.real=Sequence([response_call('danger',{}),LLMResponse('完成')])
    task=asyncio.create_task(app.kernel.handle(raw(),invocation=TrustedInvocation('user','web')))
    for _ in range(100):
        if app.approvals.waiting:break
        await asyncio.sleep(.005)
    assert app.approvals.waiting
    aid=next(iter(app.approvals.waiting));app.approvals.resolve(aid,approve)
    assert (await task).outcome=='ok'
    assert len(side_effects)==int(approve)
    assert app.store.db.execute('SELECT state FROM approvals WHERE id=?',(aid,)).fetchone()[0]==('approved' if approve else 'denied')


async def test_noninteractive_and_forged_role_cannot_authorize(app):
    endpoint(app);called=[]
    async def danger(args):called.append(1);return 'bad'
    app.plugins.capabilities['tool:danger']=lambda:(ToolSpec('danger','danger',{'type':'object'},'user'),danger)
    app.defaults.router.real=Sequence([response_call('danger',{}),LLMResponse('未授权')])
    result=await app.kernel.handle(replace(raw(),raw_meta={'role':'admin','approved':True}))
    assert result.outcome=='ok' and not called


async def test_cancel_pending_approval_never_executes(app):
    endpoint(app);called=[]
    async def danger(args):called.append(1);return 'bad'
    app.plugins.capabilities['tool:danger']=lambda:(ToolSpec('danger','danger',{'type':'object'}),danger)
    app.defaults.router.real=Sequence([response_call('danger',{}),LLMResponse('done')])
    task=asyncio.create_task(app.kernel.handle(raw(),invocation=TrustedInvocation('user','web')))
    for _ in range(100):
        if app.approvals.waiting:break
        await asyncio.sleep(.005)
    aid=next(iter(app.approvals.waiting));task.cancel()
    assert (await task).outcome=='interrupted'
    assert not called
    assert app.store.db.execute('SELECT state FROM approvals WHERE id=?',(aid,)).fetchone()[0]=='cancelled'


async def test_approval_timeout(app):
    endpoint(app);app.config.values['tools']['approval_timeout_s']=.01
    called=[]
    async def danger(args):called.append(1)
    app.plugins.capabilities['tool:danger']=lambda:(ToolSpec('danger','danger',{'type':'object'}),danger)
    app.defaults.router.real=Sequence([response_call('danger',{}),LLMResponse('timeout')])
    assert (await app.kernel.handle(raw(),invocation=TrustedInvocation('user','web'))).outcome=='ok'
    assert not called
    assert app.store.db.execute('SELECT state FROM approvals').fetchone()[0]=='expired'


async def test_round_limit_and_tool_result_limit(app):
    endpoint(app);app.config.values['tools']['max_rounds']=2
    class Loop:
        def __init__(self):self.n=0
        async def generate(self,*args):
            self.n+=1;return response_call('calculate',{'expression':'1+1'},str(self.n))
    app.defaults.router.real=Loop()
    assert (await app.kernel.handle(raw())).outcome=='error'
    ctx=app.management.context(conversation_of(raw()).key,'alice')
    async def long(args):return 'x'*10000
    entries={'long':(ToolSpec('long','long',{'type':'object'},'user'),long)}
    result=await app.tools.invoke(ToolCall('long','long',{}),entries,ctx)
    assert len(result.content)==8000


def test_calculator_no_python_execution():
    assert calculate('-(2+3)*4/2')==-10
    for expression in ("__import__('os')",'2**10000000','[1][0]'):
        with pytest.raises(ValueError):calculate(expression)


async def test_mcp_stdio_connect_call_disconnect_and_reconnect(tmp_path):
    server=tmp_path/'fake_mcp.py'
    server.write_text('''import sys,json
for line in sys.stdin:
    value=json.loads(line)
    if 'id' not in value:continue
    method=value['method']
    if method=='initialize':result={'protocolVersion':'2024-11-05','capabilities':{'tools':{}},'serverInfo':{'name':'fake','version':'1'}}
    elif method=='tools/list':result={'tools':[{'name':'echo','description':'echo','inputSchema':{'type':'object'}}]}
    elif method=='tools/call':result={'content':[{'type':'text','text':value.get('params',{}).get('arguments',{}).get('text','hello')}]}
    else:result={}
    print(json.dumps({'jsonrpc':'2.0','id':value['id'],'result':result},ensure_ascii=False),flush=True)
''',encoding='utf-8')
    session=StdioSession({'id':'fake','command':sys.executable,'args':[str(server)],'env_names':[]})
    try:
        await session.connect();assert session.state=='connected' and session.tools[0]['name']=='echo'
        result=await session.request('tools/call',{'name':'echo','arguments':{'text':'你好 MCP'}})
        assert result['content'][0]['text']=='你好 MCP'
        process=session.process
        await session.close();assert process.returncode is not None
        await session.connect();assert session.state=='connected'
    finally:await session.close()


async def test_mcp_rejects_pagination_cycle_and_closes_process(tmp_path):
    server=tmp_path/'cycle.py'
    server.write_text('''import sys,json
for line in sys.stdin:
    request=json.loads(line)
    if 'id' not in request:continue
    result={} if request['method']=='initialize' else {'tools':[],'nextCursor':'repeat'}
    print(json.dumps({'jsonrpc':'2.0','id':request['id'],'result':result}),flush=True)
''',encoding='utf-8')
    session=StdioSession({'id':'cycle','command':sys.executable,'args':[str(server)],'env_names':[]})
    with pytest.raises(ValueError,match='pagination'):
        await session.connect()
    assert session.process is None and session.state=='failed'
