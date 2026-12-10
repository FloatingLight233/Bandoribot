from pathlib import Path
import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer
from core.plugins import PluginManager
from core.http import create_app


@pytest.mark.parametrize('declaration', [
    {'entry': '../outside.js', 'slots': ['chat']},
    {'entry': 'web/ui.js', 'slots': ['unknown']},
    {'entry': 'web/ui.js', 'slots': ['chat'], 'assets': ['host.py']},
])
def test_invalid_web_ui_is_rejected(tmp_path, declaration):
    plugin = tmp_path / 'demo'
    (plugin / 'web').mkdir(parents=True)
    (plugin / 'web/ui.js').write_text('export function mount() {}')
    (plugin / 'host.py').write_text('secret = 1')
    (tmp_path / 'outside.js').write_text('outside')
    (plugin / 'manifest.yaml').write_text(yaml.safe_dump({
        'id': 'demo', 'version': '1', 'api_version': 1, 'web_ui': declaration}))
    with pytest.raises(ValueError, match='web_ui'):
        PluginManager(tmp_path).reload({})


async def test_declared_assets_available_without_enabling_plugin(app):
    client = TestClient(TestServer(create_app(app)))
    await client.start_server()
    try:
        plugins = await (await client.get('/api/v1/plugins')).json()
        asr = next(p for p in plugins if p['id'] == 'asr')
        assert asr['state'] == 'disabled'
        assert asr['web_ui']['slots'] == ['chat', 'settings']
        assert asr['web_ui']['revision']
        response = await client.get('/api/v1/plugins/asr/assets/web/ui.js')
        assert response.status == 200 and 'export async function mount' in await response.text()
        for filename in ('host.py', 'config.schema.json', 'web/missing.js'):
            assert (await client.get('/api/v1/plugins/asr/assets/' + filename)).status == 404
    finally:
        await client.close()
