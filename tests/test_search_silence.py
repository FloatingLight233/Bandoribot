import json
import time

import pytest

from core.contracts import LLMResponse, RawInput, TrustedInvocation
from core.services.native_search import explicit_query, research_question
from test_v2 import app
from test_tasks import context, create, drain, plan

QUESTION = 'bilibili UP主「洛卡sus」是否已发布 millsage 动画 #10'
INSTRUCTION = ('联网搜索' + QUESTION + '。若已上线，用和泉朋花的口吻在本群简短发一下视频链接；'
               '若尚未上线，不要发言（输出 NO_SPEAK）。不要虚构链接。')


@pytest.mark.parametrize('source', ['user', 'scheduled', 'proactive'])
@pytest.mark.parametrize('structured', [False, True])
async def test_all_sources_suppress_marker(app, source, structured):
    calls = []
    async def generate(packet, ctx, **kwargs):
        calls.append(ctx.turn_id)
        if structured:
            protocol = app.plugins.capabilities['core:reply']()
            protocol.request_field(ctx.turn_id, 'poke', 'poke', example=False)
            return LLMResponse('{"reply":" NO_SPEAK ","poke":true}')
        return LLMResponse('  NO_SPEAK  ')
    app.agent.router.generate = generate
    raw = RawInput('web', 'silent', 'private', 'r', 'alice', 'hello', source=source)
    result = await app.kernel.handle(raw, invocation=TrustedInvocation(source=source))
    assert result.outcome == 'empty', result
    assert calls == [result.turn_id]
    assert not result.committed.receipts
    assert result.committed.accepted.text == ''
    assert 'NO_SPEAK' in result.committed.accepted.notes
    assert not app.plugins.capabilities['core:reply']().result(result.turn_id)


@pytest.mark.parametrize('published', [False, True])
async def test_scheduled_research(app, published):
    cfg = app.config.values
    cfg['llm']['providers'] = [dict(id='ds',model='deepseek-flash',base_url='https://api.deepseek.com',native_search=True)]
    requests = []
    async def generate(request, endpoint, timeout):
        requests.append(request)
        if len(requests)==1:
            report = '已核实第10集 https://example.invalid/10' if published else 'NO_SPEAK'
            return LLMResponse(report,raw_payload={'choices':[{'message':{'server_tool_calls':[
                {'calls':[{'type':'deepseek_web_search','status':'completed'}]}]}}]})
        return LLMResponse('第10集出来啦 https://example.invalid/10' if published else '{"reply":"NO_SPEAK"}')
    app.agent.router.real.generate = generate
    ctx = context(app)
    create(app,ctx,plan(time.time(),actions=[{'kind':'reply','instruction':INSTRUCTION}]))
    await app.tasks.tick()
    await drain(app)
    search, main = requests
    assert search.messages[-1]['content'] == QUESTION
    assert 'NO_SPEAK' not in str(search.messages)
    assert INSTRUCTION in main.messages[-1]['content']
    row = app.store.db.execute('SELECT state,result FROM task_actions').fetchone()
    action = json.loads(row['result'])
    if published:
        assert '已核实第10集' in main.messages[-1]['content']
        assert row['state']=='success' and len(action['receipts']) == 1
        assert action['value'] == '第10集出来啦 https://example.invalid/10'
    else:
        assert '检索端未提供有效事实结论' in main.messages[-1]['content']
        assert row['state']=='skipped' and action['reason']=='no_speak' and not action['receipts']


def test_query_boundaries():
    assert explicit_query(INSTRUCTION) == QUESTION
    assert research_question(QUESTION+'，核实后把链接发给用户') == QUESTION
    assert explicit_query('搜一下 example.com 的更新。版本号是多少？') == 'example.com 的更新。版本号是多少？'


async def test_mention_is_not_silence(app):
    async def generate(*args, **kwargs):
        return LLMResponse('你说的 NO_SPEAK 是静默标记。')
    app.agent.router.generate = generate
    result = await app.kernel.handle(RawInput('web','mention','private','r','alice','解释一下'))
    assert result.outcome == 'ok' and result.committed.receipts
