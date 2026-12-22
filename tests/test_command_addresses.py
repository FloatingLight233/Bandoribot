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


@pytest.mark.parametrize('kind', ['private', 'group'])
async def test_persona_without_id_only_changes_current_conversation(app, kind):
    persona(app)
    current = ConversationKey('default', 'web', kind, kind + ':456')
    other = ConversationKey('default', 'web', kind, kind + ':789')
    app.store.create_conversation(other)
    name = app.personas.resolve('hoka').name
    result = await app.kernel.handle(RawInput('web', 'local', kind, '456', 'alice', 'cbz /persona ' + name))
    assert any(e['event'] == 'command.execute' and '本会话' in e['result'] for e in app.store.trace(result.turn_id))
    assert app.store.binding('conversation', current.key) == 'hoka'
    assert app.store.binding('conversation', other.key) is None
    assert app.config.values['persona']['default'] == 'viola'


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
        text = f'cbz /persona {target.policy_id} {action}'
        result = await app.kernel.handle(RawInput(channel,mid,kind,'456','alice',text))
        assert app.store.binding('conversation',source.key) is None
        return next(e['result'] for e in app.store.trace(result.turn_id) if e['event']=='command.execute')

    app.config.values['admin_commands'] = ['/persona']
    assert '仅限管理员' in await run('denied','薇欧拉')
    assert app.store.binding('conversation',target.key) is None
    app.config.values['admins'] = [channel+':alice']
    assert target.policy_id in await run('set','薇欧拉')
    assert app.store.binding('conversation',target.key) == 'viola'
    assert '未知人设' in await run('bad','missing')
    assert app.store.binding('conversation',target.key) == 'viola'
    app.config.values.update(admin_commands=[], admins=[])
    assert target.policy_id in await run('clear','reset')
    assert app.store.binding('conversation',target.key) is None


@pytest.mark.parametrize('text',[
    'cbz，/task 骂哈基米10次，间隔一分钟，现在开始',
    '薇欧拉 /task 提醒我','@cbz，/task 提醒我',
    '@99 /task 提醒我','cbz，薇欧拉：/task 提醒我',
    'cbz/task 提醒我','cbz：/task 提醒我',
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
    await app.kernel.handle(RawInput('web','set','private','r','alice','hoka /persona viola'))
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

@pytest.mark.parametrize('text', [
    '/plugin reload', '/task list', '/task 明早叫醒我', '/help', '/persona viola',
    '/demo:echo', '! /plugin list', '/task hoka /plugin reload',
])
async def test_unaddressed_commands_are_silent(app, text):
    app.config.values['admins'] = ['web:alice']
    app.store.db.execute('INSERT INTO command_pending VALUES(?,?,?,0)',
        ('web:alice', '["default","web","private","private:r",null]', '{}'))
    result = await app.kernel.handle(RawInput('web','bare','private','r','alice',text))
    assert result.outcome == 'silent'
    assert not any(e['event']=='command.execute' for e in app.store.trace(result.turn_id))
    assert app.store.db.execute('SELECT payload FROM command_pending').fetchone()[0] == '{}'


async def test_plugin_management(app):
    import shutil
    from pathlib import Path
    folder = app.root/'plugins/task_example'
    shutil.copytree(Path(__file__).resolve().parents[1]/'plugins/task_example', folder)
    with (folder/'manifest.yaml').open('a', encoding='utf8') as manifest:
        manifest.write('\nconfig_schema: schema.json\n')
    (folder/'schema.json').write_text('{"type":"object","properties":{"label":{"type":"string"}}}')
    app.config.values['admins'] = ['web:alice']
    async def run(mid, args, user='alice'):
        result = await app.kernel.handle(RawInput('web',mid,'private','r',user,'hoka /plugin '+args))
        return next(e['result'] for e in app.store.trace(result.turn_id) if e['event']=='command.execute')
    generation = app.plugins.generation
    app.config.values['admin_commands'] = ['/plugin']
    assert '仅限管理员' in await run('deny','reload','bob')
    assert app.plugins.generation == generation
    assert '已重载' in await run('reload','reload')
    assert app.plugins.generation == generation + 1
    app.config.values['admin_commands'] = []
    assert 'task_example' in await run('list','list','bob')
    assert 'label' in await run('show','show task_example')
    other = app.root/'plugins/other'
    other.mkdir()
    (other/'manifest.yaml').write_text('id: other\nversion: "1"\napi_version: 1\nhost_entry: host.py:Host\n')
    (other/'plugin.py').write_text('def register(ctx): ctx.provide("expression:other", lambda: ctx)')
    (other/'host.py').write_text(
        'class Host:\n    def __init__(self, app): pass\n    async def start(self): pass\n    async def stop(self): pass\n')
    await run('discover','reload')
    await run('other','enable other')
    await app.hosts.refresh()
    host = dict(app.hosts.instances)['other']
    factory = app.plugins.capabilities['expression:other']
    assert 'JSON' in await run('invalid','set task_example label 1')
    assert '已更新' in await run('set','set task_example label "a b"')
    assert '已启用' in await run('on','enable task_example')
    assert 'command:task_example:count' in app.plugins.capabilities
    assert factory().capability('command:task_example:count') is app.plugins.capabilities['command:task_example:count']
    before = app.plugins.capabilities['command:task_example:count']
    assert '已更新' in await run('edit','set task_example label "a b"')
    assert app.plugins.capabilities['command:task_example:count'] is not before
    assert '已停用' in await run('off','disable task_example')
    assert 'command:task_example:count' not in app.plugins.capabilities
    assert app.config.values['plugins']['task_example']['config']['label'] == 'a b'
    await app.hosts.refresh()
    assert dict(app.hosts.instances)['other'] is host
    assert app.plugins.capabilities['expression:other'] is factory
    await run('all','reload')
    await app.hosts.refresh()
    assert dict(app.hosts.instances)['other'] is not host
    assert app.plugins.capabilities['expression:other'] is not factory
    await app.hosts.stop()

async def test_two_cores_only_addressed_persona_executes_and_shared_changes_reload_peers(tmp_path):
    import shutil
    from pathlib import Path
    from core.multicore import CoreManager
    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root/'personas', tmp_path/'personas')
    for pid in ('task_example', 'asr'):
        shutil.copytree(root/'plugins'/pid, tmp_path/'plugins'/pid)
    # A mixed-scope plugin shares a field but keeps enablement local.
    example = tmp_path/'plugins/task_example'
    with (example/'manifest.yaml').open('a', encoding='utf8') as manifest:
        manifest.write('\nconfig_schema: schema.json\nconfig_scope: {default: core, shared: [/config/label]}\n')
    (example/'schema.json').write_text('{"type":"object","properties":{"label":{"type":"string"}}}')
    workspace = CoreManager(tmp_path)
    second_id = workspace.create('第二核心')['id']
    apps = []
    try:
        for cid, name in [('default','hoka'), (second_id,'viola')]:
            view = workspace.config.view(cid)
            settings = plain(view.values)
            settings['admins'] = ['web:alice']
            settings['persona']['default'] = name
            view.save(settings)
            apps.append(workspace._application(cid))
        first, second = apps
        for mid, command, expected, shared in [
            ('enable','enable task_example','已启用',False),
            ('reload','reload','已重载',False),
            ('shared','enable asr','已启用',True),
            ('language','set asr language "en"','已更新',True),
            ('unchanged','set asr language "en"','已更新',False),
            ('off','disable asr','已停用',True),
            ('mixed','set task_example label "both"','已更新',True),
        ]:
            raw = RawInput('web',mid,'private','r','alice','薇欧拉 /plugin '+command)
            before = first.plugins.generation
            assert (await first.kernel.handle(raw)).outcome == 'silent'
            assert first.plugins.generation == before
            result = await second.kernel.handle(raw)
            answer = next(e['result'] for e in second.store.trace(result.turn_id) if e['event']=='command.execute')
            assert expected in answer
            assert ('共享配置已变更' in answer) == shared
            assert first.plugins.generation == before + int(shared)
            for app in apps:
                asr = next(item for item in app.plugins.items if item['id']=='asr')
                assert asr['state'] == ('enabled' if mid in ('shared','language','unchanged') else 'disabled')
                if mid in ('language','unchanged','off'):
                    assert asr['config']['language'] == 'en'
        for app in apps:
            example_item = next(item for item in app.plugins.items if item['id']=='task_example')
            assert example_item['config']['label'] == 'both'
        assert 'command:task_example:count' not in first.plugins.capabilities
        assert 'command:task_example:count' in second.plugins.capabilities
        assert not workspace.config.view('default').values['plugins'].get('asr', {}).get('enabled')
    finally:
        await workspace.close()


async def test_persona_queries_and_access(app):
    persona(app)
    key = ConversationKey('default', 'web', 'private', 'private:r').key
    async def run(mid, args=''):
        result = await app.kernel.handle(RawInput('web', mid, 'private', 'r', 'alice', 'cbz /persona' + args))
        return next(e['result'] for e in app.store.trace(result.turn_id) if e['event']=='command.execute')

    assert await run('current') == '本会话当前人设：viola · 薇欧拉'
    listing = await run('all', ' list')
    assert listing.count('【当前使用】') == 1
    assert 'viola · 薇欧拉 【当前使用】' in listing
    assert all(p['id'] + ' · ' + p['name'] in listing for p in app.personas.listing())
    app.config.values['admin_commands'] = ['persona']
    for index, args in enumerate(['', ' list', ' hoka', ' reset']):
        assert await run('denied'+str(index), args) == '此命令仅限管理员'
    assert app.store.binding('conversation', key) is None
    app.config.values['admins'] = ['web:alice']
    assert '薇欧拉' in await run('allowed')
