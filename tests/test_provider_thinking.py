import json
from types import SimpleNamespace

import httpx
import pytest
from jsonschema import Draft202012Validator, ValidationError

from core.config import SCHEMA
from core.config.workspace import WorkspaceConfig
from core.contracts import LLMRequest, PromptPacket
from core.services.llm import ModelRouter, OpenAICompatibleProvider, thinking_params
from core.services.provider_probe import probe_provider


@pytest.mark.parametrize('parameter,base_url,model,enabled,expected', [
    ('auto', 'https://api.deepseek.com/v1', 'deepseek-chat', True, {'thinking': {'type': 'enabled'}}),
    ('auto', 'https://api.deepseek.com/v1', 'deepseek-chat', False, {'thinking': {'type': 'disabled'}}),
    ('auto', 'https://dashscope.aliyuncs.com/compatible-mode/v1', 'qwen3', False, {'enable_thinking': False}),
    ('auto', 'https://api.openai.com/v1', 'gpt-5.1', True, {'reasoning_effort': 'medium'}),
    ('auto', 'https://proxy.invalid/v1', 'gpt-5.1', False, {'reasoning_effort': 'none'}),
    ('thinking', 'https://proxy.invalid/v1', 'custom', False, {'thinking': {'type': 'disabled'}}),
    ('enable_thinking', 'https://api.deepseek.com/v1', 'custom', True, {'enable_thinking': True}),
    ('reasoning_effort', 'https://proxy.invalid/v1', 'custom', False, {'reasoning_effort': 'none'}),
])
async def test_normal_and_probe_send_same_thinking_setting(monkeypatch, parameter, base_url, model, enabled, expected):
    endpoint = {'id': 'test', 'base_url': base_url, 'model': model,
                'thinking_enabled': enabled, 'thinking_parameter': parameter}
    payloads = []
    real_client = httpx.AsyncClient
    def handler(request):
        payload = json.loads(request.content)
        payloads.append(payload)
        if payload['stream']:
            return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                  text='data: {"choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n\n')
        return httpx.Response(200, json={'choices': [{'message': {'content': 'hello'}}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    await OpenAICompatibleProvider().generate(LLMRequest(model, ({'role': 'user', 'content': 'hi'},)), endpoint)
    assert (await probe_provider(endpoint, 3))['ok']
    for payload in payloads:
        assert {key: payload[key] for key in ('thinking', 'enable_thinking', 'reasoning_effort') if key in payload} == expected
        assert 'thinking_enabled' not in payload and 'thinking_parameter' not in payload


def test_optional_thinking_config_roundtrip_and_shared_scope(tmp_path):
    ws = WorkspaceConfig(tmp_path)
    ws.create('second', 'second')
    values = ws.view('default').public_values()
    values['llm']['providers'] = [
        {'id': 'on', 'base_url': 'https://test.invalid/v1', 'model': 'm', 'thinking_enabled': True},
        {'id': 'off', 'base_url': 'https://test.invalid/v1', 'model': 'm', 'thinking_enabled': False},
        {'id': 'default', 'base_url': 'https://test.invalid/v1', 'model': 'm'},
    ]
    ws.view('default').save(values)
    providers = WorkspaceConfig(tmp_path).view('second').values['llm']['providers']
    assert providers[0]['thinking_enabled'] is True
    assert providers[1]['thinking_enabled'] is False
    assert 'thinking_enabled' not in providers[2]
    assert thinking_params(providers[2]) == {}
    schema = SCHEMA['properties']['llm']['properties']['providers']['items']
    for bad in ('false', 1, None):
        with pytest.raises(ValidationError):
            Draft202012Validator(schema).validate({**providers[0], 'thinking_enabled': bad})


async def test_fallback_keeps_providers_thinking_settings_separate(monkeypatch):
    providers = [{'id': str(enabled), 'model': 'm', 'base_url': 'https://test.invalid/v1',
                  'thinking_enabled': enabled} for enabled in (True, False)]
    payloads = []
    real_client = httpx.AsyncClient
    def handler(request):
        payloads.append(json.loads(request.content))
        if len(payloads) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={'choices': [{'message': {'content': 'hello'}}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    ctx = SimpleNamespace(turn_id='turn', trace=[], config=SimpleNamespace(values={'llm': {'providers': providers, 'timeout': 3}}))
    packet = PromptPacket('', ({'role': 'user', 'content': 'hi'},), (), 'hash', generation_params={})
    assert (await ModelRouter().generate(packet, ctx)).text == 'hello'
    assert [p['enable_thinking'] for p in payloads] == [True, False]
    assert packet.generation_params == {}
    assert [e['request']['params']['enable_thinking'] for e in ctx.trace if e['event'] == 'model.request'] == [True, False]
