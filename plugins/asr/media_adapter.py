"""Host-only media adapter. Selection is delegated to the shared core media algorithm."""
import asyncio
from collections.abc import Mapping
from contextvars import ContextVar


class AudioMedia:
    def __init__(self, base, service):
        self.base, self.service = base, service
        self.selection = ContextVar('asr_audio_selection', default=None)

    def __getattr__(self, name):
        return getattr(self.base, name)

    async def parse(self, media_id, ctx):
        selection = self.selection.get()
        if selection is not None and selection[0] == ctx.turn_id and media_id not in selection[1]:
            if self.base.info(media_id)['mime'].startswith('audio/'):
                return {'status':'skipped', 'text':''}
        return await self.base.parse(media_id, ctx, asr=self.service)

    async def image_context(self, messages, ctx, *, user_limit, round_limit):
        async with asyncio.TaskGroup() as group:
            image_task = group.create_task(self.base.image_context(
                messages, ctx, user_limit=user_limit, round_limit=round_limit))
            audio_task = group.create_task(self.base.media_context(
                messages, ctx, kind='audio', user_limit=self.service.cfg('audio_count', 1),
                round_limit=round_limit, skip_self=self.service.cfg('skip_self_audio', False),
                asr=self.service))
        images, audio = image_task.result(), audio_task.result()
        self.selection.set((ctx.turn_id, frozenset(item['media_id'] for item in audio['items'])))
        return {**images, 'items':images['items'] + audio['items'], 'user_audio':audio['user_audio']}

    def view(self, text, attachments, *, image_texts=None, **kwargs):
        # Selected audio is already in image_texts. Never leak unselected cached
        # audio, especially a skipped bot echo, through the core fallback view.
        if image_texts is not None:
            attachments = tuple(a for a in attachments if (a.get('type') if isinstance(a, Mapping) else a.type) != 'audio')
        return self.base.view(text, attachments, image_texts=image_texts, **kwargs)
