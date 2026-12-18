from dataclasses import replace
from aiohttp.test_utils import TestClient, TestServer
from core.contracts import PersonaUnit, RawInput, plain
from core.http import create_app
from test_v2 import app


def units():
    return (PersonaUnit('identity','baseline','You are Hoka.'),
            PersonaUnit('personality','trait','Be thoughtful.'),
            PersonaUnit('voice','speech','Speak softly and use short sentences.'),
            PersonaUnit('values','value','Be honest.'),
            PersonaUnit('limits','boundary','Respect boundaries.'),
            PersonaUnit('astronomy','resident','Studies astronomy.'),
            PersonaUnit('event','event','Visited an observatory years ago.'))


def test_greeting_keeps_voice_and_personality_without_keyword_match(app):
    persona = replace(app.personas.resolve('hoka'),persona_mode='unitized',units=units())
    render = app.personas.render(persona,query='你好',scene='private',read_mode='on_demand')
    assert set(render.unit_ids) == {'identity','personality','voice','values','limits'}
    assert ('astronomy','match.below_threshold') in render.filtered
    assert 'Speak softly' in render.text
    all_units = app.personas.render(persona,query='你好',read_mode='all')
    assert len(all_units.unit_ids) == 7


def test_always_read_does_not_bypass_visibility_or_expiry(app):
    persona = replace(app.personas.resolve('hoka'),persona_mode='unitized',units=(units()[0],
        PersonaUnit('private_voice','speech','hidden',known_by=('owner',)),
        PersonaUnit('expired_voice','speech','expired',valid_to=1),
        PersonaUnit('group_voice','speech','group only',scope='scene:group')))
    render = app.personas.render(persona,query='你好',scene='private',read_mode='on_demand')
    assert render.unit_ids == ('identity',)
    assert dict(render.filtered) == {'private_voice':'known_by','expired_voice':'expired','group_voice':'scope'}


async def test_read_mode_setting_and_preview_match_actual_greeting_prompt(app):
    async with TestClient(TestServer(create_app(app))) as client:
        response = await client.get('/api/v1/config')
        values = (await response.json())['values']
        values['persona']['read_mode'] = 'on_demand'
        assert (await client.put('/api/v1/config',json=values)).status == 200
        response = await client.put('/api/v1/personas/hoka',json={'persona_mode':'unitized','units':plain(units())})
        assert response.status == 200
        assert (await response.json())['read_mode'] == 'on_demand'
        response = await client.post('/api/v1/personas/hoka/preview',json={'query':'你好'})
        assert response.status == 200
        assert 'voice' in (await response.json())['render']['unit_ids']
        response = await client.post('/api/v1/personas/hoka/preview',json={'query':'你好','read_mode':'all'})
        assert len((await response.json())['render']['unit_ids']) == 7
        result = await app.kernel.handle(RawInput('web','greeting','private','r','alice','你好'))
        assert result.outcome == 'ok'
        system = app.kernel.live_prompts[result.turn_id]['messages'][0]['content']
        assert 'Speak softly' in system and 'astronomy' not in system


def test_persona_modes_keep_independent_content(app):
    registry = app.personas
    registry.create('Mode test', None, pid='mode-test', units=[{'type':'baseline','text':'Unit identity'}])
    files = {'A_persona.md':'Markdown identity', 'soul.md':' + voice'}
    registry.save('mode-test', files=files, persona_mode='legacy')
    assert registry.resolve('mode-test').text == 'Markdown identity + voice'
    registry.save('mode-test', persona_mode='unitized')
    assert 'Unit identity' in registry.resolve('mode-test').text
    registry.save('mode-test', persona_mode='legacy')
    assert registry.resolve('mode-test').text == 'Markdown identity + voice'
