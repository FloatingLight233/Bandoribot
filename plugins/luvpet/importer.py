"""LuvPet-compatible package import and standalone costume export."""
import json
import re
import uuid
from pathlib import Path
from .vendor import viewer_package, role_package, viewer_workbench

ALLOWED = re.compile(r'(?:.*[\s_#-])?(?:motion|action|expression|exp)(?:[\s_#-].*)?', re.I)

def parse(data):
    source = Path(data.get('source_path', '')).expanduser().resolve()
    destination = Path(__file__).resolve().parents[2] / 'data/luvpet/unpacked' / uuid.uuid4().hex
    destination.mkdir(parents=True)
    if source.suffix.lower() == '.json':
        entry = viewer_package.json_preview(source, destination)
    elif source.suffix.lower() == '.wpk':
        entry, _ = viewer_package.wpk_preview(source, destination)
    elif source.suffix.lower() == '.lpk':
        workshop = data.get('workshop_config', '').strip()
        workshop = json.loads(Path(workshop).read_text(encoding='utf-8-sig')) if workshop else None
        entry, _ = viewer_package.lpk_preview(source, destination, workshop)
    else:
        raise ValueError('请选择 LPK、WPK 或模型 JSON')
    _, _, catalog, _, _ = role_package.inspect_plain_model(entry)
    descriptor = json.loads((destination/'viewer.json').read_text('utf-8'))
    viewer_workbench.catalog_controls(descriptor, catalog, destination)
    costumes = {}
    for costume in catalog['costumes']:
        key = costume.get('viewerActor', costume.get('viewerKey', descriptor['initial']))
        record = descriptor['models'][key]
        if record['model'].get('type') == 9:
            raise ValueError('当前插件仅支持 Live2D 模型')
        modern = record['modern']
        refs = dict(record['model'])
        motions = {}
        for group, rows in record['groups'].items():
            if not ALLOWED.fullmatch(group):
                continue
            items = []
            for row in rows:
                file = viewer_workbench.field(row, 'File')
                if file not in record['resources']:
                    continue
                label = str(viewer_workbench.field(row, 'Name') or Path(file).name)
                items.append({('File' if modern else 'file'): record['resources'][file],
                              ('Name' if modern else 'name'): label})
            if items:
                motions[group] = items
        expressions = []
        for row in record['expressions']:
            file = viewer_workbench.field(row, 'File')
            if file not in record['resources']:
                continue
            resource = record['resources'][file]
            if viewer_workbench.expression_type(destination/resource) != ('.exp3.json' if modern else '.exp.json'):
                continue
            expressions.append({('Name' if modern else 'name'): viewer_workbench.field(row, 'Name') or file,
                                ('File' if modern else 'file'): resource})
        refs['Motions' if modern else 'motions'] = motions
        refs['Expressions' if modern else 'expressions'] = expressions
        model = {'Version':3, 'FileReferences':refs} if modern else refs
        output = destination / f"costume-{costume['id']}.model{3 if modern else ''}.json"
        output.write_text(json.dumps(model, ensure_ascii=False), 'utf-8')
        costumes[str(costume['id'])] = {'name':costume['name'], 'model_path':str(output), 'mappings':{'default':{}}, 'resource_meanings':''}
    if not costumes:
        raise ValueError('未识别到可加载服装')
    return {'directory':str(destination), 'costumes':costumes}
