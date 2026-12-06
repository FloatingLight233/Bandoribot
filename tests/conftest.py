from pathlib import Path
import shutil
import pytest
from core.bootstrap import Application
from core.contracts import RawInput
import uuid


@pytest.fixture
def app(tmp_path):
    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root / 'personas', tmp_path / 'personas')
    shutil.copytree(root / 'plugins', tmp_path / 'plugins')
    instance = Application(tmp_path)
    yield instance
    instance.close()


def raw(text='你好', cid='one', kind='private', mid=None, uid='alice', channel='cli'):
    return RawInput(channel, mid or uuid.uuid4().hex, kind, cid, uid, text)
