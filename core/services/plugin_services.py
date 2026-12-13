"""Public host facade. Plugins request model roles, never concrete providers."""
from dataclasses import replace
from core.contracts import plain


class PluginServices:
    def __init__(self, application, router):
        self.application, self.router = application, router
        self.media = application.media

    async def invoke(self, packet, ctx, *, role='auxiliary', requires_multimodal=False):
        response = await self.router.generate(packet, ctx, role=role, requires_multimodal=requires_multimodal)
        return replace(response, model='', raw_ref='', raw_payload={})

    def resolve_user(self, actor):
        return self.application.identity.memory_person(actor)
