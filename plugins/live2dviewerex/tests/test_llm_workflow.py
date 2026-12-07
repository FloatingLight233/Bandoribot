import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace as NS
import pytest

spec=importlib.util.spec_from_file_location('l2d_host',Path(__file__).parents[1]/'host.py')
h=importlib.util.module_from_spec(spec);spec.loader.exec_module(h)


def run_now(coroutine):
    with pytest.raises(StopIteration) as result: coroutine.send(None)
    return result.value.value


def test_judge_and_compose_include_mapping_meanings_and_candidates(monkeypatch):
    captured=[]
    async def generate(packet,ctx):
        captured.append(json.loads(packet.messages[-1]['content']))
        return NS(text='{"expression":"smile"}')
    async def immediate(awaitable,timeout): return await awaitable
    monkeypatch.setattr(asyncio,'wait_for',immediate)
    app=NS(config=NS(values={'llm':{'providers':[{'id':'test'}]}},snapshot=lambda:NS()),defaults=NS(router=NS(generate=generate)))
    host=h.Host(app)
    model={'motions':{'tap:wave':{'mtn':'tap:wave','type':0}},'expressions':{'smile':0}}
    mapping={'happy':{'expression':'smile'}}
    result=run_now(host.judge(model,'hello','happy',mapping,'tap:wave:wave hand\nsmile:smile face'))
    assert result=={'expression':'smile'}
    assert captured[0]['reply']=='hello'
    assert captured[0]['mappings']==mapping
    assert captured[0]['resource_meanings'].startswith('tap:wave:')
    assert captured[0]['candidates']['motions']==['tap:wave']
    run_now(host.compose(model,'map happiness',mapping,'smile:smile face'))
    assert captured[1]['mappings']==mapping
    assert captured[1]['resource_meanings']=='smile:smile face'


def test_disabled_configuration_editor_reports_missing_provider(tmp_path):
    model=tmp_path/'model.json';model.write_text('{"FileReferences":{"Motions":{},"Expressions":[]}}')
    app=NS(plugins=NS(items=[{'id':'live2dviewerex','config':{}}]),config=NS(values={'llm':{'providers':[]}}))
    editor=h.create_editor(app)
    assert run_now(editor('catalog',{'model_path':str(model)}))=={'motions':{},'expressions':{}}
    with pytest.raises(h.EditorError) as error:
        editor('compose',{'model_path':str(model),'description':'happy mapping','mappings':{},'resource_meanings':''}).send(None)
    assert error.value.public_message
    assert 'LLM' in error.value.public_message


@pytest.mark.parametrize('error',[ConnectionRefusedError('refused'),TimeoutError('timeout')])
def test_network_failure_is_not_reported_as_file_failure(monkeypatch,error):
    import aiohttp
    class Session:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        def ws_connect(self,*args,**kwargs):raise error
    monkeypatch.setattr(aiohttp,'ClientSession',Session)
    cfg={'ex_auto_port':False,'ex_url':'ws://127.0.0.1:34567/api','model_id':2}
    app=NS(plugins=NS(items=[{'id':'live2dviewerex','config':cfg}]))
    editor=h.create_editor(app)
    with pytest.raises(h.EditorError) as caught:
        editor('test_connection',{}).send(None)
    message=caught.value.public_message
    assert '34567' in message
    assert 'EX' in message
    assert '文件读取' not in message


def test_missing_model_file_is_reported_as_file_failure(tmp_path):
    app=NS(plugins=NS(items=[{'id':'live2dviewerex','config':{}}]))
    editor=h.create_editor(app)
    with pytest.raises(h.EditorError) as caught:
        editor('catalog',{'model_path':str(tmp_path/'missing.model3.json')}).send(None)
    assert '文件不存在' in caught.value.public_message
