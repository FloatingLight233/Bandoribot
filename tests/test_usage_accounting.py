import asyncio
import json
from types import SimpleNamespace as NS

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

from core.contracts import LLMResponse, PromptPacket, digest
from core.http import create_app
from core.services.llm import ModelRouter, ProviderError
from core.services.plugin_services import PluginServices
from core.services.provider_probe import probe_provider
from core.services.storage import SQLiteStore
from test_v2 import app


def test_legacy_turns_and_background_import_once(tmp_path):
    store = SQLiteStore(tmp_path / 'usage.db')
    try:
        trace = json.dumps([{'event': 'model.response', 'response': {'usage': {'prompt_tokens': 10, 'completion_tokens': 2}}},
                            {'event': 'aux', 'usage': {'prompt_tokens': 10, 'completion_tokens': 2}}])
        store.db.execute('INSERT INTO turns VALUES(?,?,?,?,?,?,?)', ('old', 'conv', 'input', 'ok', '{}', trace, 1))
        store.db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)', ('job', 'summary', '{}', 'done', 1, 0, '', 2, trace))
        assert store.usage_summary()['total']['total'] == 24
        assert store.usage_summary()['coverage']['calls'] == 2
        # A router response already in the ledger must not be counted again from trace.
        uid = store.usage.report({'total_tokens': 7}, source='plugin', plugin_id='test')
        trace = json.dumps([{'event': 'model.response', 'response': {'usage': {'total_tokens': 7}, 'usage_id': uid}}])
        store.db.execute('INSERT INTO turns VALUES(?,?,?,?,?,?,?)', ('new', 'conv', 'input2', 'ok', '{}', trace, 3))
        assert store.usage_summary()['total']['total'] == 31
        store.usage.report({'total_tokens': 7}, call_id=uid)
        store.usage.report({}, source='planner')
        assert store.usage_summary()['coverage'] == {'calls': 4, 'reported': 3, 'unknown': 1}
        with pytest.raises(ValueError): store.usage.report({'total_tokens': True})
        with pytest.raises(ValueError): store.usage.report({'prompt_tokens': -1})
    finally:
        store.close()
    reopened = SQLiteStore(tmp_path / 'usage.db')
    try:
        assert reopened.usage_summary()['total']['total'] == 31
    finally:
        reopened.close()


async def test_router_accounts_retry_background_plugin_and_cancel_without_turn_commit(tmp_path):
    store = SQLiteStore(tmp_path / 'usage.db')
    class Provider:
        n = 0
        async def generate(self, *args):
            self.n += 1
            if self.n == 1:
                raise ProviderError('empty', raw_payload={'usage': {'prompt_tokens': 4, 'completion_tokens': 1}})
            if self.n == 4:
                raise asyncio.CancelledError()
            return LLMResponse('{}', usage={'prompt_tokens': 6, 'completion_tokens': 2})
    router = ModelRouter(real=Provider()); router.usage = store.usage
    values = {'llm': {'providers': [{'id': 'test', 'model': 'test'}], 'timeout': 3}}
    ctx = NS(turn_id='job', trace=[], config=NS(values=values), usage_source='background', conversation_key='conv')
    messages = ({'role':'user', 'content':'test'},)
    packet = PromptPacket('', messages, (), digest(messages), generation_params={'response_format': {'type':'json_object'}})
    try:
        response = await router.generate(packet, ctx, role='auxiliary')
        assert response.usage_id
        facade = PluginServices(NS(store=store, media=None), router)
        result = await facade.invoke(packet, ctx, plugin_id='luvpet', purpose='selection')
        assert result.usage_id and result.usage['completion_tokens'] == 2
        assert result.model == ''
        # Plugin may reference/report the same response without duplicating it.
        facade.usage.report(result.usage, call_id=result.usage_id)
        with pytest.raises(asyncio.CancelledError):
            await router.generate(packet, ctx)
        summary = store.usage_summary()
        assert summary['total'] == {'prompt':16, 'completion':5, 'total':21}
        assert summary['coverage'] == {'calls':4, 'reported':3, 'unknown':1}
        assert summary['by_plugin'][0]['plugin_id'] in ('', 'luvpet')
        assert facade.usage.calls(plugin_id='luvpet')['count'] == 1
        assert store.db.execute('SELECT count(*) FROM turns').fetchone()[0] == 0
    finally:
        store.close()


async def test_usage_http_filters_and_pagination(app):
    app.services.usage.report({'input_tokens':8, 'output_tokens':3}, source='plugin', plugin_id='demo')
    app.services.usage.report({}, source='planner')
    async with TestClient(TestServer(create_app(app))) as client:
        summary = await (await client.get('/api/v1/usage')).json()
        assert summary['total']['total'] == 11
        assert summary['coverage']['unknown'] == 1
        result = await (await client.get('/api/v1/usage/calls?plugin_id=demo&limit=1')).json()
        assert result['count'] == 1 and result['items'][0]['usage']['input_tokens'] == 8
        assert (await client.get('/api/v1/usage/calls?limit=501')).status == 400


async def test_provider_probe_allows_empty_api_key_without_authorization_header(monkeypatch):
    real_client = httpx.AsyncClient
    chunks = [{'choices':[{'delta':{'content':'hi'}}]}, {'choices':[]}]
    text = ''.join('data: '+json.dumps(chunk)+'\n\n' for chunk in chunks) + 'data: [DONE]\n\n'
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, headers={'content-type':'text/event-stream'}, text=text)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(
        transport=httpx.MockTransport(handler), **kw))
    result = await probe_provider({'model':'test', 'api_key':'', 'base_url':'https://test.invalid'}, 3)
    assert result['ok'] is True
    assert len(requests) == 1
    assert 'authorization' not in requests[0].headers


@pytest.mark.parametrize('finish', [True, False])
async def test_provider_probe_reports_usage_even_if_stream_incomplete(monkeypatch, finish):
    real_client = httpx.AsyncClient
    chunks = [{'choices':[{'delta':{'content':'hi'}}]},
              {'choices':[], 'usage':{'prompt_tokens':9, 'completion_tokens':2, 'total_tokens':11}}]
    text = ''.join('data: '+json.dumps(chunk)+'\n\n' for chunk in chunks) + ('data: [DONE]\n\n' if finish else '')
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, headers={'content-type':'text/event-stream'}, text=text)), **kw))
    reported = []
    result = await probe_provider({'model':'test', 'api_key':'test', 'base_url':'https://test.invalid'}, 3,
                                  report=lambda usage, status: reported.append((usage, status)))
    assert result['ok'] is finish
    assert reported == [({'prompt_tokens':9, 'completion_tokens':2, 'total_tokens':11}, 'ok' if finish else 'error')]
