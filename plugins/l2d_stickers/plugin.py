import asyncio
from collections import OrderedDict
from dataclasses import replace
import json
import logging
import random
import re

from core.contracts import Attachment, DeliveryPart, conversation_of
from plugins.l2d_stickers.loader import renderer
from plugins.luvpet.plugin import Bridge

render = renderer()


def select_costume(cfg, persona):
    profiles = cfg('profiles', {})
    name = persona if cfg('follow', True) and persona in profiles else cfg('active_profile', '')
    costumes = profiles.get(name, {}).get('costumes', {})
    enabled = {key: value for key, value in costumes.items()
               if value.get('enabled', True) and value.get('model_path')}
    if cfg('mode', '随机') == '固定':
        return enabled.get(cfg('active_costume', ''))
    return random.choice(list(enabled.values())) if enabled else None


def eligible(raw, channels, whitelist):
    return (('*' in channels or raw.channel in channels)
            and ('*' in whitelist or conversation_of(raw).key in whitelist))


def parse_ids(text):
    entries = set()
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('['):
            entries.add(line)
        else:
            entries.update(filter(None, re.split(r'[,，\s]+', line)))
    return entries


def allowed_recipient(raw, groups, users):
    group = raw.conversation_type == 'group'
    entries = groups if group else users
    value = raw.conversation_id.removeprefix('group:') if group else raw.user_id
    return '*' in entries or value in entries or conversation_of(raw).key in entries


def register(ctx):
    services = {}
    pending = OrderedDict()
    cfg = ctx.get_plugin_config
    channels = parse_ids('\n'.join(cfg('channels', ['*'])))
    whitelist = frozenset(cfg('conversation_whitelist', ['*']))
    groups = parse_ids(cfg('whitelist_groups', '*'))
    users = parse_ids(cfg('whitelist_users', '*'))
    ctx.provide('expression:l2d_stickers', lambda: services)

    @ctx.hook('ingress', 'observe', phase='post', priority=200)
    async def remember(raw, frame):
        if not eligible(raw, channels, whitelist) or not allowed_recipient(raw, groups, users):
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
        costume = select_costume(cfg, frame.persona_name)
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
