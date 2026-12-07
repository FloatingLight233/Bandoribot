import importlib.util
import json
from pathlib import Path
from zipfile import ZipFile
import pytest

spec=importlib.util.spec_from_file_location('unpack_lpk',Path(__file__).parents[1]/'unpack_lpk.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

@pytest.mark.parametrize('kind',['STD2_0','STM_1_0'])
def test_decode_and_rewrite_all_references(tmp_path,kind):
    source=tmp_path/'123.lpk';out=tmp_path/'decoded'
    (tmp_path/'config.json').write_text(json.dumps({'fileId':'123','metaData':'tag'}))
    metadata={'type':kind,'id':'456','encrypt':'true','list':[{'costume':[{'path':'root.bin3'}]}]}
    model={'Version':3,'FileReferences':{'Moc':'mesh.bin3','Textures':['tex.bin3'],
        'Motions':{'tap':[{'Name':'wave','File':'wave.bin3','Command':'set_exp smile.bin3; add_submodel child.bin3 1'}]},
        'Expressions':[{'Name':'smile','File':'smile.bin3'}]}}
    resources={'root.bin3':json.dumps(model).encode(),'mesh.bin3':b'MOC3data',
               'tex.bin3':b'\x89PNG\r\n\x1a\ndata','wave.bin3':b'{"Curves":[]}',
               'smile.bin3':b'{"Parameters":[]}', 'child.bin3':json.dumps(model).encode()}
    with ZipFile(source,'w') as archive:
        archive.writestr(m.META,json.dumps(metadata))
        for name,data in resources.items():
            seed='456'+name if kind=='STD2_0' else '456123'+name+'tag'
            archive.writestr(name,m.decode(data,m.mask(seed)))
    report=m.unpack(source,out)
    assert report['entries']==['root.bin3.model3.json']
    decoded=json.loads((out/report['entries'][0]).read_text())
    refs=decoded['FileReferences']
    assert (out/refs['Moc']).read_bytes()==b'MOC3data'
    assert refs['Motions']['tap'][0]['Command']=='set_exp smile.bin3.exp3.json; add_submodel child.bin3.model3.json 1'
    assert source.exists()
    with pytest.raises(ValueError,match='already exists'):m.unpack(source,out)

@pytest.mark.parametrize('name',['../escape','/absolute','C:/escape','foo/../../escape','CON.txt','a:b','folder/file.'])
def test_rejects_unsafe_names(name):
    with pytest.raises(ValueError):m.safe_name(name)

def test_duplicate_archive_is_rejected_before_output(tmp_path):
    source=tmp_path/'bad.lpk'
    with ZipFile(source,'w') as archive:
        archive.writestr('Asset',b'a');archive.writestr('asset',b'b')
    with pytest.raises(ValueError,match='Duplicate'):m.unpack(source,tmp_path/'out')
    assert not (tmp_path/'out').exists()

def test_native_root_keeps_direct_resources(tmp_path):
    root = {'Version':3,'FileReferences':{'Moc':'mesh.moc3','Textures':['t.png'],
            'Motions':{'tap':[{'Name':'wave','File':'wave.motion3.json'}]},
            'Expressions':[{'Name':'smile','File':'smile.exp3.json'}]}}
    path=tmp_path/'root.model3.json';path.write_text(json.dumps(root))
    summary=m.build_forwarding(tmp_path,[path.name])
    assert summary[0]['mode']=='native'
    assert json.loads(path.read_text())==root
    assert not (tmp_path/(path.name+'.bandori.json')).exists()


def test_child_forwarding_and_expression_dispatch(tmp_path):
    root={'Version':3,'FileReferences':{'Moc':'root.moc3','Textures':['t.png'],
          'Motions':{'Start':[{'Name':'boot','Command':'add_submodel child.model3.json 1'}]}}}
    child={'Version':3,'Options':{'Id':'costume_001'},'FileReferences':{
        'Moc':'child.moc3','Textures':['t.png'],'Motions':{'body':[{'Name':'wave','File':'wave.motion3.json'}]},
        'Expressions':[{'Name':'smile','File':'smile.exp3.json'}]}}
    (tmp_path/'root.model3.json').write_text(json.dumps(root))
    (tmp_path/'child.model3.json').write_text(json.dumps(child))
    summary=m.build_forwarding(tmp_path,['root.model3.json'])
    assert summary[0]['mode']=='forwarding'
    root=json.loads((tmp_path/'root.model3.json').read_text())
    child=json.loads((tmp_path/'child.model3.json').read_text())
    routes=json.loads((tmp_path/'root.model3.json.bandori.json').read_text())
    motion=routes['motions']['costume_001/body:wave']['mtn']
    group,name=motion.split(':')
    assert root['FileReferences']['Motions'][group][0]['Command']=='start_mtn costume_001 body:wave'
    expression=routes['expressions']['costume_001/smile']['mtn'];group,name=expression.split(':')
    command=root['FileReferences']['Motions'][group][0]['Command']
    helper=command.split()[-1].split(':')[0]
    assert child['FileReferences']['Motions'][helper][0]['Command']=='clear_exp; set_exp smile.exp3.json'
    spec=importlib.util.spec_from_file_location('catalog_forwarding',Path(__file__).parents[1]/'plugin.py')
    plugin=importlib.util.module_from_spec(spec);spec.loader.exec_module(plugin)
    catalog=plugin.catalog(tmp_path/'root.model3.json')
    assert catalog['motions']['costume_001/body:wave']['mtn']==motion
    msg,data=plugin.expression_message(catalog['expressions']['costume_001/smile'],2)
    assert msg==13200 and data['id']==2 and data['mtn']==expression
    narrowed=plugin.catalog(tmp_path/'child.model3.json')
    assert narrowed['entry_path']==str(tmp_path/'root.model3.json')
    assert 'body:wave' not in narrowed['motions']
    assert narrowed['motions']['costume_001/body:wave']['mtn']==motion


def test_legacy_child_missing_id_and_unrelated_models(tmp_path):
    root={'model':'m.moc','textures':['t.png'],'motions':{'start':[{'name':'boot','command':'add_submodel child.model.json 1'}]}}
    child={'model':'m.moc','textures':['t.png'],'motions':{'tap':[{'file':'a.mtn'}]},'expressions':[{'name':'sad','file':'sad.exp.json'}]}
    for name,data in [('root.model.json',root),('child.model.json',child),('unrelated.model.json',child)]:
        (tmp_path/name).write_text(json.dumps(data))
    summary=m.build_forwarding(tmp_path,['root.model.json'])
    assert summary[0]['child_models']==1
    child=json.loads((tmp_path/'child.model.json').read_text())
    assert child['id'].startswith('bandori_child_')
    assert child['motions']['tap'][0]['name']=='bandori_event_0'
    assert 'id' not in json.loads((tmp_path/'unrelated.model.json').read_text())
