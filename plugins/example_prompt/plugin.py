from dataclasses import replace
from core.contracts import PromptSection


def register(ctx):
    enabled = ctx.get_plugin_config('enabled', True)
    tone = ctx.get_plugin_config('tone', 'soft')
    addition = ctx.get_plugin_config('addition', '\n请使用温和语气。')

    @ctx.hook('prompt.compile', 'transform', phase='post', priority=100)
    async def style(packet, frame):
        extra = addition if enabled and tone == 'soft' else ''
        if not extra:
            return packet
        system = packet.system + extra
        messages = (dict(packet.messages[0], content=system), *packet.messages[1:])
        sections = tuple(replace(s, text=s.text + extra) if s.id == 'style' else s for s in packet.sections)
        return replace(packet, system=system, messages=messages, sections=sections)
