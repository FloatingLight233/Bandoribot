"""Live2DViewerEX reply mirror; all network work belongs to the host lifecycle."""
import asyncio
import base64
import json
import logging
import re
import random
from dataclasses import replace
from pathlib import Path

LOG = logging.getLogger(__name__)
TAG = re.compile(r"<l2d>(.*?)</l2d>", re.S)


class ExConnectionError(Exception):
    pass


def ex_endpoint(cfg):
    """Discover ViewerEX's actual local port; explicit relay/custom URLs win."""
    endpoint = cfg('ex_url', 'ws://127.0.0.1:10086/api')
    if not cfg('ex_auto_port', True) or endpoint.rstrip('/') not in (
            'ws://127.0.0.1:10086/api', 'ws://localhost:10086/api'):
        return endpoint
    import os
    locations = []
    configured = cfg('ex_install_path', '')
    if configured:
        locations.append(Path(configured).expanduser())
    steam_roots = [Path(os.environ.get('ProgramFiles(x86)', 'C:/Program Files (x86)'))/'Steam']
    try:
        import winreg
        for hive,key,value in (
            (winreg.HKEY_CURRENT_USER,r'Software\Valve\Steam','SteamPath'),
            (winreg.HKEY_LOCAL_MACHINE,r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Steam App 616720','InstallLocation'),
            (winreg.HKEY_LOCAL_MACHINE,r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Steam App 616720','InstallLocation')):
            try:
                with winreg.OpenKey(hive,key) as handle:
                    path = Path(winreg.QueryValueEx(handle,value)[0])
                    if value == 'SteamPath': steam_roots.insert(0,path)
                    else: locations.append(path)
            except OSError:
                pass
    except ImportError:
        pass
    for root in steam_roots:
        libraries = [root]
        try:
            text = (root/'steamapps/libraryfolders.vdf').read_text(encoding='utf-8-sig')
            libraries.extend(Path(value.replace('\\\\','\\')) for value in re.findall(r'"path"\s*"((?:[^"\\]|\\.)*)"',text))
        except OSError:
            pass
        locations.extend(library/'steamapps/common/Live2DViewerEX' for library in libraries)
    for location in locations:
        for filename in (location/'bin/app_port', location/'app_port'):
            try:
                port = int(filename.read_text(encoding='utf-8-sig').strip())
                if 1 <= port <= 65535:
                    return f'ws://127.0.0.1:{port}/api'
            except (OSError,ValueError):
                pass
    return endpoint


def catalog(path):
    """Read Cubism 2, Cubism 3 and ViewerEX extended model JSON."""
    model = Path(path).expanduser().resolve()
    data = json.loads(model.read_text(encoding='utf-8-sig'))
    refs = data.get('FileReferences', data)
    motions = {}
    for group, entries in refs.get('Motions', refs.get('motions', {})).items():
        if model.with_name(model.name+'.bandori.json').is_file() and group.startswith(('BandoriM_', 'BandoriE_', 'BandoriClear#')):
            continue
        for i, item in enumerate(entries):
            file = item.get('File', item.get('file', ''))
            name = item.get('Name', item.get('name', ''))
            key = f'{group}:{name or Path(file).stem or i}'
            # Named EX motions may consist only of commands; preserve their identity.
            motions[key] = {'type': 0, 'mtn': key} if name or not file else {
                'type': 1, 'mtn': str((model.parent / file).resolve())}
    expressions = {}
    for i, item in enumerate(refs.get('Expressions', refs.get('expressions', []))):
        name = item.get('Name', item.get('name', str(i)))
        expressions[name] = i
    result = {'motions': motions, 'expressions': expressions}
    sidecar = model.with_name(model.name+'.bandori.json')
    if sidecar.is_file():
        import hashlib
        routes = json.loads(sidecar.read_text(encoding='utf-8'))
        root = model.parent / routes.get('entry', model.name)
        # Generated packages currently keep references relative to their package root.
        if not root.is_file():
            root = next((parent/routes['entry'] for parent in model.parents if (parent/'unpack-report.json').is_file()), root)
        if routes.get('root_sha256') != hashlib.sha256(root.read_bytes()).hexdigest():
            raise ValueError('转发主入口已改变，请重新解包生成路由')
        if routes.get('kind') == 'child':
            result = {'motions':{}, 'expressions':{}}
        result['entry_path'] = str(root.resolve())
        result['motions'].update(routes['motions'])
        result['expressions'].update(routes['expressions'])
        if routes.get('clear_expression_motion'):
            result['clear_expression_motion'] = routes['clear_expression_motion']
    return result


class Bridge:
    def __init__(self, ctx, *, load_model=True):
        self.cfg = ctx.get_plugin_config
        self.tasks = set()
        self.active = False
        self.lock = asyncio.Lock()
        profiles = self.cfg('mapping_profiles', {})
        active = self.cfg('active_mapping_profile', '')
        if profiles and active not in profiles:
            raise ValueError('Selected Live2D mapping profile does not exist')
        self.profile = profiles.get(active, {})
        path = self.profile.get('model_path', self.cfg('model_path', ''))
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
        if operation == 'package_models':
            return package_models(data.get('model_path', ''))
        if operation == 'unpack':
            return await asyncio.to_thread(unpack_for_editor, data)
        if operation == 'test_connection':
            slot = self.cfg('model_id', 0)
            return await self.send_test(11000, {'id': slot, 'text': 'Bandoribot 连接测试', 'duration': 5000})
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
            async with self.lock:
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(endpoint, timeout=10) as ws:
                        await asyncio.wait_for(ws.send_json(request), 15)
        except (aiohttp.ClientError, OSError, TimeoutError) as exc:
            raise ExConnectionError(f'无法连接或发送到 EX：{endpoint}（{type(exc).__name__}）。请确认 EX 已运行；中继请用 10087，直连可启用自动端口发现。') from exc
        LOG.info('Live2D test transmitted endpoint=%s slot=%s msg=%s', endpoint, payload['id'], msg)
        return {'sent': True, 'endpoint': endpoint, 'slot': payload['id'], 'request': request}

    def selection(self, frame):
        accepted = frame.accepted
        mappings = self.profile.get('mappings', self.cfg('mappings', {}))
        selected = self.pick(mappings.get(accepted.emotion, mappings.get('default', {})))
        for action in accepted.actions:
            if action in mappings:
                selected.update(self.pick(mappings[action]))
        if self.cfg('selection_mode', 'mapping') == 'llm':
            selected.update(frame.state.get('live2d_selection', {}))
        return selected

    async def deliver(self, frame):
        import aiohttp
        provider = None
        record = None
        text = '\n'.join(p.text.strip() for p in frame.plan.parts if p.text.strip())
        if self.cfg('selection_mode', 'mapping') == 'llm':
            try:
                if not getattr(self, 'judge', None):
                    raise ValueError('Live2D LLM host unavailable')
                value = await self.judge(self.model, frame.accepted.text, frame.accepted.emotion,
                                         self.profile.get('mappings', self.cfg('mappings', {})),
                                         self.profile.get('resource_meanings', ''))
                validate_mapping({'selection': value}, self.model)
                frame.state['live2d_selection'] = value
            except Exception:
                LOG.exception('Live2D LLM selection failed; falling back to mood mapping')
        audio = None
        if self.cfg('send_audio', False):
            factory = frame.state.get('capabilities', {}).get('expression:gsv_audio')
            if factory:
                provider = factory()
                try:
                    record = await provider.wait_audio(frame.turn_id, self.cfg('audio_timeout', 600))
                    if record:
                        if (record.get('turn_id') != frame.turn_id or record.get('text') != text
                            or record.get('core_conversation_key') != frame.conversation.key):
                            record = None
                            raise ValueError('GSV reply mismatch')
                        path = Path(record['absolute_file']).resolve()
                        if path.parent != provider.settings.audio_dir.resolve() or path.suffix != '.wav':
                            raise ValueError('Invalid GSV path')
                        if path.stat().st_size > 32 * 1024 * 1024:
                            raise ValueError('GSV audio exceeds 32 MiB')
                        audio = base64.b64encode(await asyncio.to_thread(path.read_bytes)).decode('ascii')
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOG.exception('Live2D GSV unavailable; sending text only')
            else:
                LOG.warning('Live2D: enable GPT-SoVITS plugin for audio')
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
            # ASR pause affects continuous capture only. Playback ACK is not completion.
            voice = None
            pause_token = None
            factory = frame.state.get('capabilities', {}).get('expression:asr')
            if audio and factory:
                try:
                    voice = factory()
                    pause_token = await voice.pause('live2dviewerex', '播放回合 ' + frame.turn_id)
                except ValueError:
                    voice = None  # Optional ASR plugin may have stopped during this turn.
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(ex_endpoint(self.cfg),
                                                  timeout=10, max_msg_size=48*1024*1024) as ws:
                        for i, (msg, data) in enumerate(messages, 1):
                            await asyncio.wait_for(ws.send_json({'msg': msg, 'msgId': i, 'data': data}), 15)
            except BaseException:
                if voice is not None and pause_token:
                    # Send/ACK failure does not prove the player stopped after partial delivery.
                    LOG.warning('Playback outcome unknown; continuous ASR remains paused token=%s', pause_token)
                raise
            if pause_token:
                LOG.info('Playback queued; release ASR token on actual playback end: %s', pause_token)
            # EX has no documented playback ACK. Base64 sends a copy, so file lifetime is independent.
            if record is not None and audio:
                provider.release_audio(record)


def register(ctx):
    bridge = Bridge(ctx)
    ctx.provide('expression:live2d_bridge', lambda: bridge)
    ctx.provide('expression:live2dviewerex_editor', lambda: bridge.editor)

    @ctx.hook('prompt.compile', 'transform', phase='post', priority=950)
    async def prompt(packet, frame):
        # Runtime selection uses a separate call over the accepted final reply.
        return packet

    @ctx.hook('llm.invoke', 'transform', phase='post', priority=950)
    async def extract(response, frame):
        if TAG.search(response.text):
            return replace(response, text=TAG.sub('', response.text).strip())
        return response

    @ctx.hook('send', 'observe', phase='post', priority=10000)
    async def mirror(receipts, frame):
        channels = bridge.cfg('channels', 'web,cli')
        if isinstance(channels, str):
            channels = [c.strip() for c in re.split(r'[,，]', channels) if c.strip()]
        if (frame.accepted and frame.accepted.outcome == 'ok' and frame.plan and frame.plan.parts
            and receipts and all(r.status == 'delivered' for r in receipts)
            and ('*' in channels or frame.raw.channel in channels)):
            bridge.schedule(frame)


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


def unpack_for_editor(data):
    import importlib.util
    import uuid
    source = Path(data.get('lpk_path', '')).expanduser().resolve()
    config = Path(data.get('workshop_config', '')).expanduser().resolve()
    if source.suffix.lower() != '.lpk' or not source.is_file():
        raise ValueError('请选择有效的 LPK 文件路径')
    if config.suffix.lower() != '.json' or not config.is_file():
        raise ValueError('请选择对应的创意工坊 config.json 路径')
    module_path = Path(__file__).with_name('unpack_lpk.py')
    spec = importlib.util.spec_from_file_location('live2d_unpacker', module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    destination = Path(__file__).resolve().parents[2] / 'data' / 'live2dviewerex' / 'unpacked' / uuid.uuid4().hex
    report = module.unpack(source, destination, config)
    models = [dict(item, path=str(destination / item['file']), entry=item['file'] in report['entries'])
              for item in report['models']]
    if not models:
        raise ValueError('解包完成，但未识别到 Live2D 模型 JSON')
    # Keep the EX target and catalog on the same main entry.
    chosen = next((item for item in models if item['entry']), models[0])
    return {'directory': str(destination), 'models': models, 'model_path': chosen['path'],
            'catalog': catalog(chosen['path']), 'files': report['files'], 'forwarding':report.get('forwarding',[])}


def expression_message(value, slot):
    if isinstance(value, dict):
        return 13200, dict(id=slot, **value)
    return 13300, {'id': slot, 'expId': value}


def package_models(model_path):
    """Rebuild the selector from the saved extraction, without opening the LPK."""
    if not isinstance(model_path, str) or not model_path.strip():
        return {'models': [], 'selected_path': '', 'directory': ''}
    selected = Path(model_path).expanduser().resolve()
    for directory in selected.parents:
        report_file = directory / 'unpack-report.json'
        if not report_file.is_file():
            continue
        report = json.loads(report_file.read_text(encoding='utf-8-sig'))
        models = []
        known = set()
        unavailable = []
        for item in report.get('models', []):
            path = (directory / item['file']).resolve()
            if not path.is_relative_to(directory):
                raise ValueError('解包清单包含越界路径')
            known.add(path)
            if path.is_file():
                models.append({'file': item['file'], 'path': str(path),
                               'entry':item['file'] in report.get('entries', []),
                               'motions':item.get('motions',0), 'expressions':item.get('expressions',0)})
            else:
                unavailable.append(item['file'])
        if selected not in known:
            continue
        return {'models': models, 'selected_path': str(selected), 'directory':str(directory),
                'unavailable':unavailable, 'selected_exists':selected.is_file()}
    return {'models': [], 'selected_path':str(selected), 'directory':''}
