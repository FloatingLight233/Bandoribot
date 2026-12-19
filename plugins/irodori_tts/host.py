"""Shared native process, synthesis queue and model-router access."""
import asyncio
from functools import lru_cache
import secrets
import io
import json
import logging
import os
import re
from urllib.parse import unquote
from pathlib import Path
import subprocess
import socket
import yaml
import sys
import time
from types import SimpleNamespace
from uuid import uuid4
import wave

import httpx
from core.contracts import PromptPacket, digest
from core.services.plugin_resources import core_path, shared_resource

HERE = Path(__file__).resolve().parent
DATA = HERE.parents[1] / 'data/irodori_tts'
LOG = logging.getLogger('bandoribot.plugin.irodori_tts')


def synthesis_seed(cfg):
    seed = cfg.get('seed', '')
    return secrets.randbits(31) if seed == '' else seed


def payload(cfg, profile, root, text, style):
    def path(value):
        if not value.strip():
            raise ValueError('模型或音频路径为空')
        return str((root / value.strip()).resolve(strict=True))

    body = {k: cfg[k] for k in ('device', 'model_precision', 'codec_precision', 'fast_load',
                                 'cuda_graph', 'num_steps')}
    body['seed'] = synthesis_seed(cfg)
    lora = profile['weights'] == 'LoRA'
    body.update(text=text, style_caption=style, use_lora=lora, codec_path=path(cfg['codec_path']),
                checkpoint=path(profile['base' if lora else 'merged']))
    if lora and profile['lora'].strip():
        adapter = Path(path(profile['lora']))
        body['lora_path'] = str(adapter.parent if adapter.is_file() else adapter)
    if profile['voice'] == 'ref_voice':
        body['reference_wav'] = path(profile['reference'])
    else:
        body['voice_caption'] = profile['caption']
    return body


def rust_request(cfg, profile, text, style):
    root = (HERE.parents[2] / cfg['rust_root'].strip()).resolve()
    binary = (HERE.parents[2] / cfg['rust'].strip()).resolve()
    if binary.is_dir():
        binary /= 'irodori.exe'
    if binary.name.lower() != 'irodori.exe' or not binary.is_file():
        raise ValueError('请选择含 irodori.exe 的目录')

    def resource(value, filename):
        if not value.strip():
            raise ValueError('RSVK 资源路径为空')
        path = (root / value.strip()).resolve(strict=True)
        if path.is_dir():
            path /= filename
        if path.name != filename or not path.is_file():
            raise ValueError(f'RSVK 需要 {filename}')
        return path.parent

    model = resource(profile['merged' if profile['rust_weights'] == '合并' else 'base'], 'model.safetensors')
    codec = resource(cfg['codec_path'], 'weights.pth')
    for name in ('tokenizer.json', 'tokenizer_config.json'):
        if not (model / 'tokenizer' / name).is_file():
            raise ValueError(f'RSVK 缺少 tokenizer/{name}')
    body = dict(text=text, style_caption=style, seed=synthesis_seed(cfg), num_steps=cfg['num_steps'],
                response_format='wav')
    if profile['voice'] == 'ref_voice':
        ref = (root / profile['reference'].strip()).resolve(strict=True)
        if not ref.is_file():
            raise ValueError('参考音频路径无效')
        body['reference_audio'] = str(ref)
    else:
        body['voice_caption'] = profile['caption']
    return (binary, model, codec), body


@lru_cache(maxsize=64)
def _cached_pitch(path, mtime_ns, size, inode):
    return median_pitch(path)


def reference_pitch(path):
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return _cached_pitch(path, stat.st_mtime_ns, stat.st_size, stat.st_ino)


def median_pitch(source):
    """Estimate typical voiced F0. Ignore silence, noise and very short samples."""
    try:
        import numpy as np
        import soundfile as sf
        with sf.SoundFile(source) as f:
            rate = f.samplerate
            samples = f.read(rate * 20, always_2d=True).mean(axis=1)
    except (ImportError, OSError, RuntimeError, ValueError):
        return None
    stride = max(1, rate // 8000)
    rate /= stride
    samples = samples[::stride]
    window = int(rate * .05)
    if window < 100:
        return None
    pitches = []
    for start in range(0, len(samples) - window, int(rate * .02)):
        frame = samples[start:start + window]
        frame = frame - frame.mean()
        if frame.std() < .012:
            continue
        corr = np.correlate(frame, frame, 'full')[window - 1:]
        lo, hi = int(rate / 520), int(rate / 75)
        lag = lo + corr[lo:hi].argmax()
        if corr[lag] > .45 * corr[0]:
            pitches.append(rate / lag)
    return float(np.median(pitches)) if len(pitches) >= 15 else None


class Service:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.pending = self.users = 0
        self.process = self.key = None

    async def close(self):
        process = self.process
        if process and process.poll() is None:
            process.terminate()
            try:
                await asyncio.to_thread(process.wait, timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait)
        self.process = self.key = None

    async def ensure_rust(self, client, resources, cfg):
        binary, model, codec = resources
        backend, device, dtype = cfg['rust_backend'], cfg['rust_device'], cfg['rust_precision']
        port = cfg['port']
        key = ('RSVK', resources, backend, device, dtype, port)
        if self.key != key or not self.process or self.process.poll() is not None:
            await self.close()
            with socket.socket() as probe:
                try:
                    probe.bind(('127.0.0.1', port))
                except OSError as exc:
                    raise RuntimeError('RSVK 端口被占用') from exc
            DATA.mkdir(parents=True, exist_ok=True)
            config = DATA / 'rsvk.yaml'
            config.write_text(yaml.safe_dump({'model': {'path': str(model), 'codec_path': str(codec)}},
                                             allow_unicode=True), encoding='utf8')
            env = os.environ.copy()
            env.pop('IRODORI_MODELS', None)
            self.process = subprocess.Popen(
                [str(binary), 'serve', '--config', str(config), '--bind', f'127.0.0.1:{port}',
                 '--backend', backend, '--device', str(device), '--dtype', dtype],
                cwd=binary.parent, env=env, creationflags=getattr(subprocess, 'CREATE_NEW_CONSOLE', 0))
            self.key = key
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(f'RSVK 已退出，检查设备 {backend}:{device} 和模型目录')
            try:
                response = await client.get('/healthz', timeout=2)
                if response.status_code != 200 or response.json().get('backend') != backend:
                    raise RuntimeError('RSVK 服务不匹配')
                return
            except httpx.TransportError:
                await asyncio.sleep(.3)
        await self.close()
        raise TimeoutError('RSVK 启动超时')

    async def ensure(self, client, root, cfg):
        if not (root / 'irodori_tts/inference_runtime.py').is_file():
            raise ValueError('Irodori-TTS路径无效')
        python = sys.executable
        if Path(python).name.lower() == 'pythonw.exe':
            python = str(Path(python).with_name('python.exe'))
        key = (root, python, cfg['port'])
        if self.key != key or not self.process or self.process.poll() is not None:
            await self.close()
            DATA.mkdir(parents=True, exist_ok=True)
            self.instance = uuid4().hex
            env = dict(os.environ, IRODORI_ROOT=str(root), IRODORI_PORT=str(cfg['port']),
                       IRODORI_HOST='127.0.0.1', IRODORI_INSTANCE=self.instance,
                       IRODORI_TEMP=str(DATA / 'runtime'), PYTHONUTF8='1')
            self.process = subprocess.Popen(
                [python, '-u', '-B', str(HERE / 'service_console.py'),
                 str(DATA / 'service.log'), str(HERE / 'api.py')],
                cwd=root, env=env, creationflags=getattr(subprocess, 'CREATE_NEW_CONSOLE', 0))
            self.key = key
        for _ in range(240):
            if self.process.poll() is not None:
                raise RuntimeError('服务启动失败，查看 data/irodori_tts/service.log')
            try:
                r = await client.get('/health', timeout=2)
                if r.status_code != 200 or r.json().get('instance') != self.instance:
                    raise RuntimeError('服务端口被占用')
                return
            except httpx.TransportError:
                await asyncio.sleep(.5)
        raise TimeoutError('服务启动超时')


class Host:
    def __init__(self, application):
        self.app = application
        self.service = shared_resource(application, 'irodori_tts:service', Service) or Service()
        self.cleaner = None

    async def start(self):
        self.voice = self.app.plugins.capabilities['expression:irodori_controller']()
        self.voice.host = self
        self.cfg = dict(self.voice.cfg)
        workspace = getattr(self.app, 'workspace', None)
        if self.cfg['port'] == getattr(workspace, 'management_port', None):
            # Older saved profiles used the WebUI default of 8765.
            self.cfg['port'] = 18765 if self.cfg['port'] != 18765 else 18766
            LOG.warning('Irodori 端口与管理服务冲突，本次使用 %s', self.cfg['port'])
        self.voice.settings.audio_dir = core_path(self.app, DATA, 'audio')
        self.service.users += 1
        if self.cfg['cleanup']:
            self.cleaner = asyncio.create_task(self.cleanup())

    async def cleanup(self):
        directory = self.voice.settings.audio_dir
        while True:
            try:
                await asyncio.to_thread(self.expire, directory, time.time() - self.cfg['hours'] * 3600)
            except OSError:
                LOG.warning('Irodori 音频清理失败')
            await asyncio.sleep(600)

    @staticmethod
    def expire(directory, cutoff):
        for path in directory.glob('*.wav'):
            side = path.with_suffix('.json')
            if path.is_symlink() or side.is_symlink() or not side.is_file() or path.stat().st_mtime >= cutoff:
                continue
            try:
                record = json.loads(side.read_text('utf-8'))
            except ValueError:
                continue
            if isinstance(record, dict) and record.get('absolute_file') == str(path) and record.get('turn_id'):
                path.unlink(missing_ok=True)
                side.unlink(missing_ok=True)

    def reserve(self):
        if self.service.pending >= self.cfg['max_pending']:
            LOG.warning('Irodori 队列已满')
            return False
        self.service.pending += 1
        return True

    def release(self, task):
        self.service.pending -= 1

    async def ask(self, purpose, instruction, meta):
        system = instruction + '只输出 JSON 对象，结果放在 value 字符串字段中。'
        messages = ({'role': 'system', 'content': system}, {'role': 'user', 'content': meta['text']})
        packet = PromptPacket(system, messages, (), digest(messages),
                              generation_params={'response_format': {'type': 'json_object'}})
        ctx = SimpleNamespace(config=self.app.config.snapshot(), turn_id='irodori-' + uuid4().hex,
                              usage_turn_id=meta['turn_id'], conversation_key=meta['core_conversation_key'], trace=[])
        response = await asyncio.wait_for(self.app.services.invoke(
            packet, ctx, role=self.cfg[purpose + '_model'], plugin_id='irodori_tts', purpose=purpose), 120)
        result = json.loads(response.text)
        return result if meta.get('recover_style') else result['value']

    async def synthesize(self, profile, text, style):
        cfg = self.cfg
        rust = cfg['engine'] == 'RSVK'
        if rust:
            resources, body = rust_request(cfg, profile, text, style)
        else:
            root = (HERE.parents[2] / cfg['root'].strip()).resolve()
            body = payload(cfg, profile, root, text, style)
        async with self.service.lock:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{cfg['port']}",
                                         timeout=cfg['timeout'], trust_env=False) as client:
                if rust:
                    await self.service.ensure_rust(client, resources, cfg)
                else:
                    await self.service.ensure(client, root, cfg)

                async def request():
                    reply = await client.post('/v1/irodori/synthesize' if rust else '/tts', json=body)
                    if reply.is_error:
                        raise RuntimeError(f'Irodori HTTP {reply.status_code}，检查模型、音色和服务日志')
                    with wave.open(io.BytesIO(reply.content)) as audio:
                        if not audio.getnframes():
                            raise ValueError('音频为空')
                    return reply.content

                audio = await request()
                reference_path = body.get('reference_audio' if rust else 'reference_wav')
                if not cfg.get('pitch_check', False) or not reference_path:
                    return audio
                reference = await asyncio.to_thread(reference_pitch, reference_path)
                if not reference:
                    return audio
                pitch = await asyncio.to_thread(median_pitch, io.BytesIO(audio))
                if not pitch or pitch >= reference * .5:
                    return audio
                LOG.warning('Irodori 音高偏低，重试一次 reference=%.0f generated=%.0f', reference, pitch)
                body['seed'] = (body['seed'] + 1) % (2**31)
                retry = await request()
                new_pitch = await asyncio.to_thread(median_pitch, io.BytesIO(retry))
                if not new_pitch or new_pitch < reference * .5:
                    raise ValueError('重试后音高仍异常，跳过语音')
                return retry

    async def stop(self):
        self.voice.host = None
        tasks = [t for t in (self.cleaner, *self.voice.jobs.values()) if t and not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.service.users -= 1
        if not self.service.users:
            async with self.service.lock:
                if not self.service.users:
                    await self.service.close()


def create_host(application):
    return Host(application)


def install_progress():
    """Expose only stage, distribution name and per-file counts, never raw pip output."""
    result = {'running': True, 'message': '检查环境'}
    try:
        with (DATA / 'install.log').open('rb') as log:
            log.seek(max(0, log.seek(0, 2) - 512 * 1024))
            lines = log.read().decode('utf-8', errors='replace').splitlines()
    except OSError:
        return result
    stages = {'check': '检查环境', 'torch': 'PyTorch', 'dependencies': '推理依赖', 'verify': '验证环境'}
    stage = ''
    current = total = filename = None
    for line in lines:
        line = line.strip()
        if line.startswith('IRODORI_STAGE '):
            stage = stages.get(line.split()[-1], '')
            result['message'] = stage
        elif line.startswith('Progress '):
            match = re.fullmatch(r'Progress (\d+) of (\d+)', line)
            if match:
                current, total = map(int, match.groups())
            continue
        elif line.startswith(('Downloading ', 'Resuming download ')):
            filename = unquote(line.removeprefix('Resuming download ').removeprefix('Downloading ').split()[0].split('?')[0].split('/')[-1])
            name = re.match(r'[\w.]+(?:-[a-zA-Z_]+)*', filename)
            result['message'] = '下载 ' + (name[0][:60] if name else stage)
            current = total = None
            size = re.search(r'\((\d+(?:\.\d+)?) (kB|MB|GB)\)', line)
            if size:
                total = int(float(size[1]) * {'kB': 1000, 'MB': 10**6, 'GB': 10**9}[size[2]])
            continue
        elif line.startswith(('Collecting ', 'Using cached ', 'Requirement already satisfied:')):
            result['message'] = '解析依赖'
        elif line.startswith(('Building wheel', 'Preparing metadata', 'Installing build dependencies')):
            result['message'] = '构建依赖'
        elif line.startswith(('Installing collected packages:', 'Successfully installed')):
            result['message'] = '安装依赖'
        else:
            continue
        current = total = filename = None

    # A job started by the old editor has no pip byte counters. Its working
    # directory can contain pip's temporary wheel on Windows.
    if current is None and total and filename and re.fullmatch(r'[\w.+-]+\.whl', filename):
        try:
            current = max((p.stat().st_size for p in HERE.glob('pip-unpack-*/' + filename)
                           if not p.is_symlink() and not p.parent.is_symlink()), default=None)
        except OSError:
            pass
    if stage and stage != result['message']:
        result['message'] = stage + ' · ' + result['message']
    if current is not None:
        result['downloaded'] = current
        result['total'] = total
    return result


def create_editor(app):
    # Editor modules are re-imported on every request. Keep the job on the workspace.
    owner = getattr(app, 'workspace', None) or app
    if not hasattr(owner, '_irodori_install'):
        owner._irodori_install = SimpleNamespace(process=None)
    job = owner._irodori_install

    async def editor(operation, data):
        if operation not in ('install', 'status'):
            raise ValueError('Unknown operation')
        if job.process is not None and job.process.poll() is None:
            return install_progress()
        if operation == 'install':
            device = data.get('device', 'cuda')
            if device not in ('cpu', 'cuda'):
                raise ValueError('Invalid device')
            if sys.prefix == sys.base_prefix and not (Path(sys.prefix) / 'conda-meta').is_dir():
                return {'running': False, 'message': '请用本体虚拟环境启动'}
            DATA.mkdir(parents=True, exist_ok=True)
            temp = DATA / 'install-tmp'
            temp.mkdir(exist_ok=True)
            cache = DATA / 'pip-cache'
            cache.mkdir(exist_ok=True)
            env = dict(os.environ, TMPDIR=str(temp), TMP=str(temp), TEMP=str(temp),
                       PIP_CACHE_DIR=str(cache), PYTHONUTF8='1')
            with (DATA / 'install.log').open('wb') as log:
                job.process = subprocess.Popen(
                    [sys.executable, '-I', '-u', '-X', 'utf8', str(HERE / 'install.py'), device],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, cwd=DATA, env=env,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            return install_progress()
        if job.process is None:
            return {'running': False, 'message': ''}
        return {'running': False, 'message': '环境已就绪' if job.process.returncode == 0
                else '补全失败，查看 data/irodori_tts/install.log'}

    return editor
