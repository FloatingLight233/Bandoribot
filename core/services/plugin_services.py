"""Public host facade. Plugins request model roles, never concrete providers."""
from dataclasses import replace
from types import SimpleNamespace
from core.contracts import plain


class PluginServices:
    def __init__(self, application, router):
        self.application, self.router = application, router
        self.media = application.media
        self.usage = application.store.usage

    async def invoke(self, packet, ctx, *, role='auxiliary', requires_multimodal=False, plugin_id='', purpose=''):
        if plugin_id:
            ctx = SimpleNamespace(config=ctx.config, turn_id=ctx.turn_id, trace=ctx.trace,
                                  conversation=getattr(ctx, 'conversation', None),
                                  conversation_key=getattr(ctx, 'conversation_key', ''),
                                  usage_turn_id=getattr(ctx, 'usage_turn_id', ctx.turn_id),
                                  usage_source='plugin', usage_plugin_id=plugin_id,
                                  request_purpose=purpose or 'plugin')
        response = await self.router.generate(packet, ctx, role=role, requires_multimodal=requires_multimodal)
        return replace(response, model='', raw_ref='', raw_payload={})

    def resolve_user(self, actor):
        return self.application.identity.memory_person(actor)
