import asyncio
import copy
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from core.http import create_app
from core.services.provider_probe import probe_provider


def sse(*chunks):
    return ''.join('data: ' + json.dumps(chunk, ensure_ascii=False) + '\n\n' for chunk in chunks)


def end():
    return 'data: [DONE]\n\n'


def delta(text):
    return {'choices': [{'delta': {'content': text}, 'finish_reason': None}]}


def finish(reason='stop'):
    return {'choices': [{'delta': {}, 'finish_reason': reason}]}


def usage(count):
    return {'choices': [], 'usage': {'prompt_tokens': 10, 'completion_tokens': count, 'total_tokens': 10 + count}}


@pytest.fixture
async def upstream():
    state = {'requests': [], 'handler': None}

    async def completions(request):
        state['requests'].append({'headers': dict(request.headers), 'body': await request.json()})
        result = state['handler'](request)
        return await result if hasattr(result, '__await__') else result

    application = web.Application()
    application.router.add_post('/v1/chat/completions', completions)
    client = TestClient(TestServer(application))
    await client.start_server()
    state['url'] = str(client.server.make_url('/v1'))
    yield state
    await client.close()


def endpoint(upstream, **extra):
    return {'id': 'probe', 'model': 'test-model', 'base_url': upstream['url'], 'api_key': 'sk-fake-test-key', **extra}


async def test_stream_reports_first_token_latency_and_server_usage(upstream):
    async def handler(request):
        response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
        await response.prepare(request)
        await response.write(sse(delta('你')).encode())
        await asyncio.sleep(.05)
        await response.write(sse(delta('好')).encode())
        await asyncio.sleep(.05)
        await response.write(sse(finish(), usage(12)).encode())
        await response.write(end().encode())
        await response.write_eof()
        return response

    upstream['handler'] = handler

    result = await probe_provider(endpoint(upstream), 10)

    assert result['ok'] is True
    assert result['completion_tokens'] == 12
    assert result['first_token_ms'] >= 0
    assert result['total_ms'] >= result['first_token_ms']
    assert result['generation_ms'] == pytest.approx(result['total_ms'] - result['first_token_ms'], abs=.05)
    assert result['tokens_per_second'] == pytest.approx(12 / (result['generation_ms'] / 1000), rel=.01)
    assert result['overall_tokens_per_second'] == pytest.approx(12 / (result['total_ms'] / 1000), rel=.01)
    assert result['speed_basis'] == 'completion_tokens / post_first_token_seconds'
    sent = upstream['requests'][0]
    assert sent['headers']['Authorization'] == 'Bearer sk-fake-test-key'
    assert sent['body']['stream'] is True
    assert sent['body']['stream_options'] == {'include_usage': True}
    assert sent['body']['max_tokens'] == 256
    assert 'test-model' == sent['body']['model']


async def test_reasoning_delta_counts_as_first_token(upstream):
    async def handler(request):
        response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
        await response.prepare(request)
        await response.write((sse({'choices': [{'delta': {'reasoning_content': '思考'}, 'finish_reason': None}]},
                                  delta('答案'), finish(), usage(3)) + end()).encode())
        await response.write_eof()
        return response

    upstream['handler'] = handler
    result = await probe_provider(endpoint(upstream), 10)

    assert result['ok'] is True
    assert result['completion_tokens'] == 3


async def test_missing_usage_yields_no_token_speed(upstream):
    upstream['handler'] = lambda request: web.Response(
        body=sse(delta('a'), delta('b'), finish()) + end(), content_type='text/event-stream')

    result = await probe_provider(endpoint(upstream), 10)

    assert result['ok'] is True
    assert result['completion_tokens'] is None
    assert result['tokens_per_second'] is None
    assert result['total_ms'] >= result['first_token_ms']


async def test_retries_once_without_stream_options_when_rejected(upstream):
    async def handler(request):
        body = await request.json()
        if 'stream_options' in body:
            return web.Response(status=400, text='unknown field stream_options secret-detail')
        return web.Response(body=sse(delta('ok'), finish(), usage(1)) + end(), content_type='text/event-stream')

    upstream['handler'] = handler
    result = await probe_provider(endpoint(upstream), 10)

    assert result['ok'] is True
    assert len(upstream['requests']) == 2
    assert 'stream_options' not in upstream['requests'][1]['body']


async def test_http_error_is_reported_without_response_body(upstream):
    upstream['handler'] = lambda request: web.Response(status=401, text='invalid key secret-detail')

    result = await probe_provider(endpoint(upstream), 10)

    assert result['ok'] is False
    assert result['category'] == 'http_401'
    assert 'secret-detail' not in json.dumps(result)
    assert 'HTTP 401' in result['error']
    assert 'API Key' in result['error']


async def test_non_stream_json_is_not_treated_as_success(upstream):
    upstream['handler'] = lambda request: web.json_response({'choices': [{'message': {'content': 'hi'}}]})

    result = await probe_provider(endpoint(upstream), 10)

    assert result['ok'] is False
    assert result['category'] == 'invalid_response'


async def test_empty_or_unfinished_stream_is_not_success(upstream):
    upstream['handler'] = lambda request: web.Response(
        body=sse(delta('a'), finish('length')) + end(), content_type='text/event-stream')
    assert (await probe_provider(endpoint(upstream), 10))['ok'] is True

    upstream['handler'] = lambda request: web.Response(
        body='data: ' + json.dumps(delta('a')) + '\n\n', content_type='text/event-stream')
    result = await probe_provider(endpoint(upstream), 10)
    assert result['ok'] is False
    assert result['category'] == 'incomplete'

    upstream['handler'] = lambda request: web.Response(body=sse(finish()) + end(), content_type='text/event-stream')
    result = await probe_provider(endpoint(upstream), 10)
    assert result['ok'] is False
    assert result['category'] == 'empty'


async def test_missing_key_is_reported_before_network(upstream, monkeypatch):
    monkeypatch.delenv('BANDORI_TEST_KEY', raising=False)
    provider = endpoint(upstream)
    provider.pop('api_key')
    provider['key_env'] = 'BANDORI_TEST_KEY'

    result = await probe_provider(provider, 10)

    assert result['ok'] is False
    assert result['category'] == 'missing_key'
    assert upstream['requests'] == []


async def test_stream_that_never_ends_hits_absolute_timeout(upstream):
    async def handler(request):
        response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
        await response.prepare(request)
        await response.write(('data: ' + json.dumps(delta('a')) + '\n\n').encode())
        await asyncio.sleep(1.2)
        return response

    upstream['handler'] = handler
    result = await probe_provider(endpoint(upstream), 0.3)

    assert result['ok'] is False
    assert result['category'] == 'timeout'


@pytest.fixture
async def client(app):
    client = TestClient(TestServer(create_app(app)))
    await client.start_server()
    yield client
    await client.close()


async def test_route_tests_form_values_without_saving_and_keeps_saved_key(client, app, monkeypatch):
    import core.services.provider_probe as module
    seen = {}

    async def fake_probe(provider, timeout):
        seen.update(provider=provider, timeout=timeout)
        return {'ok': True, 'first_token_ms': 1.0, 'total_ms': 2.0,
                'completion_tokens': 4, 'tokens_per_second': 2.0}

    monkeypatch.setattr(module, 'probe_provider', fake_probe)
    values = copy.deepcopy(app.config.values)
    values['llm']['providers'] = [{'id': 'p', 'model': 'saved-model',
                                   'base_url': 'https://unused.example/v1', 'api_key': 'saved-key'}]
    assert (await client.put('/api/v1/config', json=values)).status == 200
    generation = app.config.generation

    response = await client.post('/api/v1/providers/test', json={'provider': {
        'id': 'p', 'model': 'form-model', 'base_url': 'https://unused.example/v2',
        'key_env': '', 'api_key': '', 'clear_api_key': False}, 'timeout': 9})

    assert response.status == 200
    assert (await response.json())['ok'] is True
    assert seen['provider']['model'] == 'form-model'
    assert seen['provider']['base_url'] == 'https://unused.example/v2'
    assert seen['provider']['api_key'] == 'saved-key'
    assert seen['timeout'] == 9
    assert app.config.generation == generation
    assert app.config.values['llm']['providers'] == [{'id': 'p', 'model': 'saved-model',
                                                      'base_url': 'https://unused.example/v1',
                                                      'api_key': 'saved-key'}]


async def test_route_clear_key_and_unsaved_provider(client, app, monkeypatch):
    import core.services.provider_probe as module
    seen = {}

    async def fake_probe(provider, timeout):
        seen.update(provider=provider)
        return {'ok': False, 'category': 'missing_key', 'error': '未配置 API Key。'}

    monkeypatch.setattr(module, 'probe_provider', fake_probe)
    values = copy.deepcopy(app.config.values)
    values['llm']['providers'] = [{'id': 'p', 'model': 'm', 'base_url': 'https://unused.example/v1',
                                   'api_key': 'saved-key'}]
    assert (await client.put('/api/v1/config', json=values)).status == 200

    response = await client.post('/api/v1/providers/test', json={'provider': {
        'id': 'p', 'model': 'm', 'base_url': 'https://unused.example/v1',
        'api_key': '', 'clear_api_key': True}})
    assert response.status == 200
    assert (await response.json())['ok'] is False
    assert seen['provider'].get('api_key') is None
    assert app.config.values['llm']['providers'][0]['api_key'] == 'saved-key'

    response = await client.post('/api/v1/providers/test', json={'provider': {
        'id': 'brand-new', 'model': 'm2', 'base_url': 'https://other.example/v1'}})
    assert response.status == 200
    assert seen['provider']['id'] == 'brand-new'
    assert [p['id'] for p in app.config.values['llm']['providers']] == ['p']


async def test_route_rejects_invalid_body(client, app, monkeypatch):
    import core.services.provider_probe as module
    called = []

    async def fake_probe(provider, timeout):
        called.append(provider)
        return {'ok': True}

    monkeypatch.setattr(module, 'probe_provider', fake_probe)
    assert (await client.post('/api/v1/providers/test', json={})).status == 400
    assert (await client.post('/api/v1/providers/test', json={'provider': {
        'id': 'p', 'model': 'm', 'base_url': 'https://unused.example/v1'}, 'timeout': 0})).status == 400
    assert (await client.post('/api/v1/providers/test', json={'provider': {
        'id': 'p', 'model': 'm', 'base_url': 'https://unused.example/v1'}, 'extra': 1})).status == 400
    assert (await client.post('/api/v1/providers/test', json={'provider': {
        'id': 'p', 'model': 'm', 'base_url': 'file:///etc/passwd'}})).status == 400
    assert (await client.post('/api/v1/providers/test', json={'provider': {
        'id': 'p', 'model': 'm', 'base_url': 'https://unused.example/v1'}, 'timeout': '9'})).status == 400
    assert called == []
