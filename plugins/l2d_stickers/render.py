"""One isolated, headless Chromium instance per uncached actor/action pair."""
import base64
import hashlib
import io
import json
import math
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from plugins.luvpet.plugin import catalog
from plugins.l2d_stickers.environment import launch

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / 'data/l2d_stickers'
GIF_COLORS = {'无损': 255, '高清': 127, '均衡': 63, '极致压缩': 31}
DEFAULT_COMPRESSION = '高清'
PLAYER = Path(__file__).with_name('player.js')
SOURCE_MTIME = Path(__file__).stat().st_mtime_ns
LOCK = globals().get('LOCK') or threading.Lock()
VENDOR = {
    'live2dcubismcore.min.js': '913e10e881aa7abec8e65bbb8c2540db3fe9acf987c7537befa521f8a7f51009',
    'live2d.min.js': 'e4ea1f18bdd44b65394ffd5a1bab16982e88757d45134d1bd0737c8a6b3ddd08',
    'pixi.min.js': 'b88dfa8fc79ee50b7e511c4cf5e5c459fbc1c8569a40f6e2529b46995df0d7d9',
    'index.min.js': 'a5aa75ab6a92540e2a8e9e2eed678858fc6c947ff22f6ea728c802ea12d5f08d',
}


def runtime(directory):
    candidates = [Path(directory)] if directory else sorted((ROOT.parent / 'l2d model').glob('*/ControlPanel/web/vendor'))
    for folder in candidates:
        try:
            scripts = {name: (folder / name).read_bytes() for name in VENDOR}
        except OSError:
            continue
        if all(hashlib.sha256(data).hexdigest() == VENDOR[name] for name, data in scripts.items()):
            return scripts
    raise ValueError('请设置受支持的角色包 ControlPanel/web/vendor 目录')


class CapturedFrames:
    """Keep PNGs compressed between the bounds and encoding passes."""
    def __init__(self, data):
        self.data = data

    def __iter__(self):
        from PIL import Image

        for data in self.data:
            with Image.open(io.BytesIO(data)) as image:
                yield image.convert('RGBA')


def capture(files):
    from playwright.sync_api import sync_playwright

    origin = 'http://localhost/'
    types = {'.html': 'text/html', '.js': 'application/javascript', '.png': 'image/png',
             '.json': 'application/json', '.jpg': 'image/jpeg'}

    def route(request):
        url = request.request.url
        name = url.removeprefix(origin).split('?')[0]
        if not url.startswith(origin) or name not in files:
            request.abort()
            return
        request.fulfill(body=files[name], content_type=types.get(Path(name).suffix, 'application/octet-stream'))

    with sync_playwright() as playwright:
        browser = launch(playwright)
        try:
            page = browser.new_page(service_workers='block')
            page.route('**/*', route)
            page.goto(origin + 'index.html', timeout=15000)
            page.wait_for_function('window.stickerResult !== undefined', timeout=80000)
            error = page.evaluate('window.stickerResult.error')
            if error:
                raise ValueError(error[:200])
            data = []
            while batch := page.evaluate('window.stickerResult.frames.splice(0, 12)'):
                data.extend(base64.b64decode(frame) for frame in batch)
        finally:
            browser.close()
    return CapturedFrames(data)


def encode(frames, gif, framing, size, duration_cs=200, compression=DEFAULT_COMPRESSION):
    from PIL import Image

    bounds = [box for frame in frames if (box := frame.getbbox())]
    if not bounds:
        raise ValueError('人物图层为空，请检查衣装贴图')
    crop = tuple(fn(axis) for fn, axis in zip((min, min, max, max), zip(*bounds)))
    if framing == '上半身':
        left, top, right, bottom = crop
        bottom = top + max(1, round((bottom - top) * 0.52))
        # Recompute horizontal bounds without skirts and feet. Use one box for all frames.
        boxes = [box for frame in frames if (box := frame.crop((left, top, right, bottom)).getbbox())]
        crop = (left + min(box[0] for box in boxes), top,
                left + max(box[2] for box in boxes), bottom)
    width, height = crop[2] - crop[0], crop[3] - crop[1]
    scale = size / max(width, height)
    output = (max(1, round(width * scale)), max(1, round(height * scale)))
    resized = (frame.crop(crop).resize(output, Image.Resampling.LANCZOS) for frame in frames)
    out = io.BytesIO()
    if gif:
        # Reserve the last index of each power-of-two palette for transparency.
        colors = GIF_COLORS[compression]
        palette = []
        for frame in resized:
            image = frame.convert('RGB').quantize(colors)
            image.paste(colors, mask=frame.getchannel('A').point(lambda a: 255 if a < 100 else 0))
            palette.append(image)
        # GIF delays use centiseconds. Round boundaries to avoid cumulative drift.
        ticks = [round(i * duration_cs / len(palette)) for i in range(len(palette) + 1)]
        delays = [(b - a) * 10 for a, b in zip(ticks, ticks[1:])]
        palette[0].save(out, 'GIF', save_all=True, append_images=palette[1:], transparency=colors,
                        duration=delays, disposal=2, loop=0, optimize=False)
    else:
        next(resized).save(out, 'PNG')
    return out.getvalue()


def timing_config(get):
    return {
        'mode': get('gif_mode', '自动时长'),
        'compression': get('gif_compression', DEFAULT_COMPRESSION),
        'fps': get('gif_fps', (get('gif_frames', 20) + 1) // 2),
        'fallback': get('gif_default_duration', 2),
        'fixed': get('gif_fixed_duration', 2),
        'maximum': get('gif_max_duration', 6),
    }


def motion_seconds(folder, row):
    name = row.get('File', row.get('file', ''))
    if not re.fullmatch(r'resource-\d+\.[a-zA-Z0-9.]+', name):
        return None
    asset = (folder / name).resolve()
    if asset.parent != folder:
        raise ValueError('衣装资源路径无效')
    try:
        text = asset.read_text('utf-8-sig')
        if name.endswith('.mtn'):
            # Cubism 2 tracks contain one comma-separated value per frame.
            fps = 30.0
            samples = 0
            for line in text.splitlines():
                key, sep, values = line.strip().partition('=')
                if key.strip().lower() == '$fps':
                    fps = float(values)
                elif sep and not key.startswith(('#', '$')) and values.strip():
                    samples = max(samples, len(values.rstrip(',').split(',')))
            seconds = samples / fps if fps > 0 else 0
        else:
            seconds = float(json.loads(text)['Meta']['Duration'])
        return seconds if math.isfinite(seconds) and seconds > 0 else None
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


def recording_plan(timing, folder, row):
    fps = timing['fps']
    if type(fps) is not int or not 1 <= fps <= 30:
        raise ValueError('GIF 帧率须为 1–30 的整数')
    for key in ('fixed', 'fallback', 'maximum'):
        value = timing[key]
        if type(value) not in (int, float) or not 0.1 <= value <= 10:
            raise ValueError('GIF 录制秒数须在 0.1–10 之间')
    if timing['mode'] == '固定时长':
        seconds = timing['fixed']
    elif timing['mode'] == '自动时长':
        seconds = motion_seconds(folder, row) or timing['fallback']
    else:
        raise ValueError('请选择有效的 GIF 录制模式')
    duration = max(2, round(min(seconds, timing['maximum']) * 100))
    return dict(duration_cs=duration, frames=max(1, int(duration * fps / 100 + 0.5)))


def render(path, pair, fmt, directory='', framing='全身', size=None, timing=None):
    return _render(path, pair, fmt, directory, framing, size, timing, worker=False)


def resolve_costume(path):
    """Rebase LuvPet export paths copied from another installation."""
    source = Path(path).expanduser()
    export = Path('data/luvpet/unpacked')
    if (not re.fullmatch(r'costume-[\w-]+\.model3?\.json', source.name)
            or not source.parent.name or source.parent.name == '..'
            or not source.parent.parent.match(str(export))):
        raise ValueError('请先解析衣装，再使用导出的模型路径')
    # Only look inside known export roots. Never open an arbitrary imported path.
    roots = [ROOT / export]
    legacy = ROOT.parent / 'BandoriBotV2' / export
    if source.parent.parent == legacy:
        roots.append(legacy)
    for root in roots:
        candidate = (root / source.parent.name / source.name).resolve()
        if candidate.is_relative_to(root.resolve()) and candidate.is_file():
            return candidate
    raise ValueError(f'找不到已解包衣装 {source.parent.name}/{source.name}，请从原模型重新解析')


def _render(path, pair, fmt, directory, framing='全身', size=None, timing=None, *, worker):
    if fmt not in ('GIF', 'PNG') or framing not in ('全身', '上半身'):
        raise ValueError('请选择有效的输出格式和人物取景')
    maximum = 768 if fmt == 'GIF' else 1536
    if size is None:
        size = 384 if fmt == 'GIF' else 512
    if type(size) is not int or not 128 <= size <= maximum:
        raise ValueError(f'{fmt} 长边像素须为 128–{maximum} 的整数')
    path = resolve_costume(path)
    model = path.read_bytes()
    refs = json.loads(model)
    refs = refs.get('FileReferences', refs)
    groups = refs.get('Motions', refs.get('motions', {}))
    motion = pair.get('motion')
    expression = pair.get('expression')
    index = next(([group, i] for group, rows in groups.items() for i, row in enumerate(rows)
                  if group + ':' + row.get('Name', row.get('name', str(i))) == motion), None)
    exp = catalog(path)['expressions'].get(expression)
    if (motion and index is None) or (expression and exp is None):
        raise ValueError('映射中的动作或表情不存在')
    options = dict(model=path.name, motion=index, expression=exp, gif=fmt == 'GIF', framing=framing, size=size)
    if options['gif']:
        row = groups[index[0]][index[1]] if index else {}
        timing = timing or timing_config({}.get)
        compression = timing.get('compression', DEFAULT_COMPRESSION)
        if not isinstance(compression, str) or compression not in GIF_COLORS:
            raise ValueError('请选择有效的 GIF 压缩等级')
        options.update(recording_plan(timing, path.parent, row))
        options['compression'] = compression
    files = {path.name: model, 'options': json.dumps(options).encode(), 'player.js': PLAYER.read_bytes()}
    # LuvPet exports flat, numbered files. Never serve arbitrary paths or hit layers.
    resources = sorted(set(re.findall(rb'"(resource-\d+\.[a-zA-Z0-9.]+)"', model)))
    key = hashlib.sha256(model + files['options'] + files['player.js'])
    for raw in resources:
        asset = path.parent / raw.decode()
        if asset.resolve().parent != path.parent:
            raise ValueError('衣装资源路径无效')
        stat = asset.stat()
        key.update(f'{asset}:{stat.st_size}:{stat.st_mtime_ns}'.encode())
    target = CACHE / (key.hexdigest() + ('.gif' if options['gif'] else '.png'))
    if target.is_file():
        return target, True
    with LOCK:
        if target.is_file():
            return target, True
        CACHE.mkdir(parents=True, exist_ok=True)
        if not worker:
            # Keep Chromium temporary profiles and Playwright's event loop out of the bot.
            with tempfile.TemporaryDirectory(dir=CACHE, ignore_cleanup_errors=True) as temp:
                job = json.dumps([str(path), dict(pair), fmt, directory, framing, size, timing])
                result = subprocess.run([sys.executable, '-m', 'plugins.l2d_stickers.render'],
                                        input=job, cwd=ROOT, capture_output=True, encoding='utf-8',
                                        env=dict(os.environ, TEMP=temp, TMP=temp, TMPDIR=temp, PYTHONUTF8='1'),
                                        timeout=110, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                if result.returncode or not target.is_file():
                    import logging
                    logging.getLogger(__name__).error('Live2D worker: %s', result.stderr[-3000:])
                    raise ValueError('渲染失败，请检查模型资源、运行库和 Playwright 安装，详见日志')
                return target, False
        scripts = runtime(directory)
        files.update(scripts)
        files['index.html'] = ('<!doctype html><body>' + ''.join(
            f'<script src="{name}"></script>' for name in [*scripts, 'player.js'])).encode()
        files.update({raw.decode(): (path.parent / raw.decode()).read_bytes() for raw in resources})
        data = encode(capture(files), options['gif'], framing, size, options.get('duration_cs', 200),
                      options.get('compression', DEFAULT_COMPRESSION))
        with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as temp:
            temp.write(data)
        Path(temp.name).replace(target)
        return target, False



if __name__ == '__main__':
    _render(*json.load(sys.stdin), worker=True)
