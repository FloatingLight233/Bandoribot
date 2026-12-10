import copy
import json
from pathlib import Path

import pytest
import yaml
from jsonschema import ValidationError

from core.config import ConfigManager, DEFAULTS, SCHEMA


def assert_clean(values):
    assert 'names' not in values['trigger']
    assert 'top_k' not in values['memory']
    assert 'auto_persona_person' not in values['memory']


def test_defaults_template_and_schema_are_clean(tmp_path):
    root = Path(__file__).resolve().parents[1]
    assert_clean(DEFAULTS)
    example = yaml.safe_load((root / 'config.example.yaml').read_text('utf-8'))
    manager = ConfigManager(tmp_path / 'config.yaml')
    assert_clean(manager.validate(example))
    assert json.loads((root / 'core/config/config.schema.json').read_text('utf-8')) == SCHEMA
    assert 'names' not in SCHEMA['properties']['trigger']['properties']
    assert 'top_k' not in SCHEMA['properties']['memory']['properties']
    assert 'auto_persona_person' not in SCHEMA['properties']['memory']['properties']


def test_legacy_load_save_migrates_without_losing_other_settings(tmp_path):
    path = tmp_path / 'config.yaml'
    values = copy.deepcopy(DEFAULTS)
    values['trigger']['names'] = ['旧名字']
    values['memory'].pop('total_top_k')
    values['memory'].update(top_k=7, auto_persona_person=True)
    values['llm']['providers'] = [dict(id='test', model='test', base_url='https://unused.example/v1', api_key='test-key')]
    path.write_text(yaml.safe_dump(values, allow_unicode=True), 'utf-8')
    manager = ConfigManager(path)
    assert_clean(manager.public_values())
    assert manager.values['memory']['total_top_k'] == 7
    manager.save(manager.values)
    saved = yaml.safe_load(path.read_text('utf-8'))
    assert_clean(saved)
    assert saved['llm']['providers'][0]['api_key'] == 'test-key'
    assert ConfigManager(path).values == manager.values


def test_legacy_update_prefers_new_field_and_rejects_unknown_keys(tmp_path):
    manager = ConfigManager(tmp_path / 'config.yaml')
    values = copy.deepcopy(manager.values)
    values['trigger']['names'] = ['旧名字']
    values['memory'].update(top_k=3, total_top_k=9, auto_persona_person=False)
    manager.save(values)
    assert_clean(manager.values)
    assert manager.values['memory']['total_top_k'] == 9
    # Normalization must not mutate caller data or silently swallow typos.
    assert values['memory']['top_k'] == 3
    values['memory']['typo'] = True
    with pytest.raises(ValidationError):
        manager.save(values)
    assert manager.values['memory']['total_top_k'] == 9


@pytest.mark.asyncio
async def test_clean_config_runs_full_turn_with_isolated_persona(tmp_path):
    from core.bootstrap import Application
    from core.contracts import RawInput, conversation_of

    folder = tmp_path / 'personas' / 'test'
    folder.mkdir(parents=True)
    (folder / 'persona.yaml').write_text(yaml.safe_dump({
        'id': 'test', 'name': 'Test', 'version': '1.0.0',
        'aliases': [], 'trigger_names': ['Test'],
    }), 'utf-8')
    (folder / 'A_test.md').write_text('A helpful test assistant.', 'utf-8')
    (folder / 'soul.md').write_text('Be kind.', 'utf-8')
    (folder / 'user.md').write_text('', 'utf-8')
    (tmp_path / 'config.yaml').write_text(yaml.safe_dump({
        'config_version': 2, 'persona': {'default': 'test'},
        'trigger': {'names': ['retired']},
        'memory': {'top_k': 7, 'auto_persona_person': False},
    }), 'utf-8')
    app = Application(tmp_path)
    try:
        raw = RawInput('cli', 'test', 'private', 'one', 'alice', 'Hello')
        result = await app.kernel.handle(raw)
        assert result.outcome == 'ok'
        assert len(app.store.messages(conversation_of(raw).key)) == 2
        assert_clean(app.config.public_values())
        assert app.config.values['memory']['total_top_k'] == 7
    finally:
        app.close()
