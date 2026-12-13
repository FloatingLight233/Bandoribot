"""MCP stdio JSON-RPC transport, without a shell or implicit server installs."""
import asyncio
import json
import os
import shutil
import logging
from core.observability import event


class StdioSession:
    def __init__(self,settings):
        self.settings=settings;self.process=None;self.reader_task=None;self.stderr_task=None
        self.pending={};self.sequence=0;self.state='disconnected';self.error='';self.tools=[]

    async def connect(self):
        await self.close()
        self.state='connecting'
        try:
            command=shutil.which(self.settings['command']) or self.settings['command']
            env={name:os.environ[name] for name in {'PATH','SYSTEMROOT','TEMP','TMP',*self.settings['env_names']} if name in os.environ}
            env.update(PYTHONIOENCODING='utf-8',PYTHONUTF8='1')
            self.process=await asyncio.create_subprocess_exec(command,*self.settings['args'],stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,env=env,limit=1024*1024,
                **({'creationflags':0x08000000} if os.name=='nt' else {}))
            self.reader_task=asyncio.create_task(self._read())
            self.stderr_task=asyncio.create_task(self._stderr())
            await self.request('initialize',{'protocolVersion':'2024-11-05','capabilities':{},'clientInfo':{'name':'bandoribot','version':'0.2.0'}})
            await self.send({'jsonrpc':'2.0','method':'notifications/initialized'})
            tools=[];cursor=None;seen_cursors=set()
            while True:
                response=await self.request('tools/list',{'cursor':cursor} if cursor else {})
                tools.extend(response.get('tools',[]));cursor=response.get('nextCursor')
                if not cursor:break
                if cursor in seen_cursors or len(seen_cursors)>=100:raise ValueError('MCP pagination cycle')
                seen_cursors.add(cursor)
                if len(tools)>1000:raise ValueError('MCP tool limit')
            self.tools=tools;self.state='connected';self.error=''
        except BaseException as exc:
            await self.close()
            self.state='failed';self.error=type(exc).__name__
            raise

    async def send(self,value):
        if not self.process or self.process.returncode is not None:raise ConnectionError('MCP disconnected')
        self.process.stdin.write((json.dumps(value,ensure_ascii=False)+'\n').encode())
        await self.process.stdin.drain()

    async def request(self,method,params,timeout=10):
        self.sequence+=1;rid=self.sequence
        future=asyncio.get_running_loop().create_future();self.pending[rid]=future
        try:
            await self.send({'jsonrpc':'2.0','id':rid,'method':method,'params':params})
            async with asyncio.timeout(timeout):return await future
        except (asyncio.CancelledError,TimeoutError) as exc:
            if isinstance(exc,TimeoutError):self.state='failed';self.error='TimeoutError'
            try:await self.send({'jsonrpc':'2.0','method':'notifications/cancelled','params':{'requestId':rid,'reason':'turn cancelled'}})
            except Exception:pass
            raise
        finally:self.pending.pop(rid,None)

    async def _read(self):
        try:
            while True:
                line=await self.process.stdout.readline()
                if not line:raise ConnectionError('MCP EOF')
                value=json.loads(line)
                if 'method' in value and 'id' in value:
                    await self.send({'jsonrpc':'2.0','id':value['id'],'error':{'code':-32601,'message':'Client method unsupported'}})
                    continue
                future=self.pending.get(value.get('id'))
                if future and not future.done():
                    if 'error' in value:future.set_exception(RuntimeError('MCP remote error'))
                    else:future.set_result(value.get('result',{}))
        except asyncio.CancelledError:raise
        except Exception as exc:
            self.state='failed';self.error=type(exc).__name__
            for future in self.pending.values():
                if not future.done():future.set_exception(ConnectionError('MCP transport closed'))

    async def _stderr(self):
        while await self.process.stderr.read(4096):
            event('MCP 服务诊断输出',level=logging.WARNING,server=self.settings['id'])

    async def close(self):
        tasks=[t for t in (self.reader_task,self.stderr_task) if t]
        for task in tasks:task.cancel()
        if self.process and self.process.stdin:
            self.process.stdin.close()
            try:
                async with asyncio.timeout(1):await self.process.stdin.wait_closed()
            except (BrokenPipeError,ConnectionError,OSError,TimeoutError):pass
        if self.process:
            # CPython's subprocess transport can discard its loop reference on process exit
            # before closing Proactor stdout/stderr pipes. Close all low-level pipes while
            # this event loop is still alive (get_pipe_transport is the transport API).
            transport=getattr(self.process,'_transport',None)
            if transport:
                for descriptor in (0,1,2):
                    pipe=transport.get_pipe_transport(descriptor)
                    if pipe:pipe.close()
        if self.process and self.process.returncode is None:
            try:self.process.terminate()
            except ProcessLookupError:pass
            try:
                async with asyncio.timeout(3):await self.process.wait()
            except TimeoutError:self.process.kill();await self.process.wait()
        await asyncio.gather(*tasks,return_exceptions=True)
        # Let Windows Proactor pipe-disconnect callbacks run before the event loop closes.
        await asyncio.sleep(0)
        for future in self.pending.values():
            if not future.done():future.set_exception(ConnectionError('MCP closed'))
        self.process=None;self.reader_task=self.stderr_task=None;self.state='disconnected'


class MCPManager:
    def __init__(self):self.sessions={}
    async def refresh(self,servers,force=False):
        enabled={s['id']:s for s in servers if s['enabled']}
        for name in list(self.sessions):
            if force or name not in enabled or self.sessions[name].settings!=enabled[name]:
                await self.sessions.pop(name).close()
        for name,settings in enabled.items():
            if name not in self.sessions:self.sessions[name]=StdioSession(settings)
            session=self.sessions[name]
            if session.state!='connected':
                try:await session.connect()
                except Exception:event('MCP 连接失败',level=logging.WARNING,server=name,error=session.error)
    async def close(self):
        await asyncio.gather(*(s.close() for s in self.sessions.values()),return_exceptions=True)
        self.sessions.clear()
    def status(self):return [{'id':name,'state':s.state,'error':s.error,'tools':[t['name'] for t in s.tools]} for name,s in self.sessions.items()]
