import copy
import json
from urllib.parse import quote
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from core.http import create_app
from core.contracts import RawInput, ConversationKey, conversation_of, TrustedInvocation, MemoryItem


@pytest.mark.asyncio
async def test_external_conversation_reuse_titles_and_history(app):
    # A made-up channel verifies that the core has no QQ-specific behavior.
    conv = ConversationKey('default', 'example_im', 'group', 'group:123')
    for index in range(2):
        raw = RawInput('example_im', str(index), 'group', '123', 'alice', 'ordinary text',
                       raw_meta={'conversation_title':'ExampleIM · 群聊 测试群（123）'})
        await app.kernel.handle(raw, invocation=TrustedInvocation('user','deny'))
        assert conversation_of(raw) == conv
    listed = app.store.conversations()
    assert len(listed) == 1 and listed[0]['title'] == 'ExampleIM · 群聊 测试群（123）'
    assert len(app.store.messages(conv.key)) == 2
    async with TestClient(TestServer(create_app(app))) as client:
        response = await client.get('/api/v1/conversations')
        data = await response.json()
        assert data[0]['channel'] == 'example_im' and data[0]['can_send'] is False
        assert len(await (await client.get('/api/v1/messages',params={'conversation_key':conv.key})).json()) == 2
        assert (await client.post('/api/v1/turns',json={'conversation_key':conv.key,'text':'must not send'})).status == 403
        assert (await client.put('/api/v1/conversations/'+quote(conv.key,safe=''),json={'title':'自定义标题'})).status == 200
    app.store.create_conversation(conv, 'a new external name')
    assert app.store.conversations()[0]['title'] == '自定义标题'


def test_legacy_titles_private_group_and_memory_source(app):
    group = ConversationKey('default','third_party','group','group:123')
    private = ConversationKey('default','third_party','private','private:123')
    for conv in (group,private):
        app.store.db.execute('INSERT INTO conversations VALUES(?,?,?)',(conv.key,'新会话',1))
    titles = {c['key']:c['title'] for c in app.store.conversations()}
    assert titles[group.key] != titles[private.key]
    assert 'third_party' in titles[group.key] and '123' in titles[group.key]
    item = MemoryItem(id='example',tenant_id='default',layer='world',content='example',origin_conversation=group.key)
    assert app.management._view(item)['origin_conversation_title'] == titles[group.key]
    app.store.create_conversation(group,'Named group')
    assert next(c for c in app.store.conversations() if c['key']==group.key)['title'] == 'Named group'


@pytest.mark.asyncio
async def test_persona_budget_can_be_saved_from_standard_config(app):
    async with TestClient(TestServer(create_app(app))) as client:
        public = await (await client.get('/api/v1/config')).json()
        values = copy.deepcopy(public['values'])
        values['budget']['persona'] = 20000
        assert (await client.put('/api/v1/config',json=values)).status == 200
        assert app.config.values['budget']['persona'] == 20000
