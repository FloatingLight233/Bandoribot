import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace as NS
import pytest
from aiohttp import web

spec = importlib.util.spec_from_file_location('l2d_plugin', Path(__file__).parents[1] / 'plugin.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

def test_catalog_formats(tmp_path):
    for refs in [
        {'motions': {'tap': [{'file': 'wave.mtn'}]}, 'expressions': [{'name': 'smile'}]},
        {'FileReferences': {'Motions': {'tap': [{'File': 'wave.motion3.json'}, {'Name': 'hello', 'Command': 'x'}]},
                            'Expressions': [{'Name': 'smile'}]}}]:
        path = tmp_path / 'model.json'
        path.write_text(json.dumps(refs))
        result = m.catalog(path)
        assert result['expressions'] == {'smile': 0}
        motion = next(iter(result['motions'].values()))
        assert motion['type'] == 1
        assert Path(motion['mtn']).is_absolute()
        if 'FileReferences' in refs:
            assert result['motions']['tap:hello'] == {'type': 0, 'mtn': 'tap:hello'}

async def delivery_scenario(tmp_path, monkeypatch):
    import aiohttp
    import asyncio
    received = []
    class Socket:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def send_json(self, value): received.append(value)
    class Session(Socket):
        def ws_connect(self, *args, **kwargs): return Socket()
    monkeypatch.setattr(aiohttp, 'ClientSession', Session)
    async def inline(fn): return fn()
    monkeypatch.setattr(asyncio, 'to_thread', inline)
    path = tmp_path / 'test.wav'; path.write_bytes(b'RIFFtest')
    record = {'turn_id': 't1', 'text': 'hello', 'core_conversation_key': 'c1', 'absolute_file': str(path)}
    class Provider:
        settings = NS(audio_dir=tmp_path)
        async def wait_audio(self, turn_id, timeout):
            assert turn_id == 't1'
            return record
        def release_audio(self, result):
            assert result is record
            path.unlink()
    provider = Provider()
    cfg = {'send_audio': True}
    bridge = m.Bridge(NS(get_plugin_config=lambda k, d=None: cfg.get(k, d)))
    frame = NS(turn_id='t1', conversation=NS(key='c1'),
               accepted=NS(emotion='happy', actions=()), plan=NS(parts=[NS(text='hello')]),
               state={'capabilities': {'expression:gsv_audio': lambda: provider}})
    await bridge.deliver(frame)
    assert [x['msg'] for x in received] == [13302, 11000, 13500]
    assert received[-1]['data']['type'] == 1
    assert not path.exists()
    path.write_bytes(b'keep'); record['text'] = 'different'
    received.clear()
    await bridge.deliver(frame)
    assert 13500 not in [x['msg'] for x in received]
    assert path.exists()

def test_loader_and_llm_metadata():
    from core.plugins import PluginManager
    from core.contracts import LLMResponse
    manager = PluginManager(Path(__file__).parents[2])
    manager.reload({'live2dviewerex': {'enabled': True, 'config': {'selection_mode': 'llm'}}})
    hook = next(h for h in manager.hooks if h.plugin_id == 'live2dviewerex' and h.stage == 'llm.invoke')
    frame = NS(state={})
    coroutine = hook.fn(LLMResponse('你好<l2d>{"expression":"smile"}</l2d>'), frame)
    with pytest.raises(StopIteration) as result:
        coroutine.send(None)
    assert result.value.value.text == '你好'
    assert 'live2d_selection' not in frame.state  # Legacy tags are stripped, never trusted as judgment.

def test_unknown_selection_falls_back():
    cfg = {'mappings': {'default': {'expression': 'calm'}, 'wave': {'motion': 'tap:wave'}}}
    bridge = m.Bridge(NS(get_plugin_config=lambda k, d=None: cfg.get(k, d)))
    assert bridge.selection(NS(accepted=NS(emotion='missing', actions=('wave',)))) == {
        'expression': 'calm', 'motion': 'tap:wave'}

def test_delivery_protocol_and_cleanup(tmp_path, monkeypatch):
    import asyncio
    async def immediate(awaitable, timeout):
        return await awaitable
    monkeypatch.setattr(asyncio, 'wait_for', immediate)
    coroutine = delivery_scenario(tmp_path, monkeypatch)
    with pytest.raises(StopIteration):
        coroutine.send(None)

def test_default_profile_matches_shizuku_model():
    from jsonschema import Draft202012Validator
    folder = Path(__file__).parents[1]
    schema = json.loads((folder / 'config.schema.json').read_text(encoding='utf-8'))
    profile = json.loads((folder / 'shizuku-default.json').read_text(encoding='utf-8'))
    model = m.catalog(profile['model_path'])
    for selection in profile['mappings'].values():
        assert selection['motion'] in model['motions']
        assert selection['expression'] in model['expressions']
    for channels in ['web,cli', ['web', 'cli']]:
        Draft202012Validator(schema).validate({'channels': channels})

def test_selected_profile_overrides_legacy():
    cfg = {'active_mapping_profile': 'custom', 'mapping_profiles': {'custom': {
        'model_path': '', 'mappings': {'happy': {'expression': 'selected'}}}},
        'mappings': {'happy': {'expression': 'legacy'}}}
    bridge = m.Bridge(NS(get_plugin_config=lambda k, d=None: cfg.get(k, d)))
    assert bridge.selection(NS(accepted=NS(emotion='happy', actions=()))) == {'expression': 'selected'}
    cfg['active_mapping_profile'] = 'missing'
    with pytest.raises(ValueError, match='profile'):
        m.Bridge(NS(get_plugin_config=lambda k, d=None: cfg.get(k, d)))

def test_random_candidates_preserve_pairs(monkeypatch):
    from jsonschema import Draft202012Validator
    pairs = [{'motion':'a', 'expression':'x'}, {'motion':'b', 'expression':'y'}]
    monkeypatch.setattr(m.random, 'choice', lambda values: values[-1])
    # Frozen config converts arrays to tuples.
    assert m.Bridge.pick(tuple(pairs)) == pairs[1]
    schema = json.loads((Path(__file__).parents[1] / 'config.schema.json').read_text(encoding='utf-8'))
    Draft202012Validator(schema).validate({'mappings': {'happy': pairs}})

def test_generated_mapping_resource_validation():
    model = {'motions': {'tap:wave': {}}, 'expressions': {'smile': 0}}
    m.validate_mapping({'happy':[{'motion':'tap:wave','expression':'smile'}]}, model)
    for value in [{'happy': []}, {'happy': {'motion':'invented'}}, {'happy': {'command':'bad'}}]:
        with pytest.raises(ValueError):
            m.validate_mapping(value, model)

def test_editor_test_sends_selected_resource(tmp_path, monkeypatch):
    import asyncio
    import aiohttp
    path = tmp_path / 'model.json'
    path.write_text(json.dumps({'FileReferences': {'Motions': {'tap':[{'Name':'wave'}]},
                                                  'Expressions':[{'Name':'smile'}]}}))
    sent = []
    class Socket:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def send_json(self, value): sent.append(value)
    class Session(Socket):
        def ws_connect(self, url, **kwargs):
            assert url == 'ws://127.0.0.1:10086/api'
            return Socket()
    monkeypatch.setattr(aiohttp, 'ClientSession', Session)
    async def immediate(awaitable, timeout): return await awaitable
    monkeypatch.setattr(asyncio, 'wait_for', immediate)
    bridge = m.Bridge(NS(get_plugin_config=lambda key, default=None: False if key == 'ex_auto_port' else default))
    for kind, name, msg in [('motion','tap:wave',13200),('expression','smile',13300)]:
        coroutine = bridge.editor('test', {'model_path':str(path),'kind':kind,'name':name})
        with pytest.raises(StopIteration): coroutine.send(None)
        assert sent[-1]['msg'] == msg
        assert sent[-1]['data']['id'] == 0
    coroutine = bridge.editor('test', {'model_path':str(path),'kind':'motion','name':'unknown'})
    with pytest.raises(ValueError): coroutine.send(None)

def test_unpack_editor_does_not_require_existing_model(monkeypatch):
    import asyncio
    expected = {'models': [], 'model_path': 'decoded.model3.json'}
    def unpack(data):
        assert data['lpk_path'] == 'model.lpk'
        return expected
    async def immediate(fn, *args): return fn(*args)
    monkeypatch.setattr(m, 'unpack_for_editor', unpack)
    monkeypatch.setattr(asyncio, 'to_thread', immediate)
    bridge = m.Bridge(NS(get_plugin_config=lambda key, default=None: False if key == 'ex_auto_port' else default))
    coroutine = bridge.editor('unpack', {'lpk_path': 'model.lpk', 'workshop_config': 'config.json'})
    with pytest.raises(StopIteration) as result: coroutine.send(None)
    assert result.value.value is expected

def test_unpack_editor_requires_valid_source_paths(tmp_path):
    with pytest.raises(ValueError, match='LPK'):
        m.unpack_for_editor({'lpk_path':str(tmp_path/'missing.lpk'),'workshop_config':str(tmp_path/'config.json')})

def test_runtime_judges_final_reply_with_selected_profile(monkeypatch):
    import asyncio
    import aiohttp
    captured = []; sent = []
    class Socket:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def send_json(self, value): sent.append(value)
    class Session(Socket):
        def ws_connect(self, *args, **kwargs): return Socket()
    async def immediate(awaitable, timeout): return await awaitable
    monkeypatch.setattr(aiohttp, 'ClientSession', Session)
    monkeypatch.setattr(asyncio, 'wait_for', immediate)
    cfg = {'selection_mode': 'llm'}
    bridge = m.Bridge(NS(get_plugin_config=lambda k,d=None:cfg.get(k,d)))
    bridge.model = {'motions': {}, 'expressions': {'smile': 0}}
    bridge.profile = {'mappings': {'happy': {'expression':'smile'}}, 'resource_meanings': 'smile:happy face'}
    async def judge(*args):
        captured.append(args)
        return {'expression':'smile'}
    bridge.judge = judge
    frame = NS(accepted=NS(text='final accepted reply',emotion='happy',actions=()),
               plan=NS(parts=[NS(text='final accepted reply')]),state={})
    coroutine = bridge.deliver(frame)
    with pytest.raises(StopIteration): coroutine.send(None)
    assert captured[0][1:] == ('final accepted reply','happy',bridge.profile['mappings'],'smile:happy face')
    assert frame.state['live2d_selection'] == {'expression':'smile'}
    assert sent[0]['msg'] == 13300

def test_package_models_restore_saved_child_after_new_instance(tmp_path):
    root=tmp_path/'package';root.mkdir()
    for name in ['main.model3.json','costume.model3.json']:
        (root/name).write_text('{}')
    (root/'unpack-report.json').write_text(json.dumps({'entries':['main.model3.json'], 'models':[
        {'file':'main.model3.json','motions':2,'expressions':0},
        {'file':'costume.model3.json','motions':10,'expressions':4}]}))
    selected=root/'costume.model3.json'
    first=m.package_models(str(selected))
    assert first['selected_path']==str(selected)
    assert len(first['models'])==2
    assert first['models'][0]['entry'] is True
    assert first['models'][1]['expressions']==4
    bridge=m.Bridge(NS(get_plugin_config=lambda k,d=None:d),load_model=False)
    coroutine=bridge.editor('package_models',{'model_path':str(selected)})
    with pytest.raises(StopIteration) as result:coroutine.send(None)
    assert result.value.value==first
    (root/'costume.model3.json').unlink()
    restored=m.package_models(str(selected))
    assert restored['selected_path']==str(selected)
    assert restored['selected_exists'] is False
    assert restored['unavailable']==['costume.model3.json']
    assert len(restored['models'])==1


def test_package_models_plain_json_and_unsafe_report(tmp_path):
    model=tmp_path/'model.json';model.write_text('{}')
    assert m.package_models(str(model))['models']==[]
    assert m.package_models('')['models']==[]
    (tmp_path/'unpack-report.json').write_text(json.dumps({'models':[{'file':'../outside.model.json'}]}))
    with pytest.raises(ValueError,match='越界'):
        m.package_models(str(model))

def test_endpoint_discovers_live_port_and_respects_custom_url(tmp_path):
    install=tmp_path/'ViewerEX';(install/'bin').mkdir(parents=True)
    port_file=install/'bin/app_port';port_file.write_text('34644')
    cfg={'ex_install_path':str(install)}
    read=lambda k,d=None:cfg.get(k,d)
    assert m.ex_endpoint(read)=='ws://127.0.0.1:34644/api'
    port_file.write_text('55186')
    assert m.ex_endpoint(read)=='ws://127.0.0.1:55186/api'
    cfg['ex_url']='ws://127.0.0.1:10087/api'
    assert m.ex_endpoint(read)==cfg['ex_url']
    cfg['ex_url']='ws://127.0.0.1:10086/api';cfg['ex_auto_port']=False
    assert m.ex_endpoint(read)==cfg['ex_url']
