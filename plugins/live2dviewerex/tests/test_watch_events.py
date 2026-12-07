import asyncio
import importlib.util
import json
from pathlib import Path
import queue
from types import SimpleNamespace as NS
import aiohttp
import pytest

spec=importlib.util.spec_from_file_location('watch_events',Path(__file__).parents[1]/'watch_events.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)


def test_unknown_notifications_and_fields_are_preserved():
    raw='{"msg":10002,"data":{"type":99,"id":2,"modelId":"new_outfit","hitArea":"body","extra":"value"}}'
    value=m.describe(raw)
    assert value['raw']==raw
    assert value['parsed']['data']['extra']=='value'
    assert value['event']['type']==99
    assert m.describe('not-json')['raw']=='not-json'


def test_register_record_events_markers_and_unregister(tmp_path,monkeypatch):
    sent=[]
    messages=iter([
        NS(type=aiohttp.WSMsgType.TEXT,data='{"msg":10000,"msgId":1}'),
        NS(type=aiohttp.WSMsgType.TEXT,data='{"msg":10002,"data":{"type":0,"id":2,"modelId":"costume_001","hitArea":"body"}}')])
    class Socket:
        closed=False
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def send_json(self,data):sent.append(data)
        async def receive(self,**kwargs):
            try:return next(messages)
            except StopIteration:raise asyncio.CancelledError()
    class Session(Socket):
        def ws_connect(self,url,**kwargs):return Socket()
    async def immediate(awaitable,timeout):return await awaitable
    monkeypatch.setattr(aiohttp,'ClientSession',Session)
    monkeypatch.setattr(asyncio,'wait_for',immediate)
    recorder=m.Recorder(tmp_path);markers=queue.Queue();markers.put('before change')
    coroutine=m.watch('ws://127.0.0.1:10086/api',recorder,markers)
    try:
        with pytest.raises(asyncio.CancelledError):coroutine.send(None)
    finally:recorder.close()
    rows=[json.loads(line) for line in recorder.json_path.read_text(encoding='utf-8').splitlines()]
    assert [item['msg'] for item in sent]==[10000,10001]
    assert any(row['kind']=='marker' and row['text']=='before change' for row in rows)
    assert rows[-1]['kind']=='stopped' and rows[-1]['events']==1
    assert 'costume_001' in recorder.text_path.read_text(encoding='utf-8')
