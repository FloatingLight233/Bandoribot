"""Optional S6 renderer. Native prompt, Agent and downstream hooks remain available."""
import asyncio
from dataclasses import replace
import json
import re
from core.contracts import AcceptedOutput, LLMResponse
from core.sdk import ReplyInput
from core.services.llm import ProviderError
from core.services.reply_enrichment import enrich


def public_answer(response):
    text = response.text.strip()
    if text.startswith(('{', '[', '```')):
        try:
            text = json.loads(text)['reply']
        except (ValueError, KeyError, TypeError):
            return ''
    return text if isinstance(text, str) else ''


async def generate_reply(stages, packet, ctx, safety):
    state = ctx.state
    caps = state['capabilities']
    generator = caps['llm:reply_generator']()
    owner = generator.endpoint['id']
    command = state.get('command_executed')
    source = state.get('source', 'user')
    if source == 'scheduled' or (state.get('command') is not None and not command):
        return await stages.default_generate(packet, ctx)
    if source == 'proactive' and not getattr(generator, 'proactive', False):
        return await stages.default_generate(packet, ctx)

    async def original():
        if command:
            return LLMResponse(state['command_reply_fallback'], model='command')
        if 'prepared_reply' in state:
            return state['prepared_reply']
        response = await stages.default_generate(packet, ctx)
        if state.get('tool_messages'):
            state['prepared_reply'] = response
        return response

    state.pop('reply_emotion', None)
    snapshot = state['reply_context']
    message = state['message']
    current = state.get('media_text', message.text)
    if command:
        current = state['command_reply_fallback']
        snapshot = replace(snapshot, history=(), blocks=())
    history = tuple(m for m in snapshot.history if m.id != message.id and m.turn_id != ctx.turn_id
                    and m.source in ('user','assistant') and not m.tool_calls)
    speaker = message.metadata.get('speaker_name')
    request = ReplyInput(ctx.persona.id, ctx.persona.name, ctx.conversation.conversation_type,
                         str(speaker or '用户'), current, replace(snapshot, history=history), safety,
                         '' if command else state.get('subject_block', ''), current if command else '')
    try:
        route = generator.route(request)
    except Exception as exc:
        ctx.trace.append({'event':'reply.route_error', 'error':type(exc).__name__})
        route = 'core'
    ctx.trace.append({'event':'reply.route', 'owner':owner, 'route':route})
    if route not in ('speech', 'verbatim', 'tools'):
        return await stages.default_generate(packet, ctx) if command else await original()
    if command and (route == 'verbatim' or not state.get('express_command')):
        return await original()
    if source == 'proactive' or route == 'tools':
        prepared = await original()
        reference = public_answer(prepared)
        # Write operations, denials, exact identifiers and long results keep the Agent's answer.
        if (not reference or reference == 'NO_SPEAK' or len(reference) > 240
                or state.get('require_exact_tool_reply') or state.get('output_attachments')
                or re.search(r'https?://|```|\d{6,}', reference)
                or (route == 'tools' and not state.get('tool_messages') and source == 'user'
                    and getattr(generator, 'tool_policy', '') != 'always')):
            return prepared
        request = replace(request, reference=reference)

    try:
        local = generator.render(request)
        if safety not in local.system or not local.messages or local.messages[0]['content'] != local.system:
            raise ValueError('Required safety policy missing')
        async with generator.slots:
            for attempt in range(generator.retries + 1):
                if not state['is_current']():
                    raise asyncio.CancelledError()
                try:
                    response = await stages.router.generate_at(local, ctx, generator.endpoint)
                    if response.tool_calls or response.finish_reason == 'length':
                        raise ValueError('Incomplete reply')
                    text = generator.parse(response.text)
                    checked = stages.safety.apply(AcceptedOutput(text), ctx)
                    if checked.outcome != 'ok' or checked.text != text:
                        raise ValueError('Rejected response')
                    if request.reference:
                        numbers = r'-?\d+(?:\.\d+)?'
                        if sorted(re.findall(numbers, request.reference)) != sorted(re.findall(numbers, text)):
                            raise ValueError('Changed numerical fact')
                    break
                except (ValueError, ProviderError) as exc:
                    if attempt == generator.retries or (isinstance(exc, ProviderError) and exc.category != 'empty'):
                        raise
                    ctx.trace.append({'event':'reply.retry'})
    except Exception as exc:
        ctx.trace.append({'event':'reply.fallback', 'error':getattr(exc, 'category', type(exc).__name__)})
        return await original()
    values = await enrich(stages, ctx, request, text, generator)
    if ctx.turn_id in caps['core:reply']().fields:
        text = json.dumps({**values, 'reply': text}, ensure_ascii=False)
    return replace(response, text=text)
