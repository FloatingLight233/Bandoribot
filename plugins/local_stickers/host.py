"""Per-application adapters installed only for the lifetime of this host."""
import base64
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
    def __init__(self, app):
        self.app = app
        self.services = app.plugins.capabilities['expression:local_stickers']()
        self.installed = []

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

        async def send(part, ctx, index):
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


def create_host(application):
    return Host(application)
