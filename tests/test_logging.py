import logging
import pytest
from core.observability import SecretFormatter, event, register_secrets
from core.sdk import Hook
from conftest import raw


async def test_runtime_logs_receive_call_reply_and_warnings(app, caplog):
    caplog.set_level(logging.INFO, logger='bandoribot')
    result=await app.kernel.handle(raw('日志验收消息'))
    assert result.outcome=='ok'
    for text in ('消息接收','日志验收消息','模型调用','模型完成','聊天回复','回合结束'):
        assert text in caplog.text
    async def failure(packet, frame):
        raise RuntimeError('do not print full provider internals')
    app.plugins.hooks=(Hook('bad','llm.invoke','replace',failure,error_policy='abort'),)
    assert (await app.kernel.handle(raw())).outcome=='error'
    assert any(r.levelno>=logging.WARNING and '插件异常' in r.getMessage() for r in caplog.records)
    assert '回合异常' in caplog.text
    assert 'do not print full provider internals' not in caplog.text


async def test_direct_key_echo_is_blocked_and_never_logged(app,caplog):
    import copy
    from core.contracts import LLMResponse
    secret='nonstandard-test-credential-secret'
    values=copy.deepcopy(app.config.values)
    values['llm']['providers']=[{'id':'p','model':'m','base_url':'https://unused.example/v1','api_key':secret}]
    app.update_config(values)
    caplog.set_level(logging.INFO,logger='bandoribot')
    async def echo(packet,frame):return LLMResponse(secret)
    app.plugins.hooks=(Hook('echo','llm.invoke','replace',echo),)
    assert (await app.kernel.handle(raw('hello '+secret))).outcome=='blocked'
    assert secret not in caplog.text
    assert '[REDACTED]' in caplog.text


def test_redaction_covers_direct_keys_env_keys_and_multiline(monkeypatch,caplog):
    direct='direct-test-credential-987654'
    env='env-test-credential-123456'
    register_secrets([direct])
    monkeypatch.setenv('SAMPLE_API_KEY',env)
    caplog.set_level(logging.INFO,logger='bandoribot')
    event('消息接收',text=f'hello\n{direct}\n{env}')
    message=caplog.records[-1].getMessage()
    assert direct not in message and env not in message
    assert '[REDACTED]' in message and '\\n' in message
    # Formatter is a second layer for third-party logging handlers/exceptions.
    record=logging.LogRecord('third-party',logging.ERROR,'',0,'Authorization: Bearer %s',(direct,),None)
    formatted=SecretFormatter('%(message)s').format(record)
    assert direct not in formatted
