"""Per-application adapters installed only for the lifetime of this host."""
import asyncio
import base64
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import replace
import logging
import time

from core.contracts import Receipt

LOG = logging.getLogger('local_stickers')
MISSING = object()


def category(item):
    if isinstance(item, Mapping):
        kind, summary = item.get('type'), item.get('summary')
    else:
        kind, summary = item.type, getattr(item, 'summary', '')
    if kind == 'image' and isinstance(summary, str) and summary.startswith('表情包：'):
        return summary
    return ''


def describe(text, attachments):
    return '\n'.join(filter(None, [text, *(
        '[你看到的自己先前发送的图片]\n' + category(item)
        for item in attachments if category(item)
    )]))


def history_message(message):
    # Change only the model-facing copy. The mailbox keeps its real image ID.
    if message.source != 'assistant':
        return message
    items = message.attachments or message.metadata.get('attachments', ())
    if not any(map(category, items)):
        return message
    remaining = tuple(item for item in items if not category(item))
    return replace(message, text=describe(message.text, items),
                   attachments=remaining if message.attachments else (),
                   metadata={**message.metadata, 'attachments': remaining})


class Host:
    def __init__(self, app, *, bindings=None):
        self.app = app
        self.services, self.eligible, self.collect = bindings or app.plugins.capabilities['expression:local_stickers'](host=True)
        self.installed = []
        self.jobs = set()
        self.seen = OrderedDict()
        self.slot = asyncio.Semaphore(1)

    async def classify(self, key, description, config, turn_id):
        try:
            async with self.slot:
                await asyncio.wait_for(self.collect(self.app.media, key, description, config, turn_id), 45)
        except Exception:
            self.seen.pop(key, None)
            LOG.warning('表情包收藏失败', exc_info=True)

    def install(self, mapping, key, value):
        self.installed.append((mapping, key, mapping.get(key, MISSING), value))
        mapping[key] = value

    def sender(self, channel):
        sender = self.app.defaults.senders.get(channel)
        if sender is None:
            factory = self.app.plugins.capabilities.get('channel:' + channel)
            sender = factory() if factory else None
        return sender

    def supports(self, channel):
        return getattr(self.sender(channel), 'supports_attachments', False)

    def prepare_sender(self, channel):
        # Install lazily: channels may be provided by a later host.
        senders = self.app.defaults.senders
        original = self.sender(channel)
        if not getattr(original, 'supports_attachments', False):
            return False
        if any(original is wrapper for _, _, _, wrapper in self.installed):
            return True

        # A channel plugin can reload independently of the sticker host.
        fixed_sender = senders.get(channel)

        async def send(part, ctx, index):
            original = fixed_sender
            if original is None:
                factory = self.app.plugins.capabilities.get('channel:' + channel)
                if factory is None:
                    return Receipt(channel, '', 'failed', time.time(), 'channel_unavailable')
                original = factory()
            if part.text or len(part.attachments) != 1 or not category(part.attachments[0]):
                return await original(part, ctx, index)
            if any(r.status != 'delivered' for r in ctx.receipts):
                return Receipt(channel, '', 'failed', time.time(), 'previous_part_failed')
            if channel != 'napcatqq' or not hasattr(original, 'send_media'):
                return await original(part, ctx, index)
            image = self.app.media.read(part.attachments[0].id)
            file = 'base64://' + base64.b64encode(image).decode('ascii')
            try:
                result = await original.send_media(ctx.raw.conversation_type, ctx.raw.conversation_id,
                                                   file, kind='image', emoji=True)
            except ValueError:
                return Receipt(channel, '', 'failed', time.time(), 'api_rejected')
            mid = str(result.get('message_id') or '')
            if not mid:
                return Receipt(channel, '', 'unknown', time.time())
            adapter = getattr(original, 'adapter', None)
            ctx.state.setdefault('delivery_metadata', {})[index] = {
                'speaker_id': getattr(adapter, 'self_id', '') or 'bot',
                'speaker_name': '机器人', 'types': ['image']}
            # NapCat normally queues voice after the last successful segment.
            if hasattr(adapter, 'queue_gsv_audio'):
                try:
                    adapter.queue_gsv_audio(ctx, index, mid)
                except Exception:
                    LOG.warning('表情包已发送，语音排队失败')
            return Receipt(channel, mid, 'delivered', time.time())

        send.supports_attachments = True
        self.install(senders, channel, send)
        return True

    async def start(self):
        if self.installed:
            return
        store, media = self.app.store, self.app.media
        read_history, read_view = store.history, media.view

        def history(*args, **kwargs):
            return tuple(map(history_message, read_history(*args, **kwargs)))

        def view(text, attachments, **kwargs):
            # Background compression reads persisted attachments directly.
            if kwargs.get('own') and any(map(category, attachments)):
                text = describe(text, attachments)
                attachments = tuple(item for item in attachments if not category(item))
            return read_view(text, attachments, **kwargs)

        self.install(vars(store), 'history', history)
        self.install(vars(media), 'view', view)
        if self.collect:
            original = media.image_context

            async def image_context(messages, ctx, **kwargs):
                result = await original(messages, ctx, **kwargs)
                current = getattr(ctx, 'state', {}).get('message')
                if current and ctx.raw.source == 'user' and self.eligible(ctx.raw):
                    for item in result['items']:
                        key = item['media_id']
                        if (item['self'] or item['message_id'] != current.id or item['status'] != 'success'
                                or key in self.seen or len(self.jobs) >= 32):
                            continue
                        self.seen[key] = True
                        if len(self.seen) > 1024:
                            self.seen.popitem(last=False)
                        task = asyncio.create_task(self.classify(key, item['text'], ctx.config, ctx.turn_id))
                        self.jobs.add(task)
                        task.add_done_callback(self.jobs.discard)
                return result

            self.install(vars(media), 'image_context', image_context)
        self.services.update(save=media.save, supports=self.supports, prepare_sender=self.prepare_sender)

    async def stop(self):
        self.services.clear()
        for mapping, key, previous, wrapper in reversed(self.installed):
            if mapping.get(key) is wrapper:
                if previous is MISSING:
                    del mapping[key]
                else:
                    mapping[key] = previous
        self.installed.clear()
        for task in self.jobs:
            task.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
        self.seen.clear()


def create_host(application):
    return Host(application)
