import asyncio
import os
import time
import httpx
from core.contracts import LLMRequest, LLMResponse, digest, plain
from core.observability import event, register_secrets
import logging


class ProviderError(Exception):
    def __init__(self, category, retryable=True):
        super().__init__(category)
        self.category, self.retryable = category, retryable


class FakeProvider:
    async def generate(self, request, delay=0):
        await asyncio.sleep(delay)
        text = request.messages[-1]['content'].split('\n\n[动态上下文]')[0]
        return LLMResponse('【演示模式】收到你的消息：' + text,
                           usage={'prompt_tokens': sum(len(m['content']) for m in request.messages), 'completion_tokens': len(text)},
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
        if not key:
            raise ProviderError('missing_key', False)
        register_secrets([key])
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
                    headers={'Authorization': 'Bearer ' + key},
                    json={'model': endpoint['model'], 'messages': plain(request.messages), 'stream': False,
                          **({'tools':plain(request.tools)} if request.tools else {}),
                          **plain(request.params)})
            if response.status_code >= 400:
                raise ProviderError('rate_limit' if response.status_code == 429 else 'http_' + str(response.status_code),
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
                      reasoning_chars=len(message.get('reasoning_content') or '') if isinstance(message.get('reasoning_content'),str) else 0,
                      has_refusal=bool(message.get('refusal')), response_format=plain(request.params.get('response_format',{})))
                raise ProviderError('empty')
            usage = {k: v for k, v in (data.get('usage') or {}).items()
                     if isinstance(v, int) and not isinstance(v, bool) and v >= 0}
            return LLMResponse(text, tool_calls=tuple(tool_calls), usage=usage, finish_reason=choice.get('finish_reason', ''),
                               model=endpoint['model'], latency_ms=int((time.monotonic()-start)*1000), raw_ref=digest(data))
        except httpx.TransportError as exc:
            raise ProviderError('timeout' if isinstance(exc, httpx.TimeoutException) else 'network') from None
        except (KeyError, IndexError, TypeError, ValueError):
            raise ProviderError('invalid_response') from None


class ModelRouter:
    def __init__(self, fake=None, real=None):
        self.fake = fake or FakeProvider()
        self.real = real or OpenAICompatibleProvider()

    async def generate(self, packet, ctx, *, tools=()):
        config = ctx.config.values['llm']
        endpoints = config['providers']
        primary = config.get('primary', '')
        # Selected core model first; the remaining providers stay as failover.
        ordered = [e for e in endpoints if e['id'] == primary] + [e for e in endpoints if e['id'] != primary]
        request = LLMRequest(ordered[0]['model'] if ordered else 'fake', packet.messages, tools=tools, params=packet.generation_params, request_id=ctx.turn_id)
        if not ordered:
            event('模型调用', turn=ctx.turn_id, provider='fake', model='fake', mode='演示')
            result = await self.fake.generate(request, config['fake_delay'])
            event('模型完成', turn=ctx.turn_id, model='fake', usage=plain(result.usage))
            return result
        banned = set()
        for attempt in range(config['attempts']):
            eligible = [e for e in ordered if e['id'] not in banned]
            if not eligible:
                break
            endpoint = eligible[attempt % len(eligible)]
            started = time.monotonic()
            event('模型调用', turn=ctx.turn_id, provider=endpoint['id'], model=endpoint['model'],
                  attempt=attempt + 1, timeout=config['timeout'])
            try:
                async with asyncio.timeout(config['timeout']):
                    result = await self.real.generate(request, endpoint, config['timeout'])
                event('模型完成', turn=ctx.turn_id, provider=endpoint['id'], model=endpoint['model'],
                      latency_ms=int((time.monotonic()-started)*1000), usage=plain(result.usage))
                return result
            except (ProviderError, TimeoutError) as exc:
                category = exc.category if isinstance(exc, ProviderError) else 'timeout'
                event('模型调用失败', level=logging.WARNING, turn=ctx.turn_id, provider=endpoint['id'],
                      attempt=attempt+1, category=category)
                ctx.trace.append({'event': 'llm.retry', 'attempt': attempt + 1, 'category': category})
                if isinstance(exc, ProviderError) and not exc.retryable:
                    banned.add(endpoint['id'])
                if attempt + 1 < config['attempts']:
                    await asyncio.sleep(min(.1 * 2**attempt, 1))
        raise ProviderError('providers_exhausted', False)
