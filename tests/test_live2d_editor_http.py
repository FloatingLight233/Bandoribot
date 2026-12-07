"""Configuration tools remain available without enabling reply mirroring."""
import json
from types import SimpleNamespace
from core.http import create_app


def test_disabled_plugin_catalog_without_starting_host(app, tmp_path):
    path = tmp_path / 'model.json'
    path.write_text(json.dumps({'FileReferences': {'Motions': {'tap': [{'Name': 'wave'}]},
                                                 'Expressions': [{'Name': 'smile'}]}}))
    server = create_app(app)
    handler = next(route.handler for route in server.router.routes()
                   if route.method == 'POST' and route.resource.canonical == '/api/v1/plugins/{pid}/editor')
    class Request:
        match_info = {'pid': 'live2dviewerex'}
        async def json(self):
            return {'operation': 'catalog', 'model_path': str(path)}
    before = app.plugins.generation
    coroutine = handler(Request())
    try:
        coroutine.send(None)
    except StopIteration as result:
        response = json.loads(result.value.text)
    else:
        raise AssertionError('Catalog inspection must not start background work')
    assert response['expressions'] == {'smile': 0}
    assert 'tap:wave' in response['motions']
    assert app.plugins.generation == before
    assert 'expression:live2d_bridge' not in app.plugins.capabilities
    assert not app.started


def test_editor_entry_path_cannot_escape_plugin(tmp_path):
    from core.plugins import PluginManager
    import pytest
    plugin = tmp_path/'example'; plugin.mkdir()
    (plugin/'manifest.yaml').write_text('id: example\nname: Example\nversion: 1.0\napi_version: 1\neditor_entry: ../outside.py:create_editor\n')
    (tmp_path/'outside.py').write_text('def create_editor(app): pass')
    with pytest.raises(ValueError,match='editor path'):
        PluginManager(tmp_path).reload({})


def test_disabled_plugin_restores_package_selector_without_unpack(app,tmp_path):
    root=tmp_path/'saved-package';root.mkdir()
    selected=root/'costume.model3.json';selected.write_text('{}')
    (root/'main.model3.json').write_text('{}')
    (root/'unpack-report.json').write_text(json.dumps({'entries':['main.model3.json'],'models':[
        {'file':'main.model3.json','motions':1,'expressions':0},
        {'file':'costume.model3.json','motions':12,'expressions':3}]}))
    server=create_app(app)
    handler=next(route.handler for route in server.router.routes()
        if route.method=='POST' and route.resource.canonical=='/api/v1/plugins/{pid}/editor')
    class Request:
        match_info={'pid':'live2dviewerex'}
        async def json(self):return {'operation':'package_models','model_path':str(selected)}
    coroutine=handler(Request())
    try:coroutine.send(None)
    except StopIteration as result:response=json.loads(result.value.text)
    else:raise AssertionError('Restoring package list should not schedule extraction')
    assert len(response['models'])==2
    assert response['selected_path']==str(selected)
    assert not app.started


def test_plugin_settings_large_meaning_and_validation_feedback(app):
    from core.http import create_app
    server=create_app(app)
    handler=next(route.handler for route in server.router.routes()
        if route.method=='PUT' and route.resource.canonical=='/api/v1/plugins')
    class Request:
        method='PUT'
        def __init__(self,text):self.text=text
        async def json(self):return {'id':'live2dviewerex','enabled':False,'config':{
            'active_mapping_profile':'new','mapping_profiles':{'new':{'model_path':'','mappings':{},'resource_meanings':self.text}}}}
    def invoke(text):
        coroutine=handler(Request(text))
        try:coroutine.send(None)
        except StopIteration as result:return result.value
        raise AssertionError('Unexpected background work')
    accepted=invoke('x'*200000)
    assert accepted.status==200
    assert len(app.config.values['plugins']['live2dviewerex']['config']['mapping_profiles']['new']['resource_meanings'])==200000
    rejected=invoke('x'*1000001)
    assert rejected.status==400
    assert '1000000' in json.loads(rejected.text)['error']
    assert len(app.config.values['plugins']['live2dviewerex']['config']['mapping_profiles']['new']['resource_meanings'])==200000
