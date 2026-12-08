import copy
from types import SimpleNamespace

import pytest

from core.config import DEFAULTS, ConfigManager, merge
from core.contracts import LLMResponse, PromptPacket, digest
from core.services.llm import ModelRouter, ProviderError

PROVIDERS = [
    {'id': 'main', 'model': 'main-model', 'base_url': 'https://main.example/v1', 'key_env': 'MAIN_KEY'},
    {'id': 'helper', 'model': 'helper-model', 'base_url': 'https://helper.example/v1', 'key_env': 'HELPER_KEY'},
]


class CapturingReal:
    def __init__(self, failing=(), text='ok'):
        self.calls = []
        self.failing = set(failing)
        self.text = text

    async def generate(self, request, endpoint, timeout):
        self.calls.append(endpoint['id'])
        if endpoint['id'] in self.failing:
            raise ProviderError('rate_limit')
        return LLMResponse(self.text, usage={'completion_tokens': 1})


def context(values):
    return SimpleNamespace(turn_id='t', trace=[], config=SimpleNamespace(values=values))


def packet():
    messages = ({'role': 'user', 'content': 'hi'},)
    return PromptPacket('template', messages, (), digest(messages))


def llm_values(primary='', providers=None):
    values = copy.deepcopy(DEFAULTS)
    values['llm']['providers'] = copy.deepcopy(PROVIDERS if providers is None else providers)
    values['llm']['primary'] = primary
    return values


async def test_primary_provider_is_used_for_core_generation():
    router = ModelRouter(real=CapturingReal())
    await router.generate(packet(), context(llm_values('helper')))
    assert router.real.calls == ['helper']


async def test_empty_primary_keeps_first_provider():
    router = ModelRouter(real=CapturingReal())
    await router.generate(packet(), context(llm_values('')))
    assert router.real.calls == ['main']


async def test_failover_still_reaches_other_providers():
    router = ModelRouter(real=CapturingReal(failing={'helper'}))
    result = await router.generate(packet(), context(llm_values('helper')))
    assert result.text == 'ok'
    assert router.real.calls == ['helper', 'main']


async def test_unknown_primary_never_breaks_routing():
    router = ModelRouter(real=CapturingReal())
    await router.generate(packet(), context(llm_values('deleted')))
    assert router.real.calls == ['main']


def test_primary_defaults_to_auto_and_must_reference_a_provider(tmp_path):
    manager = ConfigManager(tmp_path / 'config.yaml')
    assert manager.values['llm']['primary'] == ''
    values = merge(DEFAULTS, {'llm': {'providers': PROVIDERS, 'primary': 'helper'}})
    assert manager.validate(values)['llm']['primary'] == 'helper'
    broken = copy.deepcopy(values)
    broken['llm']['primary'] = 'missing'
    with pytest.raises(ValueError, match='核心模型'):
        manager.validate(broken)


async def test_memory_extract_and_compose_routes_are_independent(app):
    app.config.values['llm']['providers'] = copy.deepcopy(PROVIDERS)
    app.config.values['llm']['primary'] = 'main'
    app.config.values['aux']['extract'] = 'main'
    app.config.values['aux']['compose'] = 'helper'
    real = CapturingReal(text='{"facts": []}')
    app.defaults.router.real = real

    def ctx():
        return SimpleNamespace(turn_id='t', trace=[], config=app.config.snapshot())

    assert isinstance(await app.aux.run('extract', {'messages': []}, ctx()), dict)
    assert real.calls == ['main']
    assert isinstance(await app.aux.run('compose_world', {'description': '海边小镇'}, ctx()), dict)
    assert real.calls == ['main', 'helper']
    assert isinstance(await app.aux.run('compose_persona', {'description': '喜欢散步'}, ctx()), dict)
    assert real.calls == ['main', 'helper', 'helper']


async def test_compose_follows_core_when_unset(app):
    app.config.values['llm']['providers'] = copy.deepcopy(PROVIDERS)
    app.config.values['llm']['primary'] = 'helper'
    app.config.values['aux']['compose'] = ''
    real = CapturingReal(text='{"items": []}')
    app.defaults.router.real = real
    await app.aux.run('compose_world', {'description': 'x'}, SimpleNamespace(
        turn_id='t', trace=[], config=app.config.snapshot()))
    assert real.calls == ['helper']


@pytest.fixture
async def client(app):
    from aiohttp.test_utils import TestClient, TestServer
    from core.http import create_app
    client = TestClient(TestServer(create_app(app)))
    await client.start_server()
    yield client
    await client.close()


async def test_config_api_round_trips_core_model_and_rejects_dangling(client, app):
    public = await (await client.get('/api/v1/config')).json()
    values = copy.deepcopy(public['values'])
    values['llm']['providers'] = copy.deepcopy(PROVIDERS)
    values['llm']['primary'] = 'helper'
    values['aux']['extract'] = 'main'
    values['aux']['compose'] = 'helper'
    assert (await client.put('/api/v1/config', json=values)).status == 200
    saved = await (await client.get('/api/v1/config')).json()
    assert saved['values']['llm']['primary'] == 'helper'
    assert saved['values']['aux']['extract'] == 'main'
    assert saved['values']['aux']['compose'] == 'helper'

    broken = copy.deepcopy(values)
    broken['llm']['providers'] = [PROVIDERS[0]]
    broken['llm']['primary'] = 'helper'
    assert (await client.put('/api/v1/config', json=broken)).status == 400
    assert app.config.values['llm']['primary'] == 'helper'
