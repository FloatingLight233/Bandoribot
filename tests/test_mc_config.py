import yaml
import pytest
from core.config.workspace import WorkspaceConfig


def setup(tmp_path):
    root = tmp_path
    for pid, scope in {
        'asr': {'default': 'shared'},
        'gptsovits_voice': {'default': 'core', 'shared': ['/config/voice_profiles']},
        'luvpet': {'default': 'core', 'shared': ['/config/profiles']},
    }.items():
        d = root / 'plugins' / pid
        d.mkdir(parents=True)
        (d / 'manifest.yaml').write_text(yaml.safe_dump({'id': pid, 'config_scope': scope}), encoding='utf-8')
    legacy = {
        'llm': {'providers': [{'id': 'p1', 'base_url': 'http://localhost:9/v1', 'model': 'm', 'api_key': 'test-secret'}],
                'primary': 'p1'},
        'plugins': {
            'asr': {'enabled': False, 'config': {'device': 'cpu', 'language': 'zh'}},
            'gptsovits_voice': {'enabled': True, 'config': {
                'active_profile': 'A', 'voice_profiles': {
                    'A': {'gpt_weights_path': 'a.ckpt', 'sovits_weights_path': 'a.pth',
                          'ref_audio_path': 'ref.wav', 'prompt_text': 'hi', 'prompt_lang': 'zh'}}}},
            'luvpet': {'enabled': False, 'config': {'active_profile': 'x', 'profiles': {'x': {'source_path': 'model.json'}}}},
        },
    }
    (root / 'config.yaml').write_text(yaml.safe_dump(legacy), encoding='utf-8')
    return root, legacy


def test_legacy_migration_and_scopes(tmp_path):
    root, legacy = setup(tmp_path)
    ws = WorkspaceConfig(root)
    assert list(ws.cores) == ['default']
    v = ws.view('default').values
    assert v['llm']['providers'][0]['api_key'] == 'test-secret'
    assert v['llm']['primary'] == 'p1'
    raw = yaml.safe_load((root / 'config.yaml').read_text(encoding='utf-8'))
    assert 'providers' not in raw['cores']['default']['values']['llm']
    assert raw['shared']['llm']['providers'][0]['api_key'] == 'test-secret'
    # ASR is entirely shared; voice profiles and LuvPet profiles are shared, active selections remain local.
    assert 'asr' not in raw['cores']['default']['values']['plugins']
    assert raw['shared']['plugins']['asr']['config']['device'] == 'cpu'
    assert raw['cores']['default']['values']['plugins']['gptsovits_voice']['config']['active_profile'] == 'A'
    assert 'voice_profiles' not in raw['cores']['default']['values']['plugins']['gptsovits_voice']['config']
    assert 'voice_profiles' in raw['shared']['plugins']['gptsovits_voice']['config']
    assert raw['cores']['default']['values']['plugins']['luvpet']['config']['active_profile'] == 'x'
    assert 'profiles' in raw['shared']['plugins']['luvpet']['config']
    # Reloading the migrated workspace is stable and does not duplicate data.
    again = WorkspaceConfig(root)
    assert again.view('default').values['llm']['providers'][0]['api_key'] == 'test-secret'
    assert again.view('default').values['plugins']['gptsovits_voice']['config']['voice_profiles']['A']['prompt_text'] == 'hi'


def test_independent_vs_shared_saves(tmp_path):
    root, _ = setup(tmp_path)
    ws = WorkspaceConfig(root)
    ws.create('c2', '核心2', copy_from='default')
    default = ws.view('default')
    c2 = ws.view('c2')
    # Per-core changes do not leak.
    values = c2.public_values()
    values['proactive']['enabled'] = True
    values['plugins']['gptsovits_voice']['config']['active_profile'] = 'B'
    values['plugins']['gptsovits_voice']['config']['voice_profiles']['B'] = (
        dict(values['plugins']['gptsovits_voice']['config']['voice_profiles']['A']))
    c2.save(values)
    assert default.values['proactive']['enabled'] is False
    assert default.values['plugins']['gptsovits_voice']['config']['active_profile'] == 'A'
    # Shared provider/profile changes are visible to both.
    values = default.public_values()
    values['llm']['providers'].append({'id': 'p2', 'base_url': 'http://localhost:10/v1', 'model': 'n'})
    values['plugins']['gptsovits_voice']['config']['voice_profiles']['A']['prompt_text'] = 'changed'
    default.save(values)
    assert any(p['id'] == 'p2' for p in c2.values['llm']['providers'])
    assert c2.values['plugins']['gptsovits_voice']['config']['voice_profiles']['A']['prompt_text'] == 'changed'
    # ASR save from either core is visible to all; disabled config preserves defaults and no secret loss.
    values = c2.public_values()
    values['plugins']['asr']['config']['language'] = 'ja'
    c2.save(values)
    assert default.values['plugins']['asr']['config']['language'] == 'ja'
    values = default.public_values()
    values['llm']['providers'][0]['api_key'] = ''
    default.save(values)
    assert ws.view('c2').values['llm']['providers'][0]['api_key'] == 'test-secret'


def test_blank_core_sees_shared_profiles_and_saves_shared_edits(tmp_path):
    root, _ = setup(tmp_path)
    ws = WorkspaceConfig(root)
    ws.create('c2', '核心2')
    blank = ws.view('c2').values
    # A new core without a local plugin record still gets the shared GSV and LuvPet libraries.
    assert set(blank['plugins']['gptsovits_voice']['config']['voice_profiles']) == {'A'}
    assert set(blank['plugins']['luvpet']['config']['profiles']) == {'x'}
    # But it does not inherit another core's local enablement or active selection.
    assert blank['plugins']['gptsovits_voice']['enabled'] is False
    assert blank['plugins']['luvpet']['enabled'] is False
    assert blank['plugins']['gptsovits_voice']['config'].get('active_profile') != 'A'
    # Editing shared profiles from the blank core updates the shared library only.
    values = ws.view('c2').public_values()
    values['plugins']['gptsovits_voice']['enabled'] = True
    values['plugins']['gptsovits_voice']['config']['active_profile'] = 'A'
    values['plugins']['gptsovits_voice']['config']['voice_profiles']['A']['prompt_text'] = 'changed-by-c2'
    values['plugins']['luvpet']['config']['profiles']['x']['source_path'] = 'changed-by-c2.json'
    ws.view('c2').save(values)
    assert ws.view('default').values['plugins']['gptsovits_voice']['enabled'] is True
    assert ws.view('default').values['plugins']['gptsovits_voice']['config']['voice_profiles']['A']['prompt_text'] == 'changed-by-c2'
    assert ws.view('default').values['plugins']['luvpet']['config']['profiles']['x']['source_path'] == 'changed-by-c2.json'
    assert ws.view('default').values['plugins']['luvpet']['enabled'] is False
    raw = yaml.safe_load((root / 'config.yaml').read_text(encoding='utf-8'))
    assert 'voice_profiles' not in raw['cores']['c2']['values']['plugins']['gptsovits_voice']['config']
    assert 'profiles' not in raw['cores']['c2']['values']['plugins']['luvpet']['config']


def test_removed_profile_referenced_by_stopped_core_is_blocked(tmp_path):
    root, _ = setup(tmp_path)
    ws = WorkspaceConfig(root)
    ws.create('c2', '核心2')
    values = ws.view('default').public_values()
    del values['plugins']['gptsovits_voice']['config']['voice_profiles']['A']
    with pytest.raises(ValueError):
        ws.view('default').save(values)
    assert 'A' in ws.view('default').values['plugins']['gptsovits_voice']['config']['voice_profiles']
