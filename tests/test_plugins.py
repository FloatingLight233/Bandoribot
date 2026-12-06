import pytest
from core.plugins import PluginManager
from conftest import raw


def plugin(root, pid, attach, code='def register(ctx): pass', extra=''):
    path = root/pid
    path.mkdir(parents=True)
    (path/'manifest.yaml').write_text(f'id: {pid}\nname: {pid}\nversion: 1.0\napi_version: 1\nentry: plugin.py:register\n'+attach+'\n'+extra, encoding='utf-8')
    (path/'plugin.py').write_text(code, encoding='utf-8')


def test_loader_rejects_commit_replace_even_disabled(tmp_path):
    plugin(tmp_path, 'bad', 'attach: [{stage: commit, op: replace}]')
    with pytest.raises(ValueError, match='S10'):
        PluginManager(tmp_path).reload({})


def test_loader_dependency_cycle(tmp_path):
    plugin(tmp_path, 'a', 'attach: []', extra='requires: {plugins: [b]}')
    plugin(tmp_path, 'b', 'attach: []', extra='requires: {plugins: [a]}')
    with pytest.raises(ValueError, match='cycle'):
        PluginManager(tmp_path).reload({'a':{'enabled':True},'b':{'enabled':True}})


def test_import_boundary(tmp_path):
    plugin(tmp_path, 'bad', 'attach: []', code='import core.stages\ndef register(ctx): pass')
    with pytest.raises(ValueError, match='implementation'):
        PluginManager(tmp_path).reload({'bad':{'enabled':True}})


def test_conflicting_replacements_rejected(tmp_path):
    for pid in ('a','b'):
        plugin(tmp_path,pid,'attach: [{stage: llm.invoke, op: replace}]',code='''
from core.contracts import LLMResponse
def register(ctx):
    @ctx.hook('llm.invoke','replace')
    async def replace(payload,frame): return LLMResponse('ok')
''')
    with pytest.raises(ValueError,match='Conflicting'):
        PluginManager(tmp_path).reload({'a':{'enabled':True},'b':{'enabled':True}})


def test_sdk_preserves_falsy_values():
    from core.sdk import PluginContext
    ctx=PluginContext('test',{'flag':False,'count':0,'text':''},[],{})
    assert ctx.get_plugin_config('flag',True) is False
    assert ctx.get_plugin_config('count',1)==0
    assert ctx.get_plugin_config('text','default')==''


async def test_order_around_and_observer_isolation(app):
    from core.sdk import Hook
    order=[]
    async def a(p,f): order.append('a')
    async def b(p,f): order.append('b')
    async def bad(p,f): raise RuntimeError('sensitive')
    async def outer(p,next_call,f):
        order.append('enter');result=await next_call(p);order.append('exit');return result
    app.plugins.hooks=(Hook('outer','normalize','around',outer),Hook('a','normalize','observe',a,priority=10),
                       Hook('b','normalize','observe',b,priority=20),Hook('bad','normalize','observe',bad,'post'))
    assert (await app.kernel.handle(raw())).outcome=='ok'
    assert order==['a','b','enter','exit']
