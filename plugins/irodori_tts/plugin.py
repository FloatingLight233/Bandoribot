"""Turn-local voice selection and structured reply hooks."""
import asyncio
from collections import OrderedDict
from dataclasses import replace
import json
import logging
from pathlib import Path
import re
import time
from types import SimpleNamespace
from uuid import uuid4
from core.sdk.voice_terms import VoiceTerms
from core.contracts import ConversationKey, PromptSection, digest, plain

HERE = Path(__file__).resolve().parent
LOG = logging.getLogger('bandoribot.plugin.irodori_tts')
SCHEMA = json.loads((HERE / 'config.schema.json').read_text('utf-8'))['properties']
PROFILE = SCHEMA['profiles']['additionalProperties']['properties']
TRANSLATE = '将回复全文翻译成自然的日语口语，每句含假名，可保留拉丁字母、昵称和缩写，不含标签、注释或原文。'
STYLE = '用简短日语描述回复的说话语气、情绪、停顿及转折，不复述正文。'
EXAMPLES = {'irodori_ja': 'こんにちは！', 'irodori_style': '明るく、親しみを込めて'}


def valid_style(value):
    return isinstance(value, str) and len(value) <= 500 and bool(re.search('[ぁ-ゖァ-ヺ]', value))


TAGS = dict(happy='嬉しそうに', excited='興奮した声で', soft='優しく', concerned='心配そうに',
            sad='悲しそうに', hurt='傷ついた声で', annoyed='苛立った声で', angry='怒った声で',
            shy='照れながら', thoughtful='考え込むように', surprised='驚いた声で',
            tired='疲れた声で', calm='落ち着いた声で')


def japanese(value):
    if not isinstance(value, str):
        raise ValueError('日译缺失')
    text = value.replace('<split>', '。').strip()
    if not 0 < len(text) <= 1000 or re.search(
        r'[^ぁ-ゖァ-ヺー一-鿿々〇〆a-zA-Zａ-ｚＡ-Ｚ0-9０-９\s。、，！？…「」『』（）〜～・：―—.,!?~♪♡％%“”\-]', text
    ):
        raise ValueError('日译格式无效')
    if re.search('[你们吗这说话语欢谢为还让别对样么没听请给见觉]', text) or not re.search('[ぁ-ゖァ-ヺ]', text) or any(
        re.search('[一-鿿]', part) and not re.search('[ぁ-ゖァ-ヺ]', part)
        for part in re.split(r'[。！？!?\n]+', text)
    ):
        raise ValueError('日译缺少假名')
    return text


def allowed(cfg, raw):
    def matches(key, value):
        tokens = re.split(r'[\s,，]+', cfg[key].strip())
        return '*' in tokens or bool(value and str(value) in tokens)
    if not matches('channels', raw.channel):
        return False
    if raw.conversation_type == 'group':
        return matches('groups', raw.conversation_id.removeprefix('group:'))
    return raw.conversation_type == 'private' and (cfg['all_private'] or matches('users', raw.user_id))


def save_record(directory, meta, data):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (uuid4().hex + '.wav')
    path.write_bytes(data)
    record = dict(meta, absolute_file=str(path), file=path.name, created_ts=time.time())
    for target in [path.with_suffix('.json'), directory.parent / 'latest.json']:
        tmp = target.with_suffix('.' + path.stem + '.tmp')
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
        tmp.replace(target)
    return record


class Voice:
    def __init__(self, ctx):
        self.cfg = {k: ctx.get_plugin_config(k, v['default']) for k, v in SCHEMA.items()}
        self.terms = VoiceTerms(self.cfg['translation_terms'])
        self.translation_prompt = TRANSLATE + self.terms.hint
        self.settings = SimpleNamespace(audio_dir=HERE.parents[1] / 'data/irodori_tts/audio')
        self.turns = OrderedDict()
        self.jobs = OrderedDict()
        self.host = None

    def start_turn(self, raw, frame):
        c = self.cfg
        if not allowed(c, raw):
            return
        name = frame.persona_name if c['follow'] and frame.persona_name in c['profiles'] else c['active']
        if name not in c['profiles']:
            return
        profile = {k: c['profiles'][name].get(k, v['default']) for k, v in PROFILE.items()}
        if 'rust_weights' not in c['profiles'][name] and profile['weights'] == '合并':
            profile['rust_weights'] = '合并'
        prefix = raw.conversation_type + ':'
        cid = raw.conversation_id
        key = ConversationKey(raw.tenant_id, raw.channel, raw.conversation_type,
                              cid if cid.startswith(prefix) else prefix + cid, raw.thread_id)
        meta = dict(turn_id=frame.turn_id, channel=raw.channel, user_id=raw.user_id,
                    voice_profile=name, core_conversation_key=key.key, conversation_id=cid,
                    conversation_type=raw.conversation_type)
        self.turns[frame.turn_id] = SimpleNamespace(profile=profile, meta=meta, fields={},
                                                    result={}, tag='', protocol=None)
        if len(self.turns) > 512:
            self.turns.popitem(last=False)

    def schedule(self, turn, text):
        if not self.host or not text or turn.meta['turn_id'] in self.jobs or not self.host.reserve():
            return
        turn.meta['text'] = text
        task = asyncio.create_task(self.run(turn))
        task.add_done_callback(self.host.release)
        self.jobs[turn.meta['turn_id']] = task
        while len(self.jobs) > 256:
            self.jobs.pop(next(k for k, v in self.jobs.items() if v.done()))

    async def translate(self, meta, *, recover_style=False):
        source, tokens = self.terms.protect(meta['text'])
        instruction = TRANSLATE
        if tokens:
            instruction += '将 __NAME数字__ 视为专名占位符，逐个原样保留，不得漏掉或重复。'
        if recover_style:
            instruction += '另在顶层 irodori_style 字符串字段中' + STYLE
        text = await self.host.ask('translate', instruction, dict(meta, text=source, recover_style=recover_style))
        if recover_style and isinstance(text, dict):
            if valid_style(text.get('irodori_style')):
                meta['recovered_style'] = text['irodori_style']
            text = text.get('value')
        for key, target in tokens.items():
            if not isinstance(text, str) or text.count(key) != 1:
                raise ValueError('日译专名占位符缺失或重复')
            text = text.replace(key, target)
        return text

    async def run(self, turn):
        p, meta = turn.profile, turn.meta
        try:
            if not self.cfg['translation_enabled']:
                text = meta['text']
            elif self.cfg['translation'] == '后翻译':
                text = await self.translate(meta)
            else:
                try:
                    text = japanese(self.terms.apply(turn.result.get('irodori_ja')))
                    if self.terms.missing(meta['text'], text):
                        raise ValueError('日译遗漏专名')
                except ValueError as exc:
                    LOG.warning('Irodori 补译 turn=%s reason=%s', meta['turn_id'], exc)
                    meta['translation_fallback'] = True
                    text = await self.translate(meta, recover_style=(
                        p['emotion'] == '主回复' and not valid_style(turn.result.get('irodori_style'))))
            text = japanese(text)
            mode = p['emotion']
            if mode == '后判断':
                style = await self.host.ask('emotion', STYLE, meta)
            elif mode == '情绪标签':
                style = TAGS.get(turn.tag, TAGS['calm'])
            elif mode == '自定义':
                style = p['style']
            else:
                style = meta.get('recovered_style', turn.result.get('irodori_style'))
            if mode in ('主回复', '后判断') and not valid_style(style):
                style = TAGS.get(turn.tag, TAGS['calm'])
                meta['style_fallback'] = True
            if not isinstance(style, str) or not style.strip() or len(style) > 500:
                raise ValueError('情绪描述无效')
            audio = await self.host.synthesize(p, text, style)
            return await asyncio.to_thread(save_record, self.settings.audio_dir,
                                           dict(meta, voice_text=text, style_caption=style), audio)
        except Exception as exc:
            LOG.warning('Irodori 合成失败 turn=%s error=%s %s', meta['turn_id'], type(exc).__name__,
                        str(exc)[:150] if type(exc) in (ValueError, FileNotFoundError, RuntimeError) else '')
            return None

    async def wait_audio(self, turn_id, timeout=600):
        job = self.jobs.get(turn_id)
        if job:
            record = await asyncio.wait_for(asyncio.shield(job), timeout)
            if record:
                self.touch_audio(record)
            return record

    def touch_audio(self, record):
        path = Path(record['absolute_file'])
        if path.resolve().parent == self.settings.audio_dir.resolve() and path.is_file():
            path.touch(exist_ok=True)

    def discard_audio(self, turn_id):
        # Another consumer may still be waiting for the same turn.
        job = self.jobs.get(turn_id)
        if job and job.done() and not job.cancelled() and job.result():
            self.touch_audio(job.result())

    release_audio = touch_audio


def register(ctx):
    voice = Voice(ctx)
    ctx.provide('expression:irodori_audio', lambda: voice)
    ctx.provide('expression:irodori_controller', lambda: voice)

    @ctx.hook('ingress', 'observe', phase='pre', priority=10)
    async def ingress(raw, frame):
        voice.start_turn(raw, frame)

    @ctx.hook('prompt.compile', 'transform', phase='post', priority=9000)
    async def prepare(packet, frame):
        turn = voice.turns.get(frame.turn_id)
        if not turn:
            return packet
        if voice.cfg['translation_enabled'] and voice.cfg['translation'] == '主回复':
            turn.fields['irodori_ja'] = voice.translation_prompt
        if turn.profile['emotion'] == '主回复':
            turn.fields['irodori_style'] = STYLE
        if not turn.fields:
            return packet
        try:
            turn.protocol = ctx.capability('expression:reply_json')()
        except KeyError:
            pass
        if turn.protocol:
            for name, instruction in turn.fields.items():
                turn.protocol.request_field(frame.turn_id, name, instruction, example=EXAMPLES[name])
            return packet
        instruction = '\n最终只输出 JSON 对象。reply 为原语言正常回复，保留 <split>，不发言填 NO_SPEAK。额外顶层字符串字段如下。' + json.dumps(turn.fields, ensure_ascii=False)
        example = {'reply': '你好！', **{name: EXAMPLES[name] for name in turn.fields}}
        instruction += '全部字段必填，禁止空白输出。格式示例（不要照抄）：' + json.dumps(example, ensure_ascii=False)
        system = packet.system + instruction
        messages = list(packet.messages)
        if messages and messages[0]['role'] == 'system':
            messages[0] = dict(messages[0], content=system)
        else:
            messages.insert(0, {'role': 'system', 'content': system})
        section = PromptSection('plugin:irodori_tts', instruction, locked=False, source='irodori_tts')
        return replace(packet, system=system, messages=tuple(messages), hash=digest(messages),
                       sections=(*packet.sections, section),
                       generation_params={**packet.generation_params, 'response_format': {'type': 'json_object'}})

    @ctx.hook('llm.invoke', 'transform', phase='post', priority=1)
    async def extract(response, frame):
        turn = voice.turns.get(frame.turn_id)
        if not turn or response.model == 'command':
            return response
        turn.meta['llm_usage'] = {'usage': plain(response.usage), 'usage_id': response.usage_id, 'shared': True}
        if not turn.fields:
            return response
        if turn.protocol:
            turn.result = turn.protocol.result(frame.turn_id) or {}
            return response
        raw = re.sub(r'^\x60{3}(?:json)?\s*|\s*\x60{3}$', '', response.text.strip())
        if not raw.startswith('{'):
            if not re.search(r'"(?:reply|irodori_ja|irodori_style)"\s*:', raw):
                return response
            raw = raw[raw.find('{'):] if '{' in raw else '{' + raw
        try:
            obj, _ = json.JSONDecoder().raw_decode(raw)
            if isinstance(obj.get('reply'), str):
                turn.result = obj
                return replace(response, text=obj['reply'])
        except ValueError:
            match = re.search(r'"reply"\s*:\s*("(?:[^"\\]|\\.)*")', raw)
            if match:
                try:
                    return replace(response, text=json.loads(match[1]))
                except ValueError:
                    pass
        return replace(response, text='NO_SPEAK')

    @ctx.hook('delivery', 'observe', phase='pre', priority=10)
    async def emotion(accepted, frame):
        turn = voice.turns.get(frame.turn_id)
        if turn:
            turn.tag = accepted.emotion

    @ctx.hook('delivery', 'observe', phase='post', priority=9999)
    async def deliver(plan, frame):
        turn = voice.turns.pop(frame.turn_id, None)
        if turn:
            voice.schedule(turn, '\n'.join(x.text.strip() for x in plan.parts if x.text.strip()))

    return voice
