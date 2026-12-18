"""LuvPet reply mirror; all network work belongs to the host lifecycle."""
import asyncio
import base64
import json
import logging
import re
import random
import io
import wave
from contextlib import asynccontextmanager
from pathlib import Path
from collections import OrderedDict
from types import SimpleNamespace
from core.contracts import conversation_of

LOG = logging.getLogger(__name__)


class ExConnectionError(Exception):
    pass


def ex_endpoint(cfg):
    return cfg('ex_url', 'ws://127.0.0.1:10086/api')


def catalog(path):
    model = Path(path).expanduser().resolve()
    data = json.loads(model.read_text(encoding='utf-8-sig'))
    refs = data.get('FileReferences', data)
    motions = {}
    for group, rows in refs.get('Motions', refs.get('motions', {})).items():
        if not re.fullmatch(r'(?:.*[\s_#-])?(?:motion|action|expression|exp)(?:[\s_#-].*)?', group, re.I):
            continue
        for i, row in enumerate(rows):
            if row.get('File', row.get('file', '')):
                name = row.get('Name', row.get('name', str(i)))
                key = f'{group}:{name}'
                motions[key] = {'type': 0, 'mtn': key}
    expressions = {row.get('Name', row.get('name', str(i))): i for i, row in
                   enumerate(refs.get('Expressions', refs.get('expressions', [])))}
    return {'motions': motions, 'expressions': expressions}



class Bridge:
    def __init__(self, ctx, *, load_model=True):
        self.cfg = ctx.get_plugin_config
        self.tasks = set()
        self.playback_tasks = set()
        self.asr_factory = None
        self.active = False
        self.lock = asyncio.Lock()
        profiles = self.cfg('profiles', {})
        active = self.cfg('active_profile', '')
        if profiles and active not in profiles:
            raise ValueError('请选择有效的 LuvPet 配置')
        profile = profiles.get(active, {})
        costumes = profile.get('costumes', {})
        selected = self.cfg('active_costume', '')
        if load_model and costumes and selected not in costumes:
            raise ValueError('请选择当前配置中的有效服装')
        self.profile = costumes.get(selected, {})
        path = self.profile.get('model_path', '')
        self.model = catalog(path) if path and load_model else {'motions': {}, 'expressions': {}}

    def schedule(self, frame):
        if not self.active or len(self.tasks) >= self.cfg('max_pending', 8):
            return
        task = asyncio.create_task(self.deliver(frame))
        self.tasks.add(task)
        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and t.exception():
                LOG.warning('Live2D delivery failed: %s', t.exception())
        task.add_done_callback(done)

    @staticmethod
    def pick(value):
        # Each candidate is an action/expression pair, sampled once per reply.
        if isinstance(value, (list, tuple)):
            return dict(random.choice(value)) if value else {}
        return dict(value)

    async def editor(self, operation, data):
        if operation == 'parse':
            from importlib import import_module
            module = import_module('plugins.luvpet.importer')
            return await asyncio.to_thread(module.parse, data)
        if operation == 'test_speech':
            text = data.get('text', 'BandoriBotV2 说话测试')
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
                raise ExConnectionError('测试文字需为 1–4000 字。')
            path = Path(data.get('audio_path', '')).expanduser()
            if not path.is_absolute() or path.suffix.lower() not in {'.wav', '.mp3', '.ogg'}:
                raise ExConnectionError('请选择 WAV、MP3 或 OGG 音频的本机绝对路径。')
            def read_audio():
                with path.open('rb') as stream:
                    return stream.read(8 * 1024 * 1024 + 1)
            contents = await asyncio.to_thread(read_audio)
            if not 0 < len(contents) <= 8 * 1024 * 1024:
                raise ExConnectionError('音频不能为空或超过 8 MiB。')
            if not ((contents.startswith(b'RIFF') and contents[8:12] == b'WAVE') or
                    contents.startswith((b'OggS', b'ID3')) or
                    (len(contents) > 1 and contents[0] == 255 and contents[1] & 224 == 224)):
                raise ExConnectionError('音频内容不是支持的 WAV、MP3 或 OGG 格式。')
            slot = self.cfg('model_id', 0)
            await self.send_test(11000, {'id':slot, 'text':text.strip(), 'duration':self.cfg('duration_ms',8000)})
            return await self.send_test(13500, {'id':slot, 'channel':0, 'type':1,
                'sound':base64.b64encode(contents).decode('ascii'), 'volume':self.cfg('volume',1.0),
                'delay':0, 'loop':False})
        if operation == 'test_connection':
            slot = self.cfg('model_id', 0)
            return await self.send_test(11000, {'id': slot, 'text': 'BandoriBotV2 连接测试', 'duration': 5000})
        model = catalog(data['model_path'])
        if operation == 'catalog':
            return model
        if operation == 'load_model':
            return await self.send_test(13000, {'id':self.cfg('model_id',0), 'file':model.get('entry_path', str(Path(data['model_path']).expanduser().resolve()))})
        if operation == 'test':
            import aiohttp
            kind, name = data['kind'], data['name']
            slot = self.cfg('model_id', 0)
            if kind == 'motion' and name in model['motions']:
                msg, payload = 13200, dict(id=slot, **model['motions'][name])
            elif kind == 'expression' and name in model['expressions']:
                msg, payload = expression_message(model['expressions'][name], slot)
            else:
                raise ValueError('Unknown test resource')
            return await self.send_test(msg, payload)
        if operation != 'compose' or not getattr(self, 'compose', None):
            raise ValueError('Enable plugin host to use LLM mapping editor')
        description = data.get('description', '')
        if not isinstance(description, str) or not 1 <= len(description.strip()) <= 8000:
            raise ValueError('Description must contain 1-8000 characters')
        result = await self.compose(model, description, data.get('mappings', {}), data.get('resource_meanings', ''))
        validate_mapping(result, model)
        return result

    async def send_test(self, msg, payload):
        import aiohttp
        endpoint = ex_endpoint(self.cfg)
        request = {'msg': msg, 'msgId': 1, 'data': payload}
        try:
            async with self.lock, self.playback_guard(
                    base64.b64decode(payload['sound']) if msg == 13500 and payload.get('type') == 1 else None,
                    '测试说话'):
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(endpoint, timeout=10) as ws:
                        await asyncio.wait_for(ws.send_json(request), 15)
                        await acknowledge(ws, 1)
        except (aiohttp.ClientError, OSError, TimeoutError) as exc:
            raise ExConnectionError(f'无法连接或发送到 LuvPet：{endpoint}（{type(exc).__name__}）。请检查 LuvPet 的 ExAPI 开关和显示地址。') from exc
        LOG.info('Live2D test transmitted endpoint=%s slot=%s msg=%s', endpoint, payload['id'], msg)
        return {'sent': True, 'endpoint': endpoint, 'slot': payload['id'], 'request': request}

    @staticmethod
    def audio_duration(contents):
        try:
            with wave.open(io.BytesIO(contents), 'rb') as stream:
                duration = stream.getnframes() / stream.getframerate()
        except (wave.Error, EOFError, ZeroDivisionError):
            try:
                from mutagen import File
                duration = File(io.BytesIO(contents)).info.length
            except (ImportError, AttributeError, ValueError, OSError) as exc:
                raise ExConnectionError('无法测量音频时长；ASR 联动请使用 PCM WAV，MP3/OGG 需安装 mutagen。') from exc
        if not 0 < duration <= 3600:
            raise ExConnectionError('ASR 联动音频时长需在 0–3600 秒之间。')
        return duration

    async def resume_after(self, voice, token, seconds):
        try:
            await asyncio.sleep(seconds)
            await voice.resume(token)
            LOG.info('LuvPet playback estimate elapsed; ASR pause released')
        except asyncio.CancelledError:
            # Unloading does not prove playback stopped. Keep this token until
            # ASR is stopped/reloaded or the user confirms playback is over.
            raise
        except ValueError:
            LOG.info('ASR host already stopped; old playback token discarded')

    @asynccontextmanager
    async def playback_guard(self, contents, reason, factory=None):
        if not contents or not self.cfg('use_asr', False):
            yield
            return
        factory = factory or (self.asr_factory() if self.asr_factory else None)
        if factory is None:
            raise ExConnectionError('已开启使用 ASR，请先启用 ASR 插件并启动宿主。')
        duration = self.audio_duration(contents)
        voice = factory()
        try:
            token = await voice.pause('luvpet', reason)
        except ValueError as exc:
            raise ExConnectionError('ASR 暂停失败，请检查 ASR 插件状态。') from exc
        try:
            yield
        finally:
            # ExAPI has no correlated audio-ended event. ACK is acceptance only.
            # Start the conservative timer after sending/ACK (also on uncertain
            # partial delivery), never release as soon as send returns.
            seconds = duration + self.cfg('asr_playback_wait', 2.0) + self.cfg('asr_resume_delay', 1.0)
            task = asyncio.create_task(self.resume_after(voice, token, seconds))
            self.playback_tasks.add(task)
            task.add_done_callback(self.playback_tasks.discard)

    def selection(self, frame):
        accepted = frame.accepted
        mappings = self.profile.get('mappings', {})
        selected = self.pick(mappings.get(accepted.emotion, mappings.get('default', {})))
        for action in accepted.actions:
            if action in mappings:
                selected.update(self.pick(mappings[action]))
        if self.cfg('selection_mode', 'mapping') == 'llm':
            selected.update(frame.state.get('live2d_selection', {}))
        return selected

    async def deliver(self, frame):
        import aiohttp
        text = '\n'.join(p.text.strip() for p in frame.plan.parts if p.text.strip())
        if self.cfg('selection_mode', 'mapping') == 'llm':
            try:
                if not getattr(self, 'judge', None):
                    raise ValueError('Live2D LLM host unavailable')
                value = await self.judge(self.model, frame.accepted.text, frame.accepted.emotion,
                                         self.profile.get('mappings', {}),
                                         self.profile.get('resource_meanings', ''), context=frame)
                validate_mapping({'selection': value}, self.model)
                frame.state['live2d_selection'] = value
                frame.state['live2d_usage'] = {'usage': dict(getattr(value, 'usage', {})),
                                              'usage_id': getattr(value, 'usage_id', '')}
            except Exception:
                LOG.exception('Live2D LLM selection failed; falling back to mood mapping')
        audio = None
        audio_provider = None
        audio_record = None
        audio_capability = None
        if self.cfg('send_irodori_audio', False):
            audio_capability = 'expression:irodori_audio'
        elif self.cfg('send_audio', False):
            audio_capability = 'expression:gsv_audio'
        if audio_capability:
            factory = frame.state.get('capabilities', {}).get(audio_capability)
            if factory:
                audio_provider = factory()
                try:
                    audio_record = await audio_provider.wait_audio(frame.turn_id, self.cfg('audio_timeout', 600))
                    if audio_record:
                        if (audio_record.get('turn_id') != frame.turn_id
                            or audio_record.get('core_conversation_key') != frame.conversation.key):
                            audio_record = None
                            raise ValueError('voice reply mismatch')
                        if audio_capability == 'expression:gsv_audio' and audio_record.get('text') != text:
                            audio_record = None
                            raise ValueError('GSV reply text mismatch')
                        path = Path(audio_record['absolute_file']).resolve()
                        if path.parent != audio_provider.settings.audio_dir.resolve() or path.suffix != '.wav':
                            raise ValueError('Invalid voice audio path')
                        if path.stat().st_size > 8 * 1024 * 1024:
                            raise ValueError('voice audio exceeds 8 MiB')
                        audio = base64.b64encode(await asyncio.to_thread(path.read_bytes)).decode('ascii')
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOG.exception('Live2D voice audio unavailable; sending text only')
            else:
                LOG.warning('Live2D: enable %s plugin for audio', audio_capability)
        # Serialize whole replies, so concurrent conversations cannot interleave text/audio.
        async with self.lock:
            slot = self.cfg('model_id', 0)
            selected = self.selection(frame)
            messages = []
            motion = selected.get('motion')
            expression = selected.get('expression')
            if motion in self.model['motions']:
                messages.append((13200, dict(id=slot, **self.model['motions'][motion])))
            if expression in self.model['expressions']:
                messages.append(expression_message(self.model['expressions'][expression], slot))
            elif self.cfg('clear_expression', True):
                messages.append((13200, {'id':slot,'type':0,'mtn':self.model['clear_expression_motion']}) if self.model.get('clear_expression_motion') else (13302, slot))
            messages.append((11000, {'id': slot, 'text': text, 'duration': self.cfg('duration_ms', 8000)}))
            if audio:
                messages.append((13500, {'id': slot, 'channel': 0, 'volume': self.cfg('volume', 1.0),
                                        'delay': 0, 'loop': False, 'type': 1, 'sound': audio}))
            factory = frame.state.get('capabilities', {}).get('expression:asr')
            async with self.playback_guard(base64.b64decode(audio) if audio else None,
                                           '播放回合 ' + frame.turn_id, factory):
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(ex_endpoint(self.cfg),
                                                  timeout=10, max_msg_size=48*1024*1024) as ws:
                        for i, (msg, data) in enumerate(messages, 1):
                            await asyncio.wait_for(ws.send_json({'msg': msg, 'msgId': i, 'data': data}), 15)
                            await acknowledge(ws, i)
            # Command ACK confirms acceptance, not completion of playback. Base64 sends a copy, so file lifetime is independent.
            if audio_record is not None and audio:
                audio_provider.release_audio(audio_record)


def register(ctx):
    bridge = Bridge(ctx)
    def current_asr():
        try:
            return ctx.capability('expression:asr')
        except KeyError:
            return None
    bridge.asr_factory = current_asr
    ctx.provide('expression:luvpet_bridge', lambda: bridge)
    ctx.provide('expression:luvpet_editor', lambda: bridge.editor)
    pending = OrderedDict()

    @ctx.hook('ingress', 'observe', phase='post', priority=10000)
    async def remember_input(raw, frame):
        pending[frame.turn_id] = SimpleNamespace(turn_id=frame.turn_id,
            raw=SimpleNamespace(channel=raw.channel), conversation=conversation_of(raw),
            accepted=None, plan=None, state={})
        while len(pending) > 128:
            pending.popitem(last=False)

    @ctx.hook('validate', 'observe', phase='post', priority=10000)
    async def remember_output(accepted, frame):
        if frame.turn_id in pending:
            pending[frame.turn_id].accepted = accepted

    @ctx.hook('delivery', 'observe', phase='post', priority=10000)
    async def remember_plan(plan, frame):
        if frame.turn_id in pending:
            pending[frame.turn_id].plan = plan

    @ctx.hook('commit.audit', 'observe', phase='post', priority=10000)
    async def forget_turn(payload, frame):
        pending.pop(frame.turn_id, None)


    @ctx.hook('send', 'observe', phase='post', priority=10000)
    async def mirror(receipts, frame):
        turn = pending.pop(frame.turn_id, None)
        if turn is None:
            return
        channels = bridge.cfg('channels', 'web,cli')
        if isinstance(channels, str):
            channels = [c.strip() for c in re.split(r'[,，]', channels) if c.strip()]
        if (turn.accepted and turn.accepted.outcome == 'ok' and turn.plan and turn.plan.parts
            and receipts and all(r.status == 'delivered' for r in receipts)
            and ('*' in channels or turn.raw.channel in channels)):
            capabilities = {}
            for capability in ('expression:irodori_audio', 'expression:gsv_audio'):
                try:
                    capabilities[capability] = ctx.capability(capability)
                except KeyError:
                    pass
            turn.state['capabilities'] = capabilities
            bridge.schedule(turn)



def validate_mapping(value, model):
    if not isinstance(value, dict) or not value or len(value) > 100:
        raise ValueError('Mapping must be a nonempty object with at most 100 keys')
    for key, candidates in value.items():
        if not isinstance(key, str) or len(key) > 100:
            raise ValueError('Invalid mapping key')
        candidates = candidates if isinstance(candidates, list) else [candidates]
        if not candidates or len(candidates) > 100:
            raise ValueError('Expected 1-100 candidates')
        for item in candidates:
            if not isinstance(item, dict) or set(item) - {'motion', 'expression'}:
                raise ValueError('Invalid candidate')
            for kind, name in item.items():
                if not isinstance(name, str) or name not in model[kind + 's']:
                    raise ValueError('Unknown model resource')


def expression_message(value, slot):
    if isinstance(value, dict):
        return 13200, dict(id=slot, **value)
    return 13300, {'id': slot, 'expId': value}


async def acknowledge(ws, expected):
    while True:
        message = await asyncio.wait_for(ws.receive_json(), 15)
        if message.get('msgId') != expected:
            continue
        if message.get('error'):
            raise ExConnectionError('LuvPet: ' + str(message['error']))
        return message
