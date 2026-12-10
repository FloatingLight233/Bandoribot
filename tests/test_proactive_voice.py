import importlib.util
import json
from pathlib import Path
import pytest
import yaml
from core.contracts import RawInput, TrustedInvocation
from core.sdk import PluginContext, Hook
from test_proactive_plugin import app


@pytest.mark.asyncio
@pytest.mark.parametrize('speak',[True,False])
async def test_trusted_proactive_runs_gsv_metadata_observers_only(app,speak):
    root=Path(__file__).resolve().parents[1]/'plugins/gptsovits_voice'
    spec=importlib.util.spec_from_file_location('proactive_gsv_test',root/'plugin.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    meta=yaml.safe_load((root/'manifest.yaml').read_text('utf-8'))
    schema=json.loads((root/'config.schema.json').read_text('utf-8'))
    config={k:v['default'] for k,v in schema['properties'].items() if 'default' in v}
    config.update(enabled=True,channels='cli',whitelist_groups='123',auto_start_gsv=False,translate_enabled=False,output_dir=str(app.root/'voice-test'))
    ctx=PluginContext('gptsovits_voice',config,meta['attach'],{})
    plugin=module.register(ctx)
    queued=[];plugin._schedule=lambda meta,text: queued.append((meta,text))
    skipped=[]
    async def transform(raw,frame): skipped.append('transform');return raw
    async def trigger(message,frame): skipped.append('trigger');return None
    app.plugins.hooks=tuple(sorted((*ctx.hooks,Hook('test','ingress','transform',transform),Hook('test','trigger','observe',trigger)),key=lambda h:(h.phase,h.priority)))
    if not speak:
        from core.contracts import LLMResponse
        async def no_speak(packet,frame): return LLMResponse('NO_SPEAK')
        app.plugins.hooks=(*app.plugins.hooks,Hook('test','llm.invoke','replace',no_speak))
    raw=RawInput('cli','synthetic','group','123','42','主动问候',source='proactive')
    result=await app.kernel.handle(raw,invocation=TrustedInvocation('proactive','deny'))
    if not speak:
        assert not queued and result.outcome!='ok'
        return
    assert result.outcome=='ok'
    assert not skipped
    assert len(queued)==1
    assert queued[0][0]['turn_id']==result.turn_id
    assert queued[0][0]['conversation_id']=='123'
    assert queued[0][1]
