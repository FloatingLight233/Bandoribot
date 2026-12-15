from datetime import datetime, timezone
import pytest
from core.contracts import PublicError, RawInput, plain
from test_v2 import app


@pytest.mark.parametrize('zone,expected',[
    ('Asia/Shanghai','2026-12-14T08:30:00+08:00'),
    ('Asia/Tokyo','2026-12-14T09:30:00+09:00'),
    ('America/New_York','2026-12-13T19:30:00-05:00'),
    ('UTC','2026-12-14T00:30:00+00:00'),
])
async def test_configured_timezone_reaches_actual_main_model_system(app,monkeypatch,zone,expected):
    class Clock:
        @classmethod
        def now(cls,tz):
            return datetime(2026,12,14,0,30,tzinfo=timezone.utc).astimezone(tz)
    monkeypatch.setattr('core.stages.datetime',Clock)
    values=plain(app.config.values)
    values['timezone']=zone
    values['tools']['enabled']=False
    app.update_config(values)
    result=await app.kernel.handle(RawInput('web','tz','private','room','alice','现在几点？'))
    assert result.outcome=='ok'
    wire=app.kernel.live_prompts[result.turn_id]['messages']
    assert '当前本地时间：'+expected+'；时区：'+zone in wire[0]['content']
    assert '当前时间 UTC' not in wire[0]['content']
    assert expected not in wire[-1]['content']


def test_default_and_invalid_timezone_validation(app):
    assert app.config.values['timezone']=='Asia/Shanghai'
    values=plain(app.config.values)
    values['timezone']='Invalid/Timezone'
    with pytest.raises(PublicError,match='对话时区无效'):app.update_config(values)
    assert app.config.values['timezone']=='Asia/Shanghai'
