import json
from pathlib import Path
import shutil

import pytest

from core.bootstrap import Application
from core.contracts import RawInput, LLMResponse
from plugins.l2d_stickers.host import create_host
from plugins.l2d_stickers.plugin import select_costume
from core.sdk.whitelist import permits_turn as eligible
from plugins.l2d_stickers import render


def test_personas():
    profiles = {'A': {'costumes': {'1': {'model_path': 'A1'}, '2': {'model_path': 'A2', 'enabled': False}}},
                'B': {'costumes': {'1': {'model_path': 'B1'}, '2': {'model_path': 'B2'}}}}
    for profile in profiles.values():
        for costume in profile['costumes'].values():
            costume['mappings'] = {'happy': {}}
    profiles['B'].update(mode='固定', active_costume='2')
    a = dict(active_profile='A', profiles=profiles)
    b = dict(active_profile='B', profiles=profiles, follow=False)
    assert select_costume(a.get, 'unknown')['model_path'] == 'A1'
    assert select_costume(a.get, 'B')['model_path'] == 'B2'
    assert select_costume(b.get, 'A')['model_path'] == 'B2'
    assert select_costume(dict(b, follow=True).get, 'A')['model_path'] == 'A1'
    profiles['A'].update(mode='固定', active_costume='')
    empty = dict(b, follow=True)
    assert select_costume(empty.get, 'A')['model_path'] == 'A1'
    assert select_costume(empty.get, 'B')['model_path'] == 'B2'
    profiles['A']['costumes']['1']['enabled'] = False
    assert select_costume(b.get, 'A')['model_path'] == 'B2'
    assert select_costume(dict(b, follow=True).get, 'A')['model_path'] == 'B2'


def test_editor_reload_with_cached_old_renderer(monkeypatch):
    import runpy

    folder = Path(__file__).parents[1]
    lock = render.LOCK
    monkeypatch.delattr(render, 'timing_config')
    editor = runpy.run_path(str(folder / 'host.py'))
    assert editor['render'].timing_config({}.get)['fps'] == 10
    monkeypatch.setattr(render, 'SOURCE_MTIME', 0)
    entry = runpy.run_path(str(folder / 'plugin.py'))
    assert entry['render'] is editor['render']
    assert render.SOURCE_MTIME == (folder / 'render.py').stat().st_mtime_ns
    assert render.LOCK is lock


def test_private_output_settings(tmp_path):
    from core.config.workspace import WorkspaceConfig

    folder = tmp_path / 'plugins/l2d_stickers'
    folder.mkdir(parents=True)
    shutil.copy(Path(__file__).parents[1] / 'manifest.yaml', folder)
    workspace = WorkspaceConfig(tmp_path)
    first = workspace.view('default')
    values = first.public_values()
    values['plugins']['l2d_stickers'] = {'enabled': True, 'config': {
        'channels': ['web'], 'conversation_whitelist': '*', 'gif_fps': 10}}
    first.save(values)
    workspace.create('other', '其他', copy_from='default')
    other = workspace.view('other')
    values = other.public_values()
    values['plugins']['l2d_stickers']['config'].update(
        channels=['napcatqq'], conversation_whitelist='', gif_fps=15)
    other.save(values)
    saved = WorkspaceConfig(tmp_path)
    original = saved.view('default').values['plugins']['l2d_stickers']['config']
    assert original['channels'] == ['web'] and original['conversation_whitelist'] == '*'
    assert original['gif_fps'] == 15
    second = saved.view('other').values['plugins']['l2d_stickers']['config']
    assert second['channels'] == ['napcatqq'] and second['conversation_whitelist'] == ''


def test_channel_and_conversation_filters():
    from dataclasses import replace
    raw = RawInput('napcatqq', '1', 'group', '123', '456', 'hello')
    key = 'napcatqq:group:123'
    assert eligible(raw, {'napcatqq'}, {key})
    assert eligible(replace(raw, user_id='789'), {'*'}, {key})
    assert not eligible(raw, set(), {'*'})
    assert not eligible(raw, {'*'}, set())
    for change in [dict(channel='web'), dict(conversation_type='private'),
                   dict(conversation_id='12')]:
        assert not eligible(replace(raw, **change), {'*'}, {key})


@pytest.mark.parametrize('chance,choice,count,filters', [
    (0, 'happy', 1, {}), (100, '', 1, {}), (100, 'happy', 2, {}),
    (100, 'happy', 1, {'channels':['napcatqq']}),
    (100, 'happy', 1, {'conversation_whitelist':''}),
    (100, 'happy', 1, {'conversation_whitelist':'*, !web:123'}),
    (100, 'happy', 2, {'conversation_whitelist':'web:123, web:other'}),
])
async def test_reply(tmp_path, monkeypatch, chance, choice, count, filters):
    root = Path(__file__).resolve().parents[3]
    for folder in ['plugins/l2d_stickers', 'personas']:
        shutil.copytree(root/folder, tmp_path/folder, ignore=shutil.ignore_patterns('tests','__pycache__'))
    app = Application(tmp_path)
    costume = {'model_path': 'actor', 'mappings': {'happy': {'motion': 'smile'}}}
    cfg = {'l2d_stickers': {'enabled': True, 'config': {**filters, 'willingness': chance, 'active_profile': 'A',
           'profiles': {'A': {'costumes': {'1': costume}}}}}}
    app.config.values['plugins'] = cfg
    app.plugins.reload(cfg)
    monkeypatch.setattr('plugins.l2d_stickers.environment.shared.start', lambda owner: None)
    host = create_host(app)
    await host.start()
    prompts = []

    class Router:
        async def generate(self, packet, ctx, **kwargs):
            prompts.append(packet.system)
            return LLMResponse(json.dumps({'reply': 'hello', 'l2d_sticker': choice}), model='test')

    def fake(path, pair, fmt, directory, framing, size, timing):
        assert timing['mode'] == '自动时长' and timing['fps'] == 10
        assert path == 'actor' and pair['motion'] == 'smile'
        image = tmp_path/'a.gif'
        image.write_bytes(b'GIF89a')
        return image, False

    monkeypatch.setattr(render, 'render', fake)
    app.defaults.router = app.agent.router = Router()
    try:
        result = await app.kernel.handle(RawInput('web','1','private','123','local','hello'))
        assert result.outcome == 'ok'
        assert ('l2d_sticker' in prompts[0]) == (count == 2 or choice == '')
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
    monkeypatch.setattr(render, 'encode', lambda frames, gif, framing, size, duration, compression:
                        (b'gif' if compression == '高清' else compression.encode()) if gif else b'png')
    png, cached = render._render(actor, {}, 'PNG', '', worker=True)
    assert not cached and png.read_bytes() == b'png'
    assert render.render(actor, {}, 'PNG') == (png, True)
    gif, cached = render._render(actor, {}, 'GIF', '', worker=True)
    assert not cached and gif.read_bytes() == b'gif'
    timing = render.timing_config({}.get)
    assert render.render(actor, {}, 'GIF', timing=timing) == (gif, True)
    other, hit = render._render(actor, {}, 'GIF', '', timing=dict(timing, fps=15), worker=True)
    assert not hit and other != gif
    assert render.render(actor, {}, 'PNG', timing=dict(timing, fps=15))[1]
    asset.write_bytes(b'updated')
    assert render._render(actor, {}, 'PNG', '', worker=True)[0] != png
    assert len(calls) == 4
    compact = render.timing_config({'gif_compression': '均衡'}.get)
    compressed, hit = render._render(actor, {}, 'GIF', '', timing=compact, worker=True)
    assert not hit and compressed.read_bytes() == '均衡'.encode()
    assert render.render(actor, {}, 'GIF', timing=compact) == (compressed, True)
    assert render._render(actor, {}, 'GIF', '', worker=True)[0] != compressed
    with pytest.raises(ValueError, match='压缩等级'):
        render.render(actor, {}, 'GIF', timing=dict(timing, compression='未知'))
    upper, _ = render._render(actor, {}, 'PNG', '', '上半身', 512, worker=True)
    small, _ = render._render(actor, {}, 'PNG', '', '上半身', 256, worker=True)
    assert len({upper, small, png, render.render(actor, {}, 'PNG')[0]}) == 4


def test_recording_plan(tmp_path):
    timing = render.timing_config({'gif_frames': 31}.get)
    assert timing['fps'] == 16
    row = {'File': 'resource-1.motion3.json'}
    motion = tmp_path / row['File']
    motion.write_text('{"Meta":{"Duration":3.067,"Loop":true}}')
    plan = render.recording_plan
    assert plan(timing, tmp_path, row) == dict(duration_cs=307, frames=49)
    assert plan(dict(timing, maximum=1), tmp_path, row) == dict(duration_cs=100, frames=16)
    fixed = dict(timing, mode='固定时长', fixed=1.5)
    assert plan(fixed, tmp_path, row) == dict(duration_cs=150, frames=24)
    assert plan(dict(fixed, maximum=1), tmp_path, {})['duration_cs'] == 100
    assert plan(dict(timing, fallback=1.25), tmp_path, {}) == dict(duration_cs=125, frames=20)
    motion.write_text('{"Meta":{"Duration":0}}')
    assert plan(timing, tmp_path, row)['duration_cs'] == 200
    (tmp_path/'resource-2.mtn').write_text('$fps=4\nPARAM_X=1,2,3\n')
    assert plan(timing, tmp_path, {'file':'resource-2.mtn'})['duration_cs'] == 75
    for bad in [dict(fps=31), dict(fps=0), dict(maximum=-1), dict(fixed=11)]:
        with pytest.raises(ValueError):
            plan(dict(timing, **bad), tmp_path, row)


@pytest.mark.parametrize('level,colors', [('无损', 255), ('高清', 127), ('均衡', 63), ('极致压缩', 31)])
def test_gif_compression(level, colors):
    import io
    from PIL import Image, ImageSequence

    frames = []
    for x in (0, 16):
        frame = Image.new('RGBA', (128, 128))
        for y in range(128):
            frame.paste((y, 0, 0, 255), (x, y, x + 112, y + 1))
        frames.append(frame)
    image = Image.open(io.BytesIO(render.encode(frames, True, '全身', 128, 20, level)))
    assert image.size == (128, 128) and image.n_frames == 2
    assert image.info['transparency'] == colors
    for original, decoded in zip(frames, ImageSequence.Iterator(image)):
        assert decoded.info['duration'] == 100
        rgba = decoded.convert('RGBA')
        assert rgba.getchannel('A').tobytes() == original.getchannel('A').tobytes()
        assert len(rgba.getcolors()) <= colors + 1


@pytest.mark.parametrize('count', [1, 2, 20, 31, 60])
def test_gif_duration(count):
    import io
    from PIL import Image, ImageSequence

    frames = [Image.new('RGBA', (16, 16), (i * 4, 0, 0, 255)) for i in range(count)]
    image = Image.open(io.BytesIO(render.encode(frames, True, '全身', 128, 307)))
    assert image.n_frames == count
    assert sum(frame.info['duration'] for frame in ImageSequence.Iterator(image)) == 3070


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
