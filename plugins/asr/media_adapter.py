"""Host-only media adapter. Selection is delegated to the core image algorithm."""
import asyncio
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import replace
import json
import time
from types import SimpleNamespace
from core.services.media import MediaService, perceived_media


class AudioMedia:
    def __init__(self, base, service):
        self.base, self.service = base, service
        self.selection = ContextVar('asr_audio_selection', default=None)

    def __getattr__(self, name):
        return getattr(self.base, name)

    async def parse(self, media_id, ctx):
        info = self.base.info(media_id)
        if not info['mime'].startswith('audio/'):
            return await self.base.parse(media_id, ctx)
        selection = self.selection.get()
        if selection is not None and selection[0] == ctx.turn_id and media_id not in selection[1]:
            return {'status':'skipped', 'text':''}
        async with self.base.locks.setdefault(media_id, asyncio.Lock()):
            cached = self.base.result(media_id)
            if cached['status'] == 'success':
                return cached
            try:
                value = await self.service.transcribe(self.base.read(media_id), request_id=ctx.turn_id)
                if not value['text'].strip():
                    raise ValueError('Empty media text')
                result = {'status':'success', 'text':value['text'], 'parser_version':1, 'at':time.time()}
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                result = {'status':'failed', 'text':'', 'error':type(exc).__name__}
            self.base._path(media_id, '.parse.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
            ctx.trace.append({'event':'media.parse', 'media_id':media_id, 'result':result})
            return result

    async def image_context(self, messages, ctx, *, user_limit, round_limit):
        images = await self.base.image_context(messages, ctx, user_limit=user_limit, round_limit=round_limit)
        # Substitute attachment kinds so the very same core algorithm handles audio
        # occurrence order, bot identity, cache selection and history round limits.
        shadows = []
        for message in messages:
            attachments = message.attachments or message.metadata.get('attachments', ())
            converted = []
            for attachment in attachments:
                item = dict(attachment) if isinstance(attachment, Mapping) else {'type':attachment.type, 'id':attachment.id}
                item['type'] = 'image' if item['type'] == 'audio' else 'other'
                converted.append(item)
            shadows.append(replace(message, attachments=(), metadata={**message.metadata, 'attachments':tuple(converted)}))
        values = dict(ctx.config.values)
        values['media'] = {**values['media'], 'skip_self_images':self.service.cfg('skip_self_audio', False)}
        shadow_ctx = SimpleNamespace(config=SimpleNamespace(values=values), turn_id=ctx.turn_id, trace=[])
        # No selection restriction while selecting and parsing this turn.
        self.selection.set(None)
        audio = await MediaService.image_context(self, shadows, shadow_ctx,
            user_limit=self.service.cfg('audio_count', 1), round_limit=round_limit)
        self.selection.set((ctx.turn_id, frozenset(item['media_id'] for item in audio['items'])))
        for item in audio['items']:
            if item['text']:
                item['text'] = perceived_media(item['text'].partition('\n')[2], 'audio', item['self'])
        for event in shadow_ctx.trace:
            if event['event'] == 'media.image_context':
                event = {**event, 'event':'media.audio_context', 'user_audio':event['user_images']}
            ctx.trace.append(event)
        return {**images, 'items':images['items'] + audio['items']}

    def view(self, text, attachments, *, image_texts=None, **kwargs):
        # Selected audio is already in image_texts. Never leak unselected cached
        # audio, especially a skipped bot echo, through the core fallback view.
        if image_texts is not None:
            attachments = tuple(a for a in attachments if (a.get('type') if isinstance(a, Mapping) else a.type) != 'audio')
        return self.base.view(text, attachments, image_texts=image_texts, **kwargs)
