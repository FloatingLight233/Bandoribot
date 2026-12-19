import time
import pytest
from core.contracts import ConversationKey,RawInput,plain
from test_v2 import app


def persona(app):
    if (app.root/'personas/viola').exists():
        app.personas.save('viola',trigger_names=['薇欧拉','cbz'],persona_mode='legacy')
    else:
        app.personas.create('薇欧拉',{'A_persona.md':'你是薇欧拉，会抱怨命令。','soul.md':''},trigger_names=['薇欧拉','cbz'],pid='viola')
    values=plain(app.config.values);values['persona']['default']='viola';app.update_config(values)


@pytest.mark.parametrize('channel,kind,dest,target_kind', [
    ('web','private','napcatqq','group'),
    ('web','private','napcatqq','private'),
    ('napcatqq','group','web','private'),
    ('napcatqq','private','web','private'),
])
async def test_remote_persona(app,channel,kind,dest,target_kind):
    persona(app)
    target = ConversationKey('default',dest,target_kind,target_kind+':123')
    source = ConversationKey('default',channel,kind,kind+':456')
    app.store.create_conversation(target)
    async def run(mid, action):
        text = f'/persona {target.policy_id} {action}'
        result = await app.kernel.handle(RawInput(channel,mid,kind,'456','alice',text))
        assert app.store.binding('conversation',source.key) is None
        return next(e['result'] for e in app.store.trace(result.turn_id) if e['event']=='command.execute')

    assert '仅限管理员' in await run('denied','薇欧拉')
    assert app.store.binding('conversation',target.key) is None
    app.config.values['admins'] = [channel+':alice']
    assert target.policy_id in await run('set','薇欧拉')
    assert app.store.binding('conversation',target.key) == 'viola'
    assert '未知人设' in await run('bad','missing')
    assert app.store.binding('conversation',target.key) == 'viola'
    assert target.policy_id in await run('clear','reset')
    assert app.store.binding('conversation',target.key) is None


@pytest.mark.parametrize('text',[
    'cbz，/task 骂哈基米10次，间隔一分钟，现在开始',
    '薇欧拉 /task 提醒我','@cbz，/task 提醒我','! /task 提醒我',
    '@99 /task 提醒我','cbz，薇欧拉：/task 提醒我',
    '/task 提醒我','cbz/task 提醒我','cbz：/task 提醒我',
    'cbz！！…… /task 提醒我','薇欧拉； /task 提醒我',
    '请帮忙，cbz，/task 提醒我',
])
async def test_address_then_command_uses_empty_execution(app,text):
    persona(app);seen=[]
    async def parse(description,ctx):
        assert ctx.persona.text==''
        seen.append(description)
        return {'plan':{'first_run_at':time.time()+3600,'actions':[{'kind':'text','text':'done'}]}}
    app.tasks.parse=parse
    result=await app.kernel.handle(RawInput('web','address','private','r','alice',text,raw_meta={'self_id':'99'}))
    assert result.outcome=='ok' and len(seen)==1
    assert not seen[0].startswith(('cbz','薇欧拉','@','!'))
    assert len(app.tasks.listing(app.tasks.admin()))==1
    assert app.store.messages('["default","web","private","private:r",null]')[0]['content']==text


@pytest.mark.parametrize('text',[
    '他说“/task 提醒我”','```\n/task 提醒我\n```',
    '> /task 提醒我','访问 https://example.invalid/task',
    '示例 `/task 提醒我`','"/task 提醒我"',
    '帮我/task 提醒我','随便什么开头，接着 /task 提醒我',
    '@other /task 提醒我','cbz，看看 /task 提醒我',
    'cbz怎么用/task','cbz，“/task 提醒我”',
    'xxcbz /task 提醒我',
    'cbz，看看! /task 提醒我',
])
async def test_embedded_quoted_and_other_addresses_do_not_execute(app,text):
    persona(app)
    async def forbidden(*args):raise AssertionError('not a command')
    app.tasks.parse=forbidden
    result=await app.kernel.handle(RawInput('web','not-command','private','r','alice',text))
    assert result.outcome=='ok'
    assert app.tasks.listing(app.tasks.admin())==[]
    assert not any(e['event']=='command.execute' for e in app.store.trace(result.turn_id))


@pytest.mark.parametrize('address', ['@薇欧拉，', '@ cbz！  ', '@ 99：', '＠99～ ', 'cbz, '])
async def test_addressed_plugin_preserves_argument(app, address):
    persona(app)
    seen = []
    async def handler(request, port):
        seen.append(request['argument'])
        return 'ok'
    app.plugins.capabilities['command:demo:echo'] = lambda: ({}, handler)
    text = address + '/demo:echo 原样，保留 /help'
    result = await app.kernel.handle(RawInput('web','plugin','private','r','alice',text,raw_meta={'self_id':'99'}))
    assert result.outcome == 'ok'
    assert seen == ['原样，保留 /help']


@pytest.mark.parametrize('argument', ['跟随默认人设', '跟随默认人设', 'reset'])
async def test_mention_resets_conversation_persona(app, argument):
    key = '["default","web","private","private:r",null]'
    await app.kernel.handle(RawInput('web','set','private','r','alice','/persona viola'))
    assert app.store.binding('conversation', key) == 'viola'
    text = '@薇欧拉，： /persona ' + argument
    result = await app.kernel.handle(RawInput('web','reset','private','r','alice',text))
    assert result.outcome == 'ok'
    assert app.store.binding('conversation', key) is None


@pytest.mark.parametrize('text,position,expected',[
    ('你好， /task 提醒我',2,True),
    ('， /task 提醒我',0,True),
    ('你好， /task 提醒我',0,False),
])
async def test_real_mention_offsets_require_only_punctuation_before_command(app,text,position,expected):
    persona(app);calls=[]
    async def parse(description,ctx):
        calls.append(description)
        return {'plan':{'first_run_at':time.time()+3600,'actions':[{'kind':'text','text':'done'}]}}
    app.tasks.parse=parse
    result=await app.kernel.handle(RawInput('web','at-position','private','r','alice',text,
        raw_meta={'self_id':'99','mentions':['99'],'bot_mention_offsets':[position]}))
    assert result.outcome=='ok'
    assert bool(calls)==expected
