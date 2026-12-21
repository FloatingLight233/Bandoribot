"""One isolated, headless Chromium instance per uncached actor/action pair."""
import base64
import hashlib
import io
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from plugins.luvpet.plugin import catalog

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / 'data/l2d_stickers'
PLAYER = Path(__file__).with_name('player.js')
LOCK = threading.Lock()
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


def capture(files):
    from playwright.sync_api import sync_playwright
    from PIL import Image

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
        executable = os.getenv('L2D_CHROMIUM')
        # A previous Playwright install may already provide a full Chromium on Windows.
        if not executable and os.name == 'nt':
            browsers = Path(playwright.chromium.executable_path).parents[2]
            if not any(browsers.glob('chromium_headless_shell-*/**/chrome-headless-shell.exe')):
                installed = sorted(browsers.glob('chromium-*/chrome-win*/chrome.exe'))
                if installed:
                    executable = str(installed[-1])
        browser = playwright.chromium.launch(executable_path=executable, args=['--enable-unsafe-swiftshader'])
        try:
            page = browser.new_page(service_workers='block')
            page.route('**/*', route)
            page.goto(origin + 'index.html', timeout=15000)
            page.wait_for_function('window.stickerResult !== undefined', timeout=25000)
            result = page.evaluate('window.stickerResult')
        finally:
            browser.close()
    if 'error' in result:
        raise ValueError(result['error'][:200])
    return [Image.open(io.BytesIO(base64.b64decode(frame))).convert('RGBA') for frame in result['frames']]


def encode(frames, gif, framing, size):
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
    frames = [frame.crop(crop).resize(output, Image.Resampling.LANCZOS) for frame in frames]
    out = io.BytesIO()
    if gif:
        palette = []
        for frame in frames:
            image = frame.convert('RGB').quantize(255)
            image.paste(255, mask=frame.getchannel('A').point(lambda a: 255 if a < 100 else 0))
            palette.append(image)
        palette[0].save(out, 'GIF', save_all=True, append_images=palette[1:], transparency=255,
                        duration=100, disposal=2, loop=0, optimize=False)
    else:
        frames[0].save(out, 'PNG')
    return out.getvalue()


def render(path, pair, fmt, directory='', framing='全身', size=None):
    return _render(path, pair, fmt, directory, framing, size, worker=False)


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


def _render(path, pair, fmt, directory, framing='全身', size=None, *, worker):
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
                job = json.dumps([str(path), dict(pair), fmt, directory, framing, size])
                result = subprocess.run([sys.executable, '-m', 'plugins.l2d_stickers.render'],
                                        input=job, cwd=ROOT, capture_output=True, encoding='utf-8',
                                        env=dict(os.environ, TEMP=temp, TMP=temp, TMPDIR=temp, PYTHONUTF8='1'),
                                        timeout=38, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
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
        data = encode(capture(files), options['gif'], framing, size)
        with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as temp:
            temp.write(data)
        Path(temp.name).replace(target)
        return target, False



if __name__ == '__main__':
    _render(*json.load(sys.stdin), worker=True)
