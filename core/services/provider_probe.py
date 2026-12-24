"""OpenAI-compatible streaming diagnostics with actual usage reporting."""
import asyncio
import json
import os
import time

import httpx

from core.observability import register_secrets
from core.services.llm import ProviderError, thinking_params


ERRORS = {
    'missing_key': '未配置 API Key，或指定的环境变量为空。',
    'timeout': '测试超时，请检查网络或增加模型超时。',
    'network': '连接失败，请检查 Base URL 和网络。',
    'invalid_response': '提供商未返回有效的流式响应。',
    'empty': '提供商未生成有效文本。',
    'incomplete': '流式响应意外中断，请重试。',
}

HTTP_HINTS = {
    '401': '，请检查 API Key 是否正确、是否已过期。',
    '403': '，API Key 无权访问该模型或接口。',
    '404': '，请检查 Base URL 与模型名称。',
    '429': '，请求频率受限或账户额度不足。',
}


def _error(category):
    if category in ERRORS:
        return ERRORS[category]
    if category.startswith('http_'):
        code = category[5:]
        hint = HTTP_HINTS.get(code, '，请检查 Base URL、模型名称与账户状态。' if code.startswith('5')
                              else '，请检查 Base URL、模型名称与密钥权限。')
        return '提供商返回 HTTP ' + code + hint
    return '提供商请求失败，请检查 Base URL、模型名称、密钥与网络。'


async def probe_provider(endpoint, timeout, *, report=None):
    """One bounded generation; never route to another provider or estimate tokens."""
    key = endpoint.get('api_key') or os.environ.get(endpoint.get('key_env', ''))
    if key:
        register_secrets([key])
    try:
        async with asyncio.timeout(timeout):
            return await _stream(endpoint, key, timeout, report=report)
    except (TimeoutError, httpx.TimeoutException):
        category = 'timeout'
    except httpx.TransportError:
        category = 'network'
    except ProviderError as exc:
        category = exc.category
    except (ValueError, KeyError, IndexError, TypeError, UnicodeError):
        category = 'invalid_response'
    return {'ok': False, 'category': category, 'error': _error(category)}


async def _stream(endpoint, key, timeout, *, report=None):
    payload = {'model': endpoint['model'], 'stream': True, 'max_tokens': 256,
               'stream_options': {'include_usage': True},
               'messages': [{'role': 'user', 'content': '请写一段约200字的短文，介绍晴天散步时看到的景色。直接输出正文。'}]}
    payload.update(thinking_params(endpoint))
    started = time.perf_counter()
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        # Some compatible endpoints reject stream_options; retry only this option once.
        for attempt in range(2):
            reported_usage = {}
            status = 'error'
            headers = {'Authorization': 'Bearer ' + key} if key else {}
            try:
                async with client.stream('POST', endpoint['base_url'].rstrip('/') + '/chat/completions',
                                         headers=headers, json=payload) as response:
                    if response.status_code in (400, 422) and attempt == 0:
                        payload.pop('stream_options')
                        continue
                    if response.status_code >= 300:
                        raise ProviderError('http_' + str(response.status_code), False)
                    if 'text/event-stream' not in response.headers.get('content-type', '').lower():
                        raise ProviderError('invalid_response', False)
                    first = last = None
                    tokens = None
                    finished = False
                    size = 0
                    async for line in response.aiter_lines():
                        size += len(line)
                        if size > 2 * 1024 * 1024:
                            raise ProviderError('invalid_response', False)
                        if not line.startswith('data:'):
                            continue
                        raw = line[5:].strip()
                        if raw == '[DONE]':
                            finished = True
                            break
                        if not raw:
                            continue
                        data = json.loads(raw)
                        if data.get('error'):
                            raise ProviderError('invalid_response', False)
                        usage = data.get('usage') or {}
                        reported_usage.update({k: v for k, v in usage.items() if type(v) is int and v >= 0})
                        count = usage.get('completion_tokens')
                        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                            tokens = count
                        for choice in data.get('choices', []):
                            delta = choice.get('delta') or {}
                            pieces = [delta.get(k) for k in ('content', 'reasoning_content', 'reasoning')]
                            if any(isinstance(text, str) and text for text in pieces):
                                last = time.perf_counter()
                                if first is None:
                                    first = last
                            if choice.get('finish_reason') is not None:
                                finished = True
                    ended = time.perf_counter()
                    if first is None:
                        raise ProviderError('empty', False)
                    if not finished:
                        raise ProviderError('incomplete', False)
                    duration = ended - started
                    generation = ended - first
                    # Decode speed excludes queueing and first-token wait; a single chunk falls back to total.
                    basis = generation if generation > 0 else duration
                    status = 'ok'
                    return {'usage': reported_usage, 'ok': True, 'first_token_ms': round((first - started) * 1000, 2),
                            'total_ms': round(duration * 1000, 2),
                            'generation_ms': round(generation * 1000, 2), 'completion_tokens': tokens,
                            'tokens_per_second': round(tokens / basis, 2) if tokens is not None else None,
                            'overall_tokens_per_second': round(tokens / duration, 2) if tokens is not None and duration > 0 else None,
                            'speed_basis': 'completion_tokens / post_first_token_seconds'}
            finally:
                if report:
                    report(reported_usage, status=status)


async def probe_search(endpoint, timeout, *, report=None):
    from datetime import datetime, timezone
    from core.contracts import LLMRequest
    from core.services.llm import OpenAICompatibleProvider
    from core.services.native_search import evidence, native_tools, protocol

    today = datetime.now(timezone.utc).date().isoformat()
    query = f'请实际联网搜索截至 {today} 的 NASA 最新新闻，简述最近一条新闻、发布日期并附原文链接。100 字以内，无法搜索请明确说明。'
    request = LLMRequest(endpoint['model'], ({'role':'user', 'content':query},),
                         tools=native_tools(endpoint), params={'max_tokens':2048})
    started = time.perf_counter()
    result = dict(ok=False, verified=False, protocol=protocol(endpoint), query=query)
    usage = {}
    try:
        async with asyncio.timeout(timeout):
            response = await OpenAICompatibleProvider().generate(request, endpoint, timeout)
        usage = response.usage
        signal, sources = evidence(response.raw_payload)
        result.update(ok=True, verified=bool(signal), evidence=signal,
                      sources=sources, text=response.text[:4000])
    except TimeoutError:
        result.update(error=_error('timeout'))
    except ProviderError as exc:
        result.update(error=_error(exc.category) if exc.category not in ('invalid_response','empty')
                      else '未收到有效搜索正文，请检查搜索协议和模型支持情况。')
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        result.update(error='搜索响应格式异常，请检查所选协议。')
    finally:
        result['elapsed_ms'] = round((time.perf_counter()-started)*1000)
        if report:
            report(usage, status='ok' if result['ok'] else 'error')
    return result
