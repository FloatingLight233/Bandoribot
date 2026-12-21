import json
from types import SimpleNamespace
import httpx
import pytest
from core.contracts import LLMRequest, PromptPacket, plain
from core.services.llm import ModelRouter, OpenAICompatibleProvider, ProviderError
from core.services.storage import SQLiteStore
from core.sdk.reply_protocol import ReplyProtocol


ENDPOINT = {'id':'test','model':'mock-model','base_url':'https://example.invalid/v1','api_key':'test-provider-secret-not-real'}


def mock_responses(monkeypatch, contents):
    requests = []
    original = httpx.AsyncClient
    def handler(request):
        requests.append(json.loads(request.content))
        content, reasoning = contents[len(requests)-1]
        return httpx.Response(200,json={
            'choices':[{'message':{'content':content,'reasoning_content':reasoning},'finish_reason':'stop'}],
            'usage':{'prompt_tokens':10,'completion_tokens':5,'total_tokens':15}})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(handler),**kwargs))
    return requests


def context():
    return SimpleNamespace(turn_id='test-turn',trace=[],config=SimpleNamespace(values={'llm':{
        'providers':[ENDPOINT],'timeout':10,'fake_delay':0,'blacklist_seconds':300}}))


def packet(format_type='json_object'):
    messages = ({'role':'system','content':'Reply with JSON containing a reply string.'}, {'role':'user','content':'hello'})
    return PromptPacket(messages[0]['content'],messages,(),'hash',generation_params={
        'response_format':{'type':format_type},'temperature':.7})


async def test_provider_allows_empty_api_key_without_authorization_header(monkeypatch):
    requests = []
    original = httpx.AsyncClient
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={'choices':[{'message':{'content':'hello'},'finish_reason':'stop'}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(
        transport=httpx.MockTransport(handler), **kwargs))
    endpoint = {key:value for key,value in ENDPOINT.items() if key != 'api_key'}
    result = await OpenAICompatibleProvider().generate(
        LLMRequest('mock-model', packet().messages), endpoint)
    assert result.text == 'hello'
    assert len(requests) == 1
    assert 'authorization' not in requests[0].headers


async def test_provider_marks_whitespace_empty_despite_character_count(monkeypatch,caplog):
    mock_responses(monkeypatch,[(' \n'*83,'private reasoning')])
    with pytest.raises(ProviderError) as error:
        await OpenAICompatibleProvider().generate(LLMRequest('mock-model',packet().messages),ENDPOINT)
    assert error.value.category == 'empty'
    assert error.value.raw_payload['choices'][0]['message']['content'] == ' \n'*83
    assert 'non_whitespace_chars="0"' in caplog.text
    assert 'private reasoning' not in caplog.text


async def test_json_whitespace_retries_once_without_flag_and_preserves_contract(monkeypatch):
    requests = mock_responses(monkeypatch,[(' '*166,'private reasoning'),('{"reply":"hello"}','')])
    ctx = context()
    request_packet = packet()
    tools = ({'type':'function','function':{'name':'example','parameters':{'type':'object'}}},)
    result = await ModelRouter().generate(request_packet,ctx,tools=tools)
    assert result.text == '{"reply":"hello"}'
    assert len(requests) == 2
    assert 'response_format' in requests[0] and 'response_format' not in requests[1]
    assert requests[0]['messages'] == requests[1]['messages'] == plain(request_packet.messages)
    assert requests[0]['tools'] == requests[1]['tools'] == plain(tools)
    assert requests[1]['temperature'] == .7
    assert request_packet.generation_params['response_format']['type'] == 'json_object'
    responses = [event for event in ctx.trace if event['event']=='model.response']
    assert responses[0]['error'] == 'empty'
    assert responses[0]['response']['raw_payload']['choices'][0]['message']['reasoning_content'] == 'private reasoning'
    assert SQLiteStore._trace_usage(ctx.trace)[:3] == (20,10,30)


@pytest.mark.parametrize('blank', [False, True])
async def test_shared_reply_keeps_voice_fields_and_json_mode(monkeypatch, blank):
    ctx = context()
    ctx.config.values['budget'] = {'total':4096, 'reserved_output':512}
    protocol = ReplyProtocol()
    data = {'reply':'你好', 'irodori_ja':'こんにちは', 'irodori_style':'明るく', 'voice_translation':'こんにちは'}
    for key in list(data)[1:]:
        protocol.request_field(ctx.turn_id, key, '语音字段', example=data[key])
    prepared = protocol.prepare(packet(), ctx)
    requests = mock_responses(monkeypatch, ([(' '*55,'private reasoning')] if blank else [])
                              + [(json.dumps(data),'')])
    response = await ModelRouter().generate(prepared, ctx)
    assert protocol.extract(response, ctx).text == '你好'
    assert protocol.result(ctx.turn_id) == data
    assert len(requests) == 1 + int(blank)
    assert all(r['response_format'] == {'type':'json_object'} for r in requests)
    assert '以 { 开始' in requests[0]['messages'][0]['content']
    assert prepared.messages[-1]['content'] == 'hello'
    assert requests[0]['messages'][-1]['content'].count('[输出格式]') == 1
    if blank:
        assert requests[1]['messages'] == requests[0]['messages']
        assert 'private reasoning' not in str(requests[1])


async def test_repeated_empty_is_bounded_and_does_not_send_reasoning(monkeypatch):
    requests = mock_responses(monkeypatch,[(' ','private reasoning'),('\n','more private reasoning')])
    ctx = context()
    with pytest.raises(ProviderError) as error:
        await ModelRouter().generate(packet(),ctx)
    assert error.value.category == 'providers_exhausted'
    assert len(requests) == 2


async def test_valid_json_does_not_retry(monkeypatch):
    requests = mock_responses(monkeypatch,[('{"reply":"hello"}','')])
    result = await ModelRouter().generate(packet(),context())
    assert result.text == '{"reply":"hello"}' and len(requests) == 1


async def test_non_json_or_schema_empty_does_not_relax_format(monkeypatch):
    requests = mock_responses(monkeypatch,[(' ','')])
    with pytest.raises(ProviderError):
        await ModelRouter().generate(packet('json_schema'),context())
    assert len(requests) == 1


async def test_invalid_content_type_does_not_trigger_empty_fallback(monkeypatch):
    requests = mock_responses(monkeypatch,[([{'type':'unknown'}],'')])
    ctx = context()
    with pytest.raises(ProviderError):
        await ModelRouter().generate(packet(),ctx)
    assert len(requests) == 1
    assert any(event.get('category')=='invalid_content' for event in ctx.trace)
