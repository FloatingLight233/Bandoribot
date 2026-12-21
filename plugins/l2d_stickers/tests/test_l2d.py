import json
from pathlib import Path
import shutil

import pytest

from core.bootstrap import Application
from core.contracts import RawInput, LLMResponse
from plugins.l2d_stickers.host import create_host
from plugins.l2d_stickers.plugin import select_costume
from plugins.l2d_stickers import render


def test_personas():
    profiles = {'A': {'costumes': {'1': {'model_path': 'A1'}, '2': {'model_path': 'A2', 'enabled': False}}},
                'B': {'costumes': {'1': {'model_path': 'B1'}, '2': {'model_path': 'B2'}}}}
    a = dict(active_profile='A', profiles=profiles)
    b = dict(active_profile='B', profiles=profiles, follow=False, mode='固定', active_costume='2')
    assert select_costume(a.get, 'unknown')['model_path'] == 'A1'
    assert select_costume(a.get, 'B')['model_path'].startswith('B')
    assert select_costume(b.get, 'A')['model_path'] == 'B2'
    assert select_costume(dict(b, follow=True).get, 'A') is None


@pytest.mark.parametrize('chance,choice,count', [(0, 'happy', 1), (100, '', 1), (100, 'happy', 2)])
async def test_reply(tmp_path, monkeypatch, chance, choice, count):
    root = Path(__file__).resolve().parents[3]
    for folder in ['plugins/l2d_stickers', 'personas']:
        shutil.copytree(root/folder, tmp_path/folder, ignore=shutil.ignore_patterns('tests','__pycache__'))
    app = Application(tmp_path)
    costume = {'model_path': 'actor', 'mappings': {'happy': {'motion': 'smile'}}}
    cfg = {'l2d_stickers': {'enabled': True, 'config': {'willingness': chance, 'active_profile': 'A',
           'profiles': {'A': {'costumes': {'1': costume}}}}}}
    app.config.values['plugins'] = cfg
    app.plugins.reload(cfg)
    host = create_host(app)
    await host.start()
    prompts = []

    class Router:
        async def generate(self, packet, ctx, **kwargs):
            prompts.append(packet.system)
            return LLMResponse(json.dumps({'reply': 'hello', 'l2d_sticker': choice}), model='test')

    def fake(path, pair, fmt, directory, framing, size):
        assert path == 'actor' and pair['motion'] == 'smile'
        image = tmp_path/'a.gif'
        image.write_bytes(b'GIF89a')
        return image, False

    monkeypatch.setattr(render, 'render', fake)
    app.defaults.router = app.agent.router = Router()
    try:
        result = await app.kernel.handle(RawInput('web','1','private','123','local','hello'))
        assert result.outcome == 'ok'
        assert ('l2d_sticker' in prompts[0]) == bool(chance)
        assert len(result.committed.receipts) == count
    finally:
        await host.stop()
        app.close()


def test_migrated_costume_paths(tmp_path, monkeypatch):
    root = tmp_path / 'BandoriBotV2-MultiCore'
    monkeypatch.setattr(render, 'ROOT', root)
    relative = Path('data/luvpet/unpacked/abcd/costume-1.model3.json')
    old = tmp_path / 'BandoriBotV2' / relative
    old.parent.mkdir(parents=True)
    old.touch()
    assert render.resolve_costume(old) == old.resolve()
    current = root / relative
    current.parent.mkdir(parents=True)
    current.touch()
    assert render.resolve_costume(old) == current.resolve()
    assert render.resolve_costume(tmp_path / 'removed' / relative) == current.resolve()
    with pytest.raises(ValueError):
        render.resolve_costume(tmp_path / 'abcd' / current.name)
    with pytest.raises(ValueError):
        render.resolve_costume(old.with_name('viewer.json'))


def test_cache_reuse_and_invalidation(tmp_path, monkeypatch):
    folder = tmp_path / 'data/luvpet/unpacked/actor'
    folder.mkdir(parents=True)
    actor = folder / 'costume-1.model3.json'
    actor.write_text(json.dumps({'FileReferences': {'Moc': 'resource-1.moc3'}}))
    asset = folder / 'resource-1.moc3'
    asset.write_bytes(b'v1')
    monkeypatch.setattr(render, 'ROOT', tmp_path)
    monkeypatch.setattr(render, 'CACHE', tmp_path/'cache')
    monkeypatch.setattr(render, 'runtime', lambda directory: {})
    calls = []
    monkeypatch.setattr(render, 'capture', lambda files: calls.append(files['options']))
    monkeypatch.setattr(render, 'encode', lambda frames, gif, framing, size: b'gif' if gif else b'png')
    png, cached = render._render(actor, {}, 'PNG', '', worker=True)
    assert not cached and png.read_bytes() == b'png'
    assert render.render(actor, {}, 'PNG') == (png, True)
    gif, cached = render._render(actor, {}, 'GIF', '', worker=True)
    assert not cached and gif.read_bytes() == b'gif'
    asset.write_bytes(b'updated')
    assert render._render(actor, {}, 'PNG', '', worker=True)[0] != png
    assert len(calls) == 3
    upper, _ = render._render(actor, {}, 'PNG', '', '上半身', 512, worker=True)
    small, _ = render._render(actor, {}, 'PNG', '', '上半身', 256, worker=True)
    assert len({upper, small, png, render.render(actor, {}, 'PNG')[0]}) == 4


@pytest.mark.parametrize('gif,size', [(True, 256), (False, 512)])
def test_framing(gif, size):
    import io
    from PIL import Image

    frames = []
    for x in (20, 24):
        frame = Image.new('RGBA', (100, 130))
        frame.paste('red', (x, 10, x + 30, 62))
        frame.paste('blue', (10, 62, 90, 110))
        frames.append(frame)
    full = Image.open(io.BytesIO(render.encode(frames, gif, '全身', size)))
    upper = Image.open(io.BytesIO(render.encode(frames, gif, '上半身', size)))
    assert full.size == (round(size * .8), size)
    assert upper.size == (round(size * 34 / 52), size)
    assert upper.n_frames == (2 if gif else 1)
    assert upper.convert('RGBA').getpixel((0, 0))[3] == 255
    if gif:
        upper.seek(1)
        assert upper.convert('RGBA').getpixel((0, 0))[3] == 0
