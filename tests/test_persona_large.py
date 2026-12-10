from core.services.persona import PersonaRegistry


def make_persona(root, name, content):
    folder=root/name
    folder.mkdir(parents=True)
    (folder/'persona.yaml').write_text(f'id: {name}\nname: {name}\nversion: 1\naliases: []\n',encoding='utf-8')
    (folder/'A_test.md').write_bytes(content.encode('utf-8'))
    (folder/'soul.md').write_bytes(b'soul\r\n')
    return folder


def test_large_persona_load_and_save_preserve_exact_content(tmp_path):
    content='长人设原文\r\n'*2400
    folder=make_persona(tmp_path,'large',content)
    make_persona(tmp_path,'small','small')
    registry=PersonaRegistry(tmp_path)
    assert registry.resolve('large').text==content+'soul\r\n'
    assert registry.resolve('small').text=='smallsoul\r\n'
    assert registry.details('large')['max_persona_chars'] is None
    before=(folder/'A_test.md').read_bytes()
    registry.save('large',trigger_names=['长人格'])
    assert (folder/'A_test.md').read_bytes()==before
    edited=content+'新增原文\n'
    registry.save('large',files={'A_test.md':edited})
    assert registry.resolve('large').text==edited+'soul\r\n'


def test_personas_in_workspace_load_without_modifying_files():
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]/'personas'
    before={path:path.read_bytes() for path in root.glob('*/*.md')}
    registry=PersonaRegistry(root)
    assert registry.resolve('shizuku').text
    assert all(path.read_bytes()==value for path,value in before.items())


def test_user_profile_is_not_a_persona_file(tmp_path):
    import pytest
    make_persona(tmp_path,'large','a'*12001)
    registry=PersonaRegistry(tmp_path)
    with pytest.raises(ValueError):
        registry.save('large',files={'user.md':'u'*5000})
    assert not (tmp_path/'large'/'user.md').exists()
    info=next(row for row in registry.listing() if row['id']=='large')
    assert info['over_recommended'] and info['persona_chars']==12007


def test_create_import_and_duplicate_are_safe(tmp_path):
    import pytest
    registry=PersonaRegistry(tmp_path)
    text='\ufeff导入原文\r\n'*2000
    detail=registry.create('新角色',{'设定.md':text,'soul.md':'soul\r\n'},['触发','新角色'],pid='new_character')
    assert detail['over_recommended']
    assert registry.resolve('new_character').text==text+'soul\r\n'
    assert registry.resolve('new_character').trigger_names==('触发','新角色')
    with pytest.raises(ValueError):registry.create('重复',{'a.md':'x'},pid='new_character')
    with pytest.raises(ValueError):registry.create('其他',{'../escape.md':'x'})
    assert (tmp_path/'new_character/A_设定.md').read_bytes()==text.encode('utf-8')
    assert not list(tmp_path.glob('.persona-*'))
