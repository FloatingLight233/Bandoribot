import httpx
import pytest
from core.contracts import LLMRequest
from core.services.llm import OpenAICompatibleProvider, ProviderError

@pytest.mark.asyncio
async def test_empty_diagnostics_do_not_log_response_content(monkeypatch,caplog):
    def handler(request):
        return httpx.Response(200,json={'choices':[{'message':{'content':'   ','reasoning_content':'private reasoning'},'finish_reason':'stop'}]})
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(handler),**kw))
    endpoint={'id':'ds','base_url':'https://example.com','model':'test','api_key':'dummy'}
    with pytest.raises(ProviderError,match='empty'):
        await OpenAICompatibleProvider().generate(LLMRequest('test',({'role':'user','content':'hi'},),params={'response_format':{'type':'json_object'}}),endpoint)
    assert '模型空正文诊断' in caplog.text
    assert 'reasoning_chars' in caplog.text and 'finish_reason' in caplog.text
    assert 'private reasoning' not in caplog.text
