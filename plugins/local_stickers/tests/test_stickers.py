import json
from pathlib import Path
import shutil

import pytest

from core.bootstrap import Application
from core.contracts import RawInput, LLMResponse


@pytest.mark.parametrize('channel,groups,chance,requested,expected', [
    ('web', '', 100, '情绪/开心', True),
    ('napcatqq', '123', 100, '情绪/开心', True),
    ('napcatqq', '12', 100, '情绪/开心', False),
    ('web', 'blocked', 100, '情绪/开心', False),
    ('web', '', 0, '情绪/开心', False),
    ('web', '', 50, '情绪/开心', True),
    ('web', '', 100, '../开心', False),
    ('web', '', 100, '', False),
])
async def test_stickers(tmp_path, channel, groups, chance, requested, expected, monkeypatch):
    root = Path(__file__).resolve().parents[3]
    for folder in ['plugins/local_stickers', 'personas'] + (['plugins/napcatqq'] if channel == 'napcatqq' else []):
        shutil.copytree(root/folder, tmp_path/folder, ignore=shutil.ignore_patterns('tests','__pycache__','stickers'))
    images = tmp_path/'plugins/local_stickers/stickers/情绪/开心'
    images.mkdir(parents=True)
    (images/'one.png').write_bytes(b'\x89PNGtest')
    app = Application(tmp_path)
    cfg = {'local_stickers': {'enabled':True, 'config':{'conversation_whitelist':'web:123' if channel=='web' else 'napcatqq:group:'+groups,'willingness':chance, 'channels':'cli' if groups == 'blocked' else '*'}}}
    if channel == 'napcatqq':
        cfg['napcatqq'] = {'enabled':True,'config':{'groups':'123'}}
    app.config.values['plugins'] = cfg
    app.plugins.reload(cfg)
    calls = []
    prompts = []
    if chance==50:
        import random
        draws=iter((49,50))
        monkeypatch.setattr(random,'randrange',lambda n:next(draws))


    class Router:
        async def generate(self, packet, ctx, **kwargs):
            prompts.append(packet)
            if packet.generation_params.get('response_format'):
                return LLMResponse(json.dumps({'reply':'hello','sticker':requested}),model='test')
            return LLMResponse('hello',model='test')

    async def forbidden(*args):
        raise AssertionError('unexpected image parse')

    app.media.parse = forbidden
    app.defaults.router = app.agent.router = Router()
    host = None
    try:
        for pid, path, factory in app.plugins.host_specs:
            if pid == 'local_stickers':
                from plugins.local_stickers.host import create_host
                host = create_host(app)
                await host.start()
        if channel == 'napcatqq':
            from plugins.napcatqq.host import NapCat
            bot = NapCat(app)
            async def call(action, params):
                calls.append(params)
                return {'message_id':str(len(calls))}
            bot.call = call
            app.plugins.capabilities['channel:napcatqq']().adapter = bot
        for i in range(2):
            raw = RawInput(channel,str(i),'group' if channel == 'napcatqq' else 'private','123','local','hello',
                           raw_meta={'napcat_wake':True})
            result = await app.kernel.handle(raw)
            assert result.outcome == 'ok', result
            assert len(result.committed.receipts) == 1 + (expected and not (chance==50 and i==1))
            if chance==50:
                assert ('sticker' in prompts[i].system)==(i==0)
        assert ('情绪/开心' in prompts[0].system) == bool(chance and groups not in ('12', 'blocked'))
        assert ('你看到的自己先前发送的图片]\n表情包：情绪/开心' in '\n'.join(m['content'] for m in prompts[-1].messages)) == expected
        if groups and expected:
            assert calls[1]['message'][0]['data']['sub_type'] == 1
    finally:
        if host:
            await host.stop()
        app.close()

async def test_host_lifecycle_and_failed_text(tmp_path):
    from types import SimpleNamespace
    from core.contracts import Attachment, DeliveryPart, Receipt

    root = Path(__file__).resolve().parents[3]
    for folder in ['plugins/local_stickers', 'personas']:
        shutil.copytree(root/folder, tmp_path/folder,
                        ignore=shutil.ignore_patterns('tests', '__pycache__', 'stickers'))
    app = Application(tmp_path)
    original = app.defaults.senders.copy()
    history, view = app.store.history, app.media.view
    try:
        app.plugins.reload({'local_stickers': {'enabled': True, 'config': {}}})
        for _ in range(2):
            await app.hosts.refresh()
            assert app.hosts.status['local_stickers']['state'] == 'running'
            services = app.plugins.capabilities['expression:local_stickers']()
            assert services['prepare_sender']('web')
            sender = app.defaults.senders['web']
            assert services['prepare_sender']('web')
            assert sender is app.defaults.senders['web']
            image = Attachment('image', id='a'*64, summary='表情包：开心')
            part = DeliveryPart('', 'web', attachments=(image,))
            ctx = SimpleNamespace(turn_id='t', receipts=(Receipt('web', '', 'unknown', 1),))
            receipt = await sender(part, ctx, 1)
            assert receipt.status == 'failed' and receipt.error == 'previous_part_failed'
            assert (await sender(DeliveryPart('ok', 'web'), ctx, 0)).status == 'delivered'
            assert app.media.view('', [image], own=True).count('表情包：开心') == 1
            assert not app.media.view('', [image], own=False)
        app.plugins.reload({})
        await app.hosts.refresh()
        assert app.defaults.senders == original
        assert app.store.history == history and app.media.view == view
        assert not services
    finally:
        await app.hosts.stop()
        app.close()


def test_history_is_occurrence_specific():
    from dataclasses import replace
    from core.contracts import Message
    from plugins.local_stickers.host import history_message

    image = {'type':'image', 'id':'a'*64, 'summary':'表情包：开心'}
    normal = {'type':'image', 'id':'b'*64}
    message = Message('m', None, None, '', source='assistant',
                      metadata={'attachments':[image, normal]})
    user = replace(message, source='user')
    assert history_message(user) is user
    shown = history_message(message)
    assert shown.text.endswith('表情包：开心')
    assert list(shown.metadata['attachments']) == [normal]
    assert len(message.metadata['attachments']) == 2

@pytest.mark.parametrize('decision,expected', [
    ({'collect': True, 'category': '开心/微笑'}, True),
    ({'collect': False}, False),
    ({'collect': True, 'category': '../其他'}, False),
])
async def test_background_collection(tmp_path, decision, expected):
    import asyncio
    from core.contracts import Attachment
    from plugins.local_stickers.plugin import merged_catalog

    root = Path(__file__).resolve().parents[3]
    for folder in ['plugins/local_stickers', 'personas']:
        shutil.copytree(root/folder, tmp_path/folder, ignore=shutil.ignore_patterns('tests','__pycache__','stickers'))
    library = tmp_path/'已分类'
    category = library/'开心/微笑'
    category.mkdir(parents=True)
    original = category/'one.png'
    original.write_bytes(b'original')
    app = Application(tmp_path)
    started, release = asyncio.Event(), asyncio.Event()

    class Router:
        async def generate(self, packet, ctx, **kwargs):
            if packet.template_id == 'image-description-v1':
                return LLMResponse('夸张大笑的猫咪梗图' if expected else '普通风景照', model='test')
            if packet.template_id == 'sticker-collect-v1':
                assert kwargs['role'] == 'auxiliary'
                assert '开心/微笑' in packet.messages[-1]['content']
                started.set()
                await release.wait()
                return LLMResponse(json.dumps(decision), model='test')
            return LLMResponse('hello', model='test')

    try:
        app.media.router = app.defaults.router = app.agent.router = Router()
        cfg = {'local_stickers': {'enabled':True, 'config':{'conversation_whitelist':'web:123','directory':str(library),'willingness':0}}}
        app.config.values['plugins'] = cfg
        app.plugins.reload(cfg)
        await app.hosts.refresh()
        info = app.media.save(b'incoming', 'image/png')
        raw = RawInput('web','new','private','123','local','hello',
                       attachments=(Attachment('image', id=info['id'], mime=info['mime'], size=info['size']),))
        result = await asyncio.wait_for(app.kernel.handle(raw), 5)
        assert result.outcome == 'ok'
        await asyncio.wait_for(started.wait(), 2)
        saved = tmp_path/'插件保存'
        assert not saved.exists()
        release.set()
        host = dict(app.hosts.instances)['local_stickers']
        await asyncio.gather(*host.jobs)
        target = saved/'开心/微笑'/(info['id'] + '.png')
        assert merged_catalog(library, saved) == {'开心/微笑':[original] + ([target] if expected else [])}
        if expected:
            assert target.read_bytes() == b'incoming'
        else:
            assert not saved.exists()
    finally:
        await app.hosts.stop()
        app.close()


async def test_sticker_sender_follows_reloaded_napcat():
    from types import SimpleNamespace
    from core.contracts import DeliveryPart
    from plugins.local_stickers.host import Host
    from plugins.napcatqq.plugin import Channel

    old, new = Channel(), Channel()
    app = SimpleNamespace(defaults=SimpleNamespace(senders={}),
                          plugins=SimpleNamespace(capabilities={'channel:napcatqq': lambda: old}))
    host = Host(app, bindings=({}, None, None))
    assert host.prepare_sender('napcatqq')

    async def deliver(part, ctx, index):
        return 'new adapter'

    new.adapter = SimpleNamespace(sender=deliver)
    app.plugins.capabilities = {'channel:napcatqq': lambda: new}
    part = DeliveryPart('hello', 'napcatqq')
    assert await app.defaults.senders['napcatqq'](part, None, 0) == 'new adapter'
