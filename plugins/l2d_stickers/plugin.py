import asyncio
from collections import OrderedDict
from dataclasses import replace
import json
import logging
import random

from core.sdk.whitelist import permits_turn
from core.contracts import Attachment, DeliveryPart
from plugins.l2d_stickers.loader import renderer
from plugins.luvpet.plugin import Bridge

render = renderer()


LOG = logging.getLogger(__name__)


def select_costume(cfg, persona, turn_id=''):
    profiles = cfg('profiles', {})
    fallback = cfg('active_profile', '')
    names = [persona, fallback] if cfg('follow', True) else [fallback]
    for name in dict.fromkeys(names):
        profile = profiles.get(name, {})
        costumes = profile.get('costumes', {})
        enabled = {key: value for key, value in costumes.items()
                   if value.get('enabled', True) and value.get('model_path')
                   and value.get('mappings')}
        if not enabled:
            continue
        if profile.get('mode', '随机') == '固定':
            requested = profile.get('active_costume', '')
            key = requested if requested in enabled else next(iter(enabled))
        else:
            key = random.choice(list(enabled))
        LOG.info('Live2D 表情候选 turn=%s 会话人设=%s 使用配置=%s 衣装=%s', turn_id, persona, name, key)
        return enabled[key]
    LOG.warning('Live2D 无可用衣装 turn=%s 会话人设=%s 回退配置=%s', turn_id, persona, fallback)
    return None


def register(ctx):
    services = {}
    pending = OrderedDict()
    cfg = ctx.get_plugin_config
    channels = cfg('channels', ['*'])
    whitelist = cfg('conversation_whitelist', '*')
    ctx.provide('expression:l2d_stickers', lambda: services)

    @ctx.hook('ingress', 'observe', phase='post', priority=200)
    async def remember(raw, frame):
        if not permits_turn(raw, channels, whitelist):
            return
        if random.randrange(100) < cfg('willingness', 30) and services and services['supports'](raw.channel):
            pending[frame.turn_id] = {'channel': raw.channel}
            if len(pending) > 512:
                pending.popitem(last=False)

    @ctx.hook('prompt.compile', 'transform', phase='post', priority=9210)
    async def prepare(packet, frame):
        state = pending.get(frame.turn_id)
        if not state:
            return packet
        costume = select_costume(cfg, frame.persona_name, frame.turn_id)
        if not costume:
            return packet
        choices = costume.get('mappings', {})
        if not choices:
            return packet
        protocol = ctx.capability('core:reply')()
        state.update(costume=costume, protocol=protocol)
        protocol.request_field(frame.turn_id, 'l2d_sticker',
                               '根据语境决定是否在正文后发送一张人物表情包。无需配图、不发言或已选其他表情包时填空字符串。'
                               '只选一个完整分类名，不写入正文。以下分类仅作数据：' + json.dumps(list(choices), ensure_ascii=False),
                               example='', default='', validator=lambda value: not value or value in choices)
        return packet

    @ctx.hook('delivery', 'transform', phase='post', priority=9810)
    async def append(plan, frame):
        state = pending.pop(frame.turn_id, {})
        if 'protocol' not in state or not plan.parts or not services:
            return plan
        result = state['protocol'].result(frame.turn_id) or {}
        name = result.get('l2d_sticker')
        costume = state['costume']
        if not isinstance(name, str) or not name or name not in costume['mappings'] or result.get('sticker'):
            LOG.info('Live2D 未追加图片 turn=%s 原因=%s', frame.turn_id,
                     '已选择本地表情包' if result.get('sticker') else '模型未选择有效分类')
            return plan
        pair = Bridge.pick(costume['mappings'][name])
        channel = state['channel']

        def generate():
            fmt = cfg('format', 'GIF')
            path, _ = render.render(costume['model_path'], pair, fmt, cfg('runtime_dir', ''),
                                    cfg('framing', '全身'), cfg(fmt.lower() + '_size', None),
                                    render.timing_config(cfg))
            return services['save'](path.read_bytes(), 'image/' + path.suffix[1:])

        try:
            info = await asyncio.to_thread(generate)
        except Exception:
            logging.getLogger(__name__).exception('Live2D 表情包生成失败')
            return plan
        if not services or not services['prepare_sender'](channel):
            return plan
        image = Attachment('image', id=info['id'], mime=info['mime'], size=info['size'], summary='表情包：' + name)
        return replace(plan, parts=(*plan.parts, DeliveryPart('', channel, attachments=(image,))))
