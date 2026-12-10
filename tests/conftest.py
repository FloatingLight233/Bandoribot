from pathlib import Path
import shutil
import pytest
import yaml
from core.bootstrap import Application
from core.contracts import RawInput
import uuid

# Tests must never depend on private persona assets. These fixtures are written
# into the temporary application root so the repository only needs shizuku.
TEST_PERSONAS = {
    'mashiro': ('仓田真白', 'A_仓田真白.md', '真白'),
    'tomori': ('高松灯', 'A_高松灯.md', '灯'),
}


def seed_test_personas(personas_root):
    personas_root.mkdir(parents=True, exist_ok=True)
    for pid, (name, filename, alias) in TEST_PERSONAS.items():
        folder = personas_root / pid
        if folder.exists():
            continue
        folder.mkdir(parents=True)
        meta = {'id': pid, 'name': name, 'version': '1.0.0', 'aliases': [alias],
                'trigger_names': [pid, name, alias]}
        (folder / 'persona.yaml').write_text(yaml.safe_dump(meta, allow_unicode=True, sort_keys=False), 'utf-8')
        (folder / filename).write_text(f'{name} 的测试人格基线。\n', 'utf-8')
        (folder / 'soul.md').write_text(f'{name} 的测试灵魂设定。\n', 'utf-8')


@pytest.fixture
def app(tmp_path):
    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root / 'personas', tmp_path / 'personas')
    seed_test_personas(tmp_path / 'personas')
    shutil.copytree(root / 'plugins', tmp_path / 'plugins')
    # Tests use the small seeded persona as the default so they never depend on
    # private local personas or their size.
    (tmp_path / 'config.yaml').write_text(
        yaml.safe_dump({'config_version': 2, 'persona': {'default': 'mashiro'}},
                       allow_unicode=True, sort_keys=False), 'utf-8')
    instance = Application(tmp_path)
    yield instance
    instance.close()


def raw(text='你好', cid='one', kind='private', mid=None, uid='alice', channel='cli'):
    return RawInput(channel, mid or uuid.uuid4().hex, kind, cid, uid, text)
