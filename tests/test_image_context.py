import asyncio
import json
from types import SimpleNamespace
from dataclasses import replace
from core.contracts import ActorKey, Attachment, ConversationKey, Message, LLMResponse, RawInput
from test_v2 import app


def message(app, name, *, role='user', actor='alice', cached=False, media_id=None):
    media_id = media_id or app.media.save(name.encode(), 'image/png')['id']
    if cached:
        app.media._path(media_id, '.parse.json').write_text(json.dumps({'status':'success','text':'description-'+name}), encoding='utf-8')
    conv = ConversationKey('default','web','private','private:r')
    return Message(name,conv,ActorKey('default','web',actor),'',attachments=(Attachment('image',id=media_id),),source=role,turn_id=name)


def context(app, skip=False):
    values = __import__('core.contracts', fromlist=['plain']).plain(app.config.snapshot().values)
    values['media']['skip_self_images'] = skip
    return SimpleNamespace(config=SimpleNamespace(values=values),trace=[],turn_id='images')


def parser(app):
    calls = []
    async def parse(media_id,ctx):
        calls.append(media_id)
        return {'status':'success','text':'new-description'}
    app.media.parse = parse
    return calls


async def test_parallel_unique_images_preserve_order_and_cache(app):
    rows = [message(app, name) for name in ('a', 'b', 'c')]
    rows.append(message(app, 'again', media_id=rows[0].attachments[0].id))
    active = peak = calls = 0
    async def generate(*args, **kwargs):
        nonlocal active, peak, calls
        calls += 1
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(.01)
        active -= 1
        return LLMResponse('图像')
    app.media.router = SimpleNamespace(generate=generate)
    ctx = context(app)
    for hits in (0, 3):
        result = await app.media.image_context(rows, ctx, user_limit=4, round_limit=4)
        assert [x['message_id'] for x in result['items']] == ['a', 'b', 'c', 'again']
        assert all(x['text'].endswith('图像') for x in result['items'])
        assert ctx.trace[-1]['cache_hits'] == hits
        assert calls == 3 and peak == 2
    key = rows[0].attachments[0].id
    app.media._path(key, '.parse.json').write_text('{', encoding='utf-8')
    assert (await app.media.parse(key, ctx))['text'] == '图像'
    assert calls == 4


async def test_cached_user_image_consumes_quota(app):
    rows = [message(app,'one'),message(app,'two',cached=True),message(app,'three')]
    calls = parser(app)
    result = await app.media.image_context(rows,context(app),user_limit=2,round_limit=10)
    assert [item['message_id'] for item in result['items']] == ['two','three']
    assert calls == [rows[2].attachments[0].id]
    assert result['user_images'] == 2


async def test_own_images_extend_selection_without_counting(app):
    rows = [message(app,'user'),message(app,'own1',role='assistant'),message(app,'own2',actor=app.config.values['bot_user_id'])]
    calls = parser(app)
    result = await app.media.image_context(rows,context(app),user_limit=1,round_limit=10)
    assert len(calls) == 3
    assert result['user_images'] == 1
    assert [item['self'] for item in result['items']] == [False,True,True]
    assert all('你看到的自己先前发送' in item['text'] for item in result['items'][1:])


async def test_skip_own_cached_and_new_images_but_count_rounds(app):
    rows = [message(app,'old-user'),message(app,'cached-own',role='assistant',cached=True),message(app,'new-own',role='assistant')]
    calls = parser(app)
    result = await app.media.image_context(rows,context(app,skip=True),user_limit=1,round_limit=2)
    assert result['items'] == []
    assert result['scanned_rounds'] == 2
    assert calls == []
    result = await app.media.image_context(rows,context(app,skip=True),user_limit=1,round_limit=3)
    assert [item['message_id'] for item in result['items']] == ['old-user']
    assert len(calls) == 1


def test_skip_own_media_view_ignores_both_cache_states(app):
    for cached in (False, True):
        own = message(app,'own-'+str(cached),role='assistant',cached=cached)
        assert app.media.view('ordinary text',own.attachments,own=True,skip_self_images=True) == 'ordinary text'
        if cached:
            assert app.media.view('ordinary text',own.attachments,own=False,skip_self_images=True).endswith('description-own-True')


async def test_round_limit_stops_own_image_extension(app):
    rows = [message(app,'user'),message(app,'self1',role='assistant'),message(app,'self2',role='assistant')]
    calls = parser(app)
    result = await app.media.image_context(rows,context(app),user_limit=2,round_limit=2)
    assert [item['message_id'] for item in result['items']] == ['self1','self2']
    assert result['user_images'] == 0
    assert len(calls) == 2


async def test_cached_ownership_marker_is_per_occurrence(app):
    own = message(app,'same',role='assistant',cached=True)
    user = message(app,'forward',media_id=own.attachments[0].id)
    parser(app)
    result = await app.media.image_context([user,own],context(app),user_limit=1,round_limit=2)
    assert '你看到的用户' in result['items'][0]['text']
    assert '你看到的自己先前发送' in result['items'][1]['text']
    assert '你看到的自己先前发送' not in app.media.result(own.attachments[0].id)['text']


async def test_multiple_images_in_message_take_latest(app):
    a,b,c = [message(app,name,cached=True) for name in ('a','b','c')]
    combined = replace(a,attachments=(*a.attachments,*b.attachments,*c.attachments))
    calls = parser(app)
    result = await app.media.image_context([combined],context(app),user_limit=2,round_limit=1)
    assert [item['media_id'] for item in result['items']] == [b.attachments[0].id,c.attachments[0].id]
    assert calls == []


async def test_chat_omits_unselected_cached_images(app):
    class Vision:
        async def generate(self,packet,ctx,**kwargs):
            return LLMResponse('parsed-'+ctx.raw.message_id)
    app.media.router = Vision()
    for index in range(3):
        if index == 2:
            values = __import__('core.contracts',fromlist=['plain']).plain(app.config.snapshot().values)
            values['media']['image_count'] = 2
            app.update_config(values)
        media = app.media.save(str(index).encode(),'image/png')
        result = await app.kernel.handle(RawInput('web',str(index),'private','r','alice','text',attachments=(Attachment('image',id=media['id']),)))
        assert result.outcome == 'ok'
    user_text = '\n'.join(m['content'] for m in app.kernel.live_prompts[result.turn_id]['messages'] if m['role']=='user')
    assert 'parsed-0' not in user_text
    assert 'parsed-1' in user_text and 'parsed-2' in user_text
