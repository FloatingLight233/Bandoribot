import asyncio
import hashlib
import threading
from contextlib import contextmanager

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

from core.http import create_app
from core.services.retrieval import downloads as d
from test_v2 import app

MODEL = 'multilingual-e5-small'


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setenv('BANDORIBOT_VECTOR_CACHE', str(tmp_path))
    monkeypatch.setitem(d.FILES, MODEL, tuple(
        (name, 3, hashlib.sha256(b'abc').hexdigest())
        for name in ('tokenizer.json', 'onnx/model_int8.onnx')))
    return d.folder(MODEL)


async def wait_for(state):
    async with asyncio.timeout(5):
        while d.status(MODEL)['state'] != state:
            await asyncio.sleep(.01)


async def test_progress_shared_and_offline(app, files, monkeypatch):
    gate = threading.Event()
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        if len(calls) == 2:
            assert gate.wait(4)
        yield httpx.Response(200, content=b'abc', request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, 'stream', stream)
    path = '/api/v1/embedding/models/'
    async with TestClient(TestServer(create_app(app))) as client:
        assert (await client.post(path+'unknown',json={})).status in (400, 409)
        assert (await (await client.get(path+MODEL)).json())['state'] == 'idle'
        await client.post(path+MODEL,json={})
        async with asyncio.timeout(3):
            while len(calls) < 2:
                await asyncio.sleep(.01)
        status = await (await client.post(path+MODEL,json={})).json()
        assert status['downloaded'] == 3 and status['total'] == 6
        gate.set()
        await wait_for('ready')
        assert (await (await client.get(path+MODEL)).json())['downloaded'] == 6
        d._jobs.pop(files)
        assert len(d.paths(MODEL)) == 2
        assert len(calls) == 2


async def test_failed_download_retry_and_cleanup(files, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError()
    monkeypatch.setattr(httpx, 'stream', denied)
    d.status(MODEL, start=True)
    await wait_for('error')
    assert 'BANDORIBOT_VECTOR_CACHE' in d.status(MODEL)['error']
    with pytest.raises(d.ModelPending):
        d.paths(MODEL)
    assert d.status(MODEL)['state'] == 'error'

    @contextmanager
    def invalid(method, url, **kwargs):
        yield httpx.Response(200, content=b'bad', request=httpx.Request(method, url))
    monkeypatch.setattr(httpx, 'stream', invalid)
    d.status(MODEL, start=True)
    await wait_for('error')
    assert 'SHA-256' in d.status(MODEL)['error']
    assert not list(files.rglob('*.part'))
    assert not (files/'tokenizer.json').exists()
