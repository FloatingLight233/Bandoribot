"""Optional ASR, host audio capture and trusted conversation ingress.

No model/network/device work runs at import or editor construction time.
"""
from __future__ import annotations

import asyncio
from array import array
import base64
import importlib.util
import io
import json
import logging
from pathlib import Path
import queue
import re
import sys
import time
import uuid
import wave

from core.contracts import ConversationKey, RawInput, TrustedInvocation

LOG = logging.getLogger(__name__)
RATE = 16000
MAX_BYTES = 1024 * 1024


class VoiceError(ValueError):
    def __init__(self, code, message):
        self.code = code
        self.public_message = message
        super().__init__(message)


def wav_bytes(chunks):
    result = io.BytesIO()
    with wave.open(result, 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(b''.join(chunks))
    return result.getvalue()


class Service:
    def __init__(self, app):
        self.app = app
        self.active = False
        self.tokens = {}
        self.model = None
        self.model_key = None
        self.device = ''
        self.fallback = ''
        self.error = ''
        self.last_text = ''
        self.last_turn = ''
        self.lock = asyncio.Lock()
        self.pending = 0
        self.capture_task = None
        self.capture_mode = ''
        self.capture_owner = ''
        self.heartbeat = 0
        self.stream = None
        self.samples = queue.Queue(maxsize=64)
        self.capture_epoch = 0
        self.job = {'state': 'idle'}
        self.job_task = None
        self.deliveries = set()
        self.input_generation = 0
        self.capture_test = False
        self.test_results = []
        self.route_target = None
        self.preview_task = None
        self.partial_text = ''
        self.preview_at = 0

    def cfg(self, key, default=None):
        return self.app.config.values['plugins'].get('asr', {}).get('config', {}).get(key, default)

    @property
    def model_dir(self):
        return self.app.root / 'data' / 'faster_whisper' / 'models' / self.cfg('model', 'small')

    def dependencies(self):
        return {name: importlib.util.find_spec(name) is not None for name in ('faster_whisper', 'sounddevice')}

    def resolved_model_dir(self):
        value = self.cfg('model_path', '').strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1].strip()
        path = Path(value).expanduser() if value else self.model_dir
        if not path.is_absolute():
            path = self.app.root / path
        path = path.resolve()
        # Accept Windows Explorer's copied file path as well as its directory.
        if path.name.lower() == 'model.bin' and not path.is_dir():
            path = path.parent
        return path

    def status(self):
        return {'active': self.active, 'dependencies': self.dependencies(),
                'model_path': str(self.resolved_model_dir()),
                'model_loaded': self.model is not None, 'device': self.device,
                'fallback_reason': self.fallback, 'error': self.error,
                'mode': self.capture_mode, 'paused': bool(self.tokens),
                'pause_sources': list(self.tokens.values()),
                'playbacks': [{'token': key, **value} for key, value in self.tokens.items()],
                'last_text': self.last_text, 'last_turn': self.last_turn,
                'pending': self.pending, 'job': dict(self.job),
                'capture_test': self.capture_test, 'test_results': list(self.test_results),
                'capture_owner': self.capture_owner, 'partial_text': self.partial_text,
                'connected': bool(self.stream is not None and self.stream.active)}

    def pause(self, owner, reason):
        if not isinstance(owner, str) or not owner or len(owner) > 100:
            raise VoiceError('invalid_owner', '暂停来源无效')
        if len(self.tokens) >= 128:
            raise VoiceError('busy', '暂停令牌数量已达上限，请清理播放状态')
        token = uuid.uuid4().hex
        self.tokens[token] = {'owner': owner, 'reason': str(reason)[:200]}
        self.capture_epoch += 1  # Discard any continuous segment crossing a playback boundary.
        return token

    def resume(self, token):
        removed = self.tokens.pop(token, None) is not None
        if removed:
            self.capture_epoch += 1
        return {'released': removed, 'paused': bool(self.tokens)}

    def target(self, value=None):
        value = (value if value is not None else self.route_target if self.route_target is not None else self.cfg('target', '')).strip()
        channel = self.cfg('target_channel', 'web')
        if not value:
            raise VoiceError('target_required', '请先配置目标会话 ID')
        if value.startswith('['):
            try:
                parts = json.loads(value)
                if not isinstance(parts, list) or len(parts) != 5:
                    raise ValueError()
                conv = ConversationKey(*parts)
            except (ValueError, TypeError):
                raise VoiceError('invalid_target', '完整会话标识无效') from None
        else:
            kind, sep, cid = value.partition(':')
            if not sep or kind not in ('private', 'group') or not cid:
                raise VoiceError('invalid_target', '请填写 private:…、group:… 或选择完整会话')
            conv = ConversationKey('default', channel, kind, value)
        if (conv.tenant_id != 'default' or conv.conversation_type not in ('private', 'group')
                or not isinstance(conv.conversation_id, str) or not conv.conversation_id
                or not isinstance(conv.channel_id, str)):
            raise VoiceError('invalid_target', '目标会话无效')
        senders = set(self.app.defaults.senders)
        senders.update(k[8:] for k in self.app.plugins.capabilities if k.startswith('channel:'))
        if conv.channel_id not in senders:
            raise VoiceError('channel_unavailable', '目标通道未启用')
        return conv

    def _recognize(self, audio, language):
        from faster_whisper import WhisperModel
        path = self.resolved_model_dir()
        if path.is_file():
            raise VoiceError('invalid_model_path', '请选择 faster-whisper 模型目录或 model.bin 文件；不支持单独的 .pt 等模型文件')
        if not path.is_dir():
            raise VoiceError('model_missing', '模型目录不存在，请检查服务所在主机上的路径')
        if not (path / 'model.bin').is_file():
            raise VoiceError('model_missing', '所选目录中没有 model.bin，请选择包含它的模型目录，或直接填写 model.bin 路径')
        samples = self._decode_audio(audio)
        key = str(path)
        if self.model_key != key:
            self.model = None
            self.device = ''
            self.fallback = ''
        if self.model is None:
            # CPU-only by design: never probe or fall back from CUDA.
            self.model = WhisperModel(str(path), device='cpu', compute_type='int8',
                                      local_files_only=True)
            self.model_key, self.device = key, 'cpu'
        segments, _ = self.model.transcribe(samples, language=language or None, vad_filter=True)
        return ''.join(segment.text for segment in segments).strip()

    @staticmethod
    def _decode_audio(audio):
        import av
        import numpy as np
        chunks, size = [], 0
        with av.open(io.BytesIO(audio)) as container:
            resampler = av.AudioResampler(format='s16', layout='mono', rate=RATE)
            for frame in container.decode(audio=0):
                for output in resampler.resample(frame):
                    size += output.samples
                    if size > RATE * 30:
                        raise VoiceError('audio_too_long', '每段音频最多 30 秒，请切分后提交')
                    chunks.append(output.to_ndarray().reshape(-1))
            for output in resampler.resample(None):
                size += output.samples
                if size > RATE * 30:
                    raise VoiceError('audio_too_long', '每段音频最多 30 秒，请切分后提交')
                chunks.append(output.to_ndarray().reshape(-1))
        if not chunks:
            raise VoiceError('invalid_audio', '音频没有可解码的声音轨道')
        return np.concatenate(chunks).astype(np.float32) / 32768.0

    async def transcribe(self, audio, *, request_id='', language=None):
        if not self.active:
            raise VoiceError('disabled', '请先启用语音输入插件')
        if not isinstance(audio, bytes) or not 0 < len(audio) <= MAX_BYTES:
            raise VoiceError('invalid_audio', '音频不能为空且不能超过 1 MiB')
        if language is not None and (not isinstance(language, str) or not re.fullmatch('[a-z]{2,3}', language)):
            raise VoiceError('invalid_language', '语言应为 zh、ja、en 等代码')
        if not isinstance(request_id, str) or len(request_id) > 128:
            raise VoiceError('invalid_request', '请求标识过长或无效')
        if not self.dependencies()['faster_whisper']:
            raise VoiceError('dependency_missing', '请先安装语音识别依赖')
        if self.pending >= 4:
            raise VoiceError('busy', '识别队列已满，请稍后重试')
        self.pending += 1
        try:
            async with self.lock:
                if not self.active:
                    raise VoiceError('disabled', '语音输入插件已停用')
                worker = asyncio.create_task(asyncio.to_thread(self._recognize, audio, language or self.cfg('language', 'zh')))
                try:
                    text = await asyncio.shield(worker)
                except asyncio.CancelledError:
                    # A cancelled HTTP caller must not unlock a still-running CTranslate2 model.
                    await worker
                    raise
                except VoiceError:
                    raise
                except Exception:
                    LOG.exception('Voice transcription failed')
                    raise VoiceError('transcription_failed', '音频解码或模型推理失败，请检查音频、模型与运行环境') from None
                self.last_text = text
                return {'request_id': request_id, 'text': text, 'status': 'ok' if text else 'empty',
                        'device': self.device}
        finally:
            self.pending -= 1

    async def devices(self):
        if importlib.util.find_spec('sounddevice') is None:
            raise VoiceError('dependency_missing', '尚未安装录音依赖 sounddevice，请在 ASR 卡片点击「一键安装依赖」')
        def query_devices():
            import sounddevice as sd
            return [{'id': i, 'name': d['name'], 'channels': d['max_input_channels']}
                    for i, d in enumerate(sd.query_devices()) if d['max_input_channels'] > 0]
        try:
            return await asyncio.to_thread(query_devices)
        except Exception:
            LOG.exception('Host microphone enumeration failed')
            raise VoiceError('device_unavailable', '录音依赖已找到，但声卡初始化失败；请检查主机音频服务、驱动与核心日志') from None

    async def start_capture(self, mode, owner, *, test=False, target_key=None):
        if not self.active:
            raise VoiceError('disabled', '请先启用插件')
        if mode not in ('manual', 'continuous') or not isinstance(owner, str) or not owner or len(owner) > 100:
            raise VoiceError('invalid_mode', '录音模式或控制标识无效')
        if self.capture_task:
            raise VoiceError('busy', '请先停止当前录音')
        if not all(self.dependencies().values()):
            raise VoiceError('dependency_missing', '请先安装语音输入依赖')
        key = target_key if target_key is not None else self.cfg('target', '')
        if not isinstance(key, str):
            raise VoiceError('invalid_target', '目标会话无效')
        target = None if test else self.target(key)
        self.route_target = None if test else key
        self.capture_test = test
        if test:
            self.test_results.clear()
        self.partial_text = ''
        self.preview_at = 0
        workspace = getattr(self.app, 'workspace', None)
        resources = getattr(workspace, 'resources', None)
        if isinstance(resources, dict):
            holder = resources.get('asr:capture')
            if holder is not None and holder is not self and holder.capture_task and not holder.capture_task.done():
                raise VoiceError('busy', '麦克风正被另一个核心使用，请先停止那边的录音')
            resources['asr:capture'] = self
        self.capture_mode, self.capture_owner = mode, owner
        self.input_generation += 1
        self.heartbeat = time.monotonic()
        self.error = ''
        self.capture_task = asyncio.create_task(self._capture(mode, target, owner))

    async def stop_capture(self, owner=None, *, submit=False):
        if owner is not None and self.capture_owner != owner:
            raise VoiceError('not_owner', '录音由其他聊天室控制')
        task = self.capture_task
        if not submit:
            self.input_generation += 1
        self.capture_mode = ''
        try:
            if task:
                if not submit:
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        finally:
            workspace = getattr(self.app, 'workspace', None)
            resources = getattr(workspace, 'resources', None)
            if isinstance(resources, dict) and resources.get('asr:capture') is self:
                resources.pop('asr:capture', None)

    def preview(self, chunks):
        if not chunks or self.pending or (self.preview_task and not self.preview_task.done()):
            return
        now = time.monotonic()
        if now - self.preview_at < 2:
            return
        self.preview_at = now
        generation = self.input_generation
        async def recognize():
            try:
                result = await self.transcribe(wav_bytes(chunks))
                if generation == self.input_generation and self.capture_mode:
                    self.partial_text = result['text']
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.error = getattr(exc, 'public_message', '实时转写失败')
        self.preview_task = asyncio.create_task(recognize())

    async def _capture(self, mode, target, owner):
        chunks, frames, silent = [], 0, 0
        epoch = self.capture_epoch
        stream = None
        try:
            import sounddevice as sd
            while not self.samples.empty():
                self.samples.get_nowait()

            def callback(data, count, timing, status):
                try:
                    self.samples.put_nowait((bytes(data), self.capture_epoch, bool(status)))
                except queue.Full:
                    self.error = '音频队列溢出，请降低识别负载'

            device = self.cfg('device', -1)
            stream = sd.RawInputStream(samplerate=RATE, blocksize=480, channels=1,
                                       dtype='int16', device=None if device == -1 else device,
                                       callback=callback)
            self.stream = stream
            await asyncio.to_thread(stream.start)
            started = time.monotonic()
            while self.capture_mode == mode:
                if time.monotonic() - self.heartbeat > 15:
                    chunks = []
                    raise VoiceError('controller_disconnected', '聊天室连接已断开，录音已停止')
                if target is not None and self.target().key != target.key:
                    chunks = []
                    raise VoiceError('target_changed', '目标会话已改变，请重新开始录音')
                if not stream.active:
                    raise VoiceError('device_disconnected', '主机录音设备已断开')
                try:
                    block, block_epoch, overflow = self.samples.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(.02)
                    continue
                if mode == 'continuous':
                    if epoch != self.capture_epoch or block_epoch != self.capture_epoch or self.tokens:
                        chunks, frames, silent = [], 0, 0
                        epoch = self.capture_epoch
                        continue
                    if overflow:
                        chunks, frames, silent = [], 0, 0
                        continue
                    values = array('h', block)
                    if sys.byteorder != 'little':
                        values.byteswap()
                    rms = (sum(v * v for v in values) / max(1, len(values))) ** .5
                    voiced = rms >= self.cfg('energy_threshold', 500)
                    if voiced or chunks:
                        chunks.append(block)
                        frames += len(block) // 2
                        silent = 0 if voiced else silent + len(block) // 2
                    if frames >= RATE // 2:
                        self.preview(list(chunks))
                    if chunks and (silent >= RATE * self.cfg('silence_seconds', .8) or frames >= RATE * 30):
                        if frames - silent >= RATE * .25:
                            self._dispatch(wav_bytes(chunks), target, mode, owner)
                        chunks, frames, silent = [], 0, 0
                else:
                    remaining = RATE * 30 - frames
                    block = block[:remaining * 2]
                    chunks.append(block)
                    frames += len(block) // 2
                    if frames >= RATE // 2:
                        self.preview(list(chunks))
                    if frames >= RATE * 30 or time.monotonic() - started >= 30:
                        break
        except asyncio.CancelledError:
            chunks = []
            raise
        except Exception as exc:
            chunks = []
            self.error = getattr(exc, 'public_message', '主机录音失败，请检查设备与采样率')
            LOG.exception('Voice capture stopped')
        finally:
            if stream is not None:
                await asyncio.to_thread(stream.close)
            self.stream = None
            self.capture_mode = ''
            self.capture_task = None
        if mode == 'manual' and chunks:
            self._dispatch(wav_bytes(chunks), target, mode, owner)

    def _dispatch(self, audio, target, mode, owner):
        if len(self.deliveries) >= 4:
            self.error = '语音提交队列已满，当前片段已丢弃'
            return
        task = asyncio.create_task(self._deliver(audio, target, self.input_generation))
        self.deliveries.add(task)
        task.add_done_callback(self.deliveries.discard)

    async def _deliver(self, audio, target, generation):
        try:
            result = await self.transcribe(audio)
            if generation == self.input_generation:
                self.partial_text = result['text']
            if generation == self.input_generation:
                if target is None:
                    self.test_results.append({'text': result['text'], 'status': result['status'], 'time': time.time()})
                    del self.test_results[:-50]
                else:
                    await self.submit_text(result['text'], target)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.error = getattr(exc, 'public_message', '语音消息提交失败，请检查目标会话与通道')
            LOG.exception('Voice input delivery failed')

    async def submit_text(self, text, target):
        if not text or not self.active or self.target().key != target.key:
            return
        raw = RawInput(target.channel_id, 'voice:' + uuid.uuid4().hex,
                       target.conversation_type, target.conversation_id,
                       self.cfg('user_id', 'local'), text, thread_id=target.thread_id,
                       # Transcription is a distinct input modality: core treats it as the
                       # configured speaker's message, never as a profile fact by itself.
                       raw_meta={'asr': True, 'modality': 'audio_transcription',
                                 'asr_source': 'local_audio',
                                 'message_context': {'input_modality':'audio_transcription'}})
        result = await self.app.kernel.handle(raw, invocation=TrustedInvocation('user', 'web' if target.channel_id == 'web' else 'deny'))
        self.last_turn = str(getattr(result, 'turn_id', ''))
        if getattr(result, 'outcome', 'ok') not in ('ok', 'skipped'):
            self.error = '语音已识别，但聊天回合失败：' + str(result.outcome)

    def begin_job(self, operation):
        if self.job_task and not self.job_task.done():
            raise VoiceError('busy', '安装或下载正在进行')
        self.job = {'state': 'running', 'operation': operation}
        self.job_task = asyncio.create_task(self._job(operation))

    async def _job(self, operation):
        try:
            if operation == 'install':
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, '-m', 'pip', 'install', '-r', str(Path(__file__).with_name('requirements.txt')),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                if await proc.wait():
                    raise VoiceError('install_failed', '依赖安装失败，请检查网络或手动运行文档中的 pip 命令')
                importlib.invalidate_caches()
            else:
                if not self.dependencies()['faster_whisper']:
                    raise VoiceError('dependency_missing', '请先安装依赖')
                from faster_whisper.utils import download_model
                model = self.cfg('model', 'small')
                dest = self.model_dir
                dest.parent.mkdir(parents=True, exist_ok=True)
                await asyncio.to_thread(download_model, model, output_dir=str(dest),
                                        cache_dir=str(dest.parent / '.cache'))
            self.job = {'state': 'done', 'operation': operation}
        except Exception as exc:
            LOG.exception('Voice setup failed')
            self.job = {'state': 'failed', 'operation': operation,
                        'error': getattr(exc, 'public_message', '模型下载失败，请检查网络并重试')}


def service(app):
    if not hasattr(app, '_asr_service'):
        app._asr_service = Service(app)
    return app._asr_service


class Host:
    def __init__(self, app):
        self.app = app
        self.service = service(app)
        self.facade = None

    async def start(self):
        self.facade = self.app.plugins.capabilities['expression:asr']()
        self.service.active = True
        self.facade.service = self.service
        from importlib.util import spec_from_file_location, module_from_spec
        spec = spec_from_file_location('asr_media_adapter', Path(__file__).with_name('media_adapter.py'))
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        self.original_media = self.app.media
        self.adapter = module.AudioMedia(self.original_media, self.service)
        self.app.media = self.app.kernel.media = self.adapter

    async def stop(self):
        if getattr(self, 'adapter', None) is self.app.media:
            self.app.media = self.app.kernel.media = self.original_media
        self.service.active = False
        await self.service.stop_capture()
        if self.service.preview_task:
            self.service.preview_task.cancel()
            await asyncio.gather(self.service.preview_task, return_exceptions=True)
        tasks = list(self.service.deliveries)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.service.tokens.clear()
        if self.facade:
            self.facade.service = None


def create_host(app):
    return Host(app)


def create_editor(app):
    s = service(app)

    async def editor(operation, data):
        try:
            if operation == 'status':
                return s.status()
            if operation in ('install', 'download'):
                s.begin_job(operation)
                return s.status()
            if operation == 'devices':
                return {'devices': await s.devices()}
            if operation == 'transcribe':
                encoded = data.get('audio_base64', '')
                if not isinstance(encoded, str) or len(encoded) > 1400000:
                    raise VoiceError('invalid_audio', '音频过大或无效')
                try:
                    audio = base64.b64decode(encoded, validate=True)
                except ValueError:
                    raise VoiceError('invalid_audio', '音频必须为标准 Base64') from None
                return await s.transcribe(audio, request_id=data.get('request_id', ''), language=data.get('language'))
            if operation == 'start':
                await s.start_capture(data.get('mode'), data.get('owner'), test=data.get('test') is True, target_key=data.get('target_key'))
            elif operation == 'route':
                key = data.get('target_key')
                if not isinstance(key, str):
                    raise VoiceError('invalid_target', '目标会话无效')
                s.target(key)  # Validate before interrupting a working capture.
                if s.capture_owner == data.get('owner') and not s.capture_test and s.capture_mode:
                    if s.route_target != key:
                        mode = s.capture_mode
                        await s.stop_capture(data.get('owner'))
                        await s.start_capture(mode, data.get('owner'), target_key=key)
            elif operation == 'heartbeat':
                if s.capture_owner == data.get('owner'):
                    s.heartbeat = time.monotonic()
            elif operation == 'stop':
                await s.stop_capture(data.get('owner'), submit=data.get('submit') is True)
            elif operation == 'pause':
                if not s.active:
                    raise VoiceError('disabled', '语音输入插件未启用')
                return {'token': s.pause(data.get('owner'), data.get('reason', '播放语音'))}
            elif operation == 'resume':
                return s.resume(data.get('token'))
            else:
                raise VoiceError('unknown_operation', '未知语音输入操作')
            return s.status()
        except ValueError as exc:
            # Editors are loaded afresh per HTTP request; service errors may come
            # from an older module identity retained by the application lifecycle.
            if not hasattr(exc, 'code') or not hasattr(exc, 'public_message'):
                raise
            return {'status': 'error', 'code': exc.code, 'error': exc.public_message}
    return editor
