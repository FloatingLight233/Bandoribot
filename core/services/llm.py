import asyncio
import os
import time
from dataclasses import replace
import httpx
from core.contracts import LLMRequest, LLMResponse, digest, plain
from core.observability import event, register_secrets
import logging
from urllib.parse import urlsplit


def thinking_params(endpoint):
    """An unset switch preserves the provider's existing default behavior."""
    if 'thinking_enabled' not in endpoint:
        return {}
    enabled = endpoint['thinking_enabled']
    parameter = endpoint.get('thinking_parameter', 'auto')
    if parameter == 'auto':
        host = (urlsplit(endpoint['base_url']).hostname or '').lower()
        model = endpoint.get('model', '').lower()
        if host == 'api.deepseek.com':
            parameter = 'thinking'
        elif host == 'api.openai.com' or model.startswith(('gpt-', 'o1', 'o3', 'o4')):
            parameter = 'reasoning_effort'
        else:
            parameter = 'enable_thinking'
    if parameter == 'thinking':
        return {'thinking': {'type': 'enabled' if enabled else 'disabled'}}
    if parameter == 'reasoning_effort':
        return {'reasoning_effort': 'medium' if enabled else 'none'}
    return {'enable_thinking': enabled}


class ProviderError(Exception):
    def __init__(self, category, retryable=True, *, raw_payload=None):
        super().__init__(category)
        self.category, self.retryable = category, retryable
        self.raw_payload = raw_payload


class FakeProvider:
    async def generate(self, request, delay=0):
        await asyncio.sleep(delay)
        text = request.messages[-1]['content']
        return LLMResponse('【演示模式】收到你的消息：' + text,
                           usage={},
                           model='fake', finish_reason='stop')


class OpenAICompatibleProvider:
    def __init__(self, endpoint=None, timeout=120):
        self.endpoint, self.timeout = endpoint, timeout

    async def generate(self, request, endpoint=None, timeout=None):
        endpoint = endpoint or self.endpoint
        timeout = timeout or self.timeout
        if endpoint is None:
            raise ProviderError('missing_endpoint', False)
        key = endpoint.get('api_key') or os.environ.get(endpoint.get('key_env', ''))
        if key:
            register_secrets([key])
        headers = {'Authorization': 'Bearer ' + key} if key else {}
        start = time.monotonic()
        if request.params.get('response_format'):
            event('模型结构化请求', request_id=request.request_id, model=endpoint['model'],
                  response_format=plain(request.params['response_format']),
                  message_count=len(request.messages),
                  system_chars=sum(len(m.get('content') or '') for m in request.messages if m['role']=='system'),
                  total_message_chars=sum(len(m.get('content') or '') for m in request.messages))
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                response = await client.post(endpoint['base_url'].rstrip('/') + '/chat/completions',
                    headers=headers,
                    json={'model': endpoint['model'], 'messages': plain(request.messages), 'stream': False,
                          **({'tools':plain(request.tools)} if request.tools else {}),
                          **plain(request.params), **thinking_params(endpoint)})
            if response.status_code >= 400:
                raise ProviderError('timeout' if response.status_code == 408 else 'rate_limit' if response.status_code == 429 else 'http_' + str(response.status_code),
                                    response.status_code in (408, 429) or response.status_code >= 500)
            data = response.json()
            choice = data['choices'][0]
            text = choice['message'].get('content') or ''
            tool_calls=choice['message'].get('tool_calls') or ()
            if not isinstance(text, str) or (not text.strip() and not tool_calls):
                message = choice['message']
                event('模型空正文诊断', level=logging.WARNING, request_id=request.request_id, provider=endpoint.get('id',''),
                      model=endpoint['model'], finish_reason=choice.get('finish_reason',''),
                      content_type=type(message.get('content')).__name__, content_chars=len(text) if isinstance(text,str) else 0,
                      non_whitespace_chars=len(text.strip()) if isinstance(text,str) else 0,
                      reasoning_chars=len(message.get('reasoning_content') or '') if isinstance(message.get('reasoning_content'),str) else 0,
                      has_refusal=bool(message.get('refusal')), response_format=plain(request.params.get('response_format',{})))
                raise ProviderError('empty' if isinstance(text, str) else 'invalid_content', raw_payload=data)
            usage = {k: v for k, v in (data.get('usage') or {}).items()
                     if isinstance(v, int) and not isinstance(v, bool) and v >= 0}
            return LLMResponse(text, tool_calls=tuple(tool_calls), usage=usage, finish_reason=choice.get('finish_reason', ''),
                               model=endpoint['model'], latency_ms=int((time.monotonic()-start)*1000), raw_ref=digest(data), raw_payload=data)
        except httpx.TransportError as exc:
            raise ProviderError('timeout' if isinstance(exc, httpx.TimeoutException) else 'network') from None
        except (KeyError, IndexError, TypeError, ValueError):
            raise ProviderError('invalid_response') from None


class ModelRouter:
    def __init__(self, fake=None, real=None):
        self.fake = fake or FakeProvider()
        self.real = real or OpenAICompatibleProvider()
        self.blacklist = {}
        self.publish = None
        self.usage = None

    async def _attempt(self, request, packet, ctx, endpoint, timeout, role, purpose, requires_multimodal):
        import uuid
        usage_id = uuid.uuid4().hex
        ctx.trace.append({'event':'model.request', 'provider':endpoint['id'], 'role':role,
                          'multimodal':requires_multimodal, 'request':plain(request)})
        if self.publish:
            self.publish(ctx.turn_id, packet, request, role=role, purpose=purpose)
        try:
            async with asyncio.timeout(timeout):
                result = await self.real.generate(request, endpoint, timeout)
        except (ProviderError, TimeoutError, asyncio.CancelledError) as exc:
            raw = getattr(exc, 'raw_payload', None)
            usage = {}
            if raw is not None:
                usage = {k:v for k,v in (raw.get('usage') or {}).items()
                         if type(v) is int and v >= 0}
            ctx.trace.append({'event':'model.response', 'provider':endpoint['id'], 'error':getattr(exc, 'category', type(exc).__name__),
                              'response':{'usage':usage, 'usage_id':usage_id, 'raw_payload':raw or {}}})
            if self.usage:
                self.usage.report(usage, call_id=usage_id, ctx=ctx, role=role, purpose=purpose,
                                  provider=endpoint['id'], status='error')
            raise
        result = replace(result, usage_id=usage_id)
        if self.usage:
            self.usage.report(result.usage, call_id=usage_id, ctx=ctx, role=role, purpose=purpose, provider=endpoint['id'])
        ctx.trace.append({'event':'model.response', 'provider':endpoint['id'], 'response':plain(result)})
        return result

    async def generate(self, packet, ctx, *, tools=(), role='main', requires_multimodal=False):
        config = ctx.config.values['llm']
        endpoints = config['providers']
        purpose = getattr(ctx, 'request_purpose', 'image' if packet.template_id == 'image-description-v1' else 'reply')
        if role=='main' and purpose=='reply' and 'budget' in ctx.config.values:
            from core.services.prompt_budget import message_cost, definition_cost, PromptBudgetExceeded
            budget = ctx.config.values['budget']
            limit = budget['total']-budget['reserved_output']
            cost = sum(definition_cost(t) for t in tools)
            actual = message_cost(packet.messages)+cost
            if actual>limit:
                raise PromptBudgetExceeded('llm.invoke',actual,limit,cost)
        if role not in ('main', 'auxiliary'):
            raise ValueError('Unknown model role')
        if not endpoints and not requires_multimodal:
            request = LLMRequest('fake', packet.messages, tools=tools, params=packet.generation_params, request_id=ctx.turn_id)
            if self.publish:
                self.publish(ctx.turn_id, packet, request, role=role, purpose=purpose)
            if purpose=='reply' and getattr(ctx,'state',{}).get('message') is not None:
                # Never echo a profile or recalled memory in the offline demo.
                request = replace(request,messages=({'role':'user','content':ctx.state.get('command_reply_fallback',ctx.state['message'].text)},))
            return await self.fake.generate(request, config['fake_delay'])
        ordered = [e for e in endpoints if role in e.get('roles', ('main', 'auxiliary'))
                   and (not requires_multimodal or e.get('multimodal', False))]
        for endpoint in ordered:
            if self.blacklist.get(endpoint['id'], 0) > time.monotonic():
                continue
            timeout = endpoint.get('timeout', config['timeout'])
            request = LLMRequest(endpoint['model'], packet.messages, tools=tools,
                                 params={**plain(packet.generation_params), **thinking_params(endpoint)},
                                 request_id=ctx.turn_id)
            shared_reply = (
                role == 'main' and purpose == 'reply'
                and request.params.get('response_format', {}).get('type') == 'json_object'
                and any(section.id == 'core:reply' for section in packet.sections)
            )
            if shared_reply:
                # Prepare once so a blank response retries with identical messages.
                last = request.messages[-1]
                if last.get('role') == 'user' and isinstance(last.get('content'), str):
                    reminder = '\n\n[输出格式] 请从 {"reply": 开始，按系统示例补全所有字段并闭合 JSON 对象。'
                    messages = (*request.messages[:-1], dict(last, content=last['content'] + reminder))
                    if 'budget' not in ctx.config.values or message_cost(messages) + cost <= limit:
                        request = replace(request, messages=messages)
            try:
                try:
                    return await self._attempt(request, packet, ctx, endpoint, timeout, role, purpose, requires_multimodal)
                except ProviderError as exc:
                    if exc.category != 'empty' or request.params.get('response_format', {}).get('type') != 'json_object':
                        raise
                    if not shared_reply:
                        params = plain(request.params)
                        params.pop('response_format')
                        request = replace(request, params=params)
                    ctx.trace.append({'event':'llm.json_empty_fallback', 'provider':endpoint['id'],
                                      'keep_json':shared_reply})
                    event('JSON 模式空白回复，保留结构化格式重试一次' if shared_reply else 'JSON 模式空白回复，兼容重试一次', level=logging.WARNING,
                          turn=ctx.turn_id, provider=endpoint['id'])
                    return await self._attempt(request, packet, ctx, endpoint, timeout, role, purpose, requires_multimodal)
            except (ProviderError, TimeoutError) as exc:
                category = exc.category if isinstance(exc, ProviderError) else 'timeout'
                if category == 'timeout':
                    self.blacklist[endpoint['id']] = time.monotonic() + config.get('blacklist_seconds', 300)
                ctx.trace.append({'event': 'llm.retry', 'provider': endpoint['id'], 'category': category})
        raise ProviderError('providers_exhausted', False)
