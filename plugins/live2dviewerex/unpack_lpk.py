"""Standalone STD2_0 / STM_1_0 LPK unpacker (Python standard library only).
Format handling studied from LuvPet panel/viewer_package.py; no native scripts run.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
from zipfile import ZipFile

META = hashlib.md5(b'config.mlve').hexdigest()
LIMIT = 2 * 1024**3
JSON_LIMIT = 12 * 1024**2


def safe_name(name):
    name = name.replace('\\', '/')
    parts = name.split('/')
    if (not name or name.startswith('/') or any(p in ('', '.', '..') or ':' in p or
        p.endswith((' ', '.')) or re.search(r'[<>"|?*\x00-\x1f]', p) or
        p.split('.')[0].upper() in {'CON','PRN','AUX','NUL', *('COM'+str(i) for i in range(1,10)),
                                  *('LPT'+str(i) for i in range(1,10))} for p in parts)):
        raise ValueError('Unsafe archive path: ' + name)
    return name


def mask(seed):
    state = 0
    for char in seed:
        state = (state * 31 + ord(char)) & 0xffffffff
    result = bytearray()
    for _ in range(1024):
        state = ((214013 * state + 2531011) >> 16) & 65535
        result.append(state & 255)
    return bytes(result)


def decode(data, key):
    if not key:
        return data
    repeated = (key * ((len(data)+1023)//1024))[:len(data)]
    return (int.from_bytes(data, 'little') ^ int.from_bytes(repeated, 'little')).to_bytes(len(data), 'little')


def object_json(data):
    value = json.loads(data.decode('utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('Expected JSON object')
    return value


def resource_kind(data):
    if data.startswith(b'MOC3'): return '.moc3', None
    if data.startswith(b'moc'): return '.moc', None
    if data.startswith(b'\x89PNG\r\n\x1a\n'): return '.png', None
    if data.startswith(b'\xff\xd8\xff'): return '.jpg', None
    if data.startswith(b'RIFF') and data[8:12] == b'WAVE': return '.wav', None
    if data.startswith(b'OggS'): return '.ogg', None
    if data.startswith(b'ID3') or (len(data)>1 and data[0]==255 and data[1]&224==224): return '.mp3', None
    if len(data) <= JSON_LIMIT and data.lstrip(b'\xef\xbb\xbf \r\n\t').startswith(b'{'):
        value = object_json(data)
        if 'FileReferences' in value: suffix = '.model3.json'
        elif isinstance(value.get('model'), str): suffix = '.model.json'
        elif 'Curves' in value: suffix = '.motion3.json'
        elif 'Parameters' in value or value.get('type') == 'Live2D Expression': suffix = '.exp3.json'
        elif 'PhysicsSettings' in value: suffix = '.physics3.json'
        else: suffix = '.json'
        return suffix, value
    if data.lstrip().startswith(b'# Live2D Animator Motion Data'): return '.mtn', None
    return None, None


def build_forwarding(directory, entries):
    """Generate only reachable child routes; leave single-model roots native."""
    directory = Path(directory)
    summaries = []
    generated_helpers = set()
    link_pattern = re.compile(r'(?:^|;)\s*(?:add_submodel|change_model|change_cos)\s+((?:\\ |[^\s;])+)')
    def read(name):
        return object_json((directory / name).read_bytes())
    def parts(document):
        modern = isinstance(document.get('FileReferences'), dict)
        return modern, document['FileReferences'] if modern else document
    def groups(document):
        modern, refs = parts(document)
        return refs.setdefault('Motions' if modern else 'motions', {})
    def prop(document, name):
        return name if parts(document)[0] else name.lower()
    def identifier(document):
        return document.get('Options', {}).get('Id') or document.get('id') or document.get('options', {}).get('id')
    def event(document, name, command):
        return {prop(document,'Name'): name, prop(document,'Command'): command,
                prop(document,'MotionDuration') if parts(document)[0] else 'motion_duration': 1,
                prop(document,'Priority'): 9, prop(document,'Interruptable'): True}
    def escape(value):
        if any(c in value for c in ';\r\n\t'):
            raise ValueError('Unsafe ViewerEX identifier')
        return value.replace(' ', r'\ ')
    for entry in entries:
        entry = safe_name(entry)
        root = read(entry)
        root_groups = groups(root)
        documents = {entry: root}
        pending = [entry]
        while pending:
            owner = pending.pop()
            for rows in groups(documents[owner]).values():
                for row in rows:
                    if not isinstance(row, dict): continue
                    for field in ('Command','PostCommand'):
                        command = row.get(field, row.get('post_command' if field=='PostCommand' else 'command', ''))
                        if not isinstance(command,str): continue
                        for match in link_pattern.finditer(command):
                            name = str(PurePosixPath(owner).parent / match[1].replace(r'\ ', ' '))
                            try: name = safe_name(name)
                            except ValueError: continue
                            path = directory/name
                            if name in documents or not path.is_file(): continue
                            try: child = read(name)
                            except (ValueError,UnicodeError): continue
                            modern, refs = parts(child)
                            if not isinstance(refs.get('Moc' if modern else 'model'),str): continue
                            documents[name] = child; pending.append(name)
        routes = {'motions': {}, 'expressions': {}, 'warnings': []}
        clear_commands = []
        ids = {}
        for name, document in documents.items():
            value = identifier(document)
            if value: ids.setdefault(value, []).append(name)
        for name, child in documents.items():
            if name == entry: continue
            identity = identifier(child)
            if not identity:
                identity = 'bandori_child_' + hashlib.sha256((entry+'|'+name).encode()).hexdigest()[:20]
                if parts(child)[0]: child.setdefault('Options', {})['Id'] = identity
                else: child['id'] = identity
            elif len(ids.get(identity,[])) > 1:
                routes['warnings'].append('Duplicate model ID; skipped child: '+name)
                continue
            child_groups = groups(child)
            token = hashlib.sha256(name.encode()).hexdigest()[:16]
            motion_group = 'BandoriM_' + token + '#9'
            expression_group = 'BandoriE_' + token + '#9'
            helper_group = 'BandoriExp_' + token + '#3'
            if any(k in root_groups for k in (motion_group,expression_group)) or (helper_group in child_groups and name not in generated_helpers):
                raise ValueError('Generated ViewerEX group already exists')
            motion_rows, expression_rows, helpers = [], [], []
            for group, rows in list(child_groups.items()):
                if group.startswith(('BandoriExp_', 'BandoriM_', 'BandoriE_', 'BandoriClear#')): continue
                for index, row in enumerate(rows):
                    if not isinstance(row,dict): continue
                    label = row.get('Name',row.get('name',''))
                    file = row.get('File',row.get('file',''))
                    key = identity+'/'+group+':'+(label or Path(file).stem or str(index))
                    wrapper = 'm_'+str(len(motion_rows))
                    # Unnamed events can be called by file when directly loaded, but
                    # EX start_mtn cannot address their index. Give only those a name.
                    if not label:
                        label = 'bandori_event_'+str(index)
                        row[prop(child,'Name')] = label
                    command = 'start_mtn '+escape(identity)+' '+escape(group+':'+label)
                    motion_rows.append(event(root,wrapper,command))
                    routes['motions'][key] = {'type':0,'mtn':motion_group+':'+wrapper}
            modern, refs = parts(child)
            for index, row in enumerate(refs.get('Expressions' if modern else 'expressions',[])):
                file = row.get('File',row.get('file',''))
                if not file: continue
                label = row.get('Name',row.get('name',str(index)))
                helper = 'e_'+str(index)
                helpers.append(event(child,helper,'clear_exp; set_exp '+escape(file)))
                wrapper = 'e_'+str(len(expression_rows))
                expression_rows.append(event(root,wrapper,'start_mtn '+escape(identity)+' '+helper_group+':'+helper))
                routes['expressions'][identity+'/'+label] = {'type':0,'mtn':expression_group+':'+wrapper}
            helpers.append(event(child,'clear','clear_exp'))
            child_groups[helper_group] = helpers
            generated_helpers.add(name)
            clear_commands.append('start_mtn '+escape(identity)+' '+helper_group+':clear')
            if motion_rows: root_groups[motion_group] = motion_rows
            if expression_rows: root_groups[expression_group] = expression_rows
            (directory/name).write_text(json.dumps(child,ensure_ascii=False,indent=2),encoding='utf-8')
        if clear_commands:
            clear_group = 'BandoriClear#9'
            if clear_group in root_groups: raise ValueError('Generated clear group already exists')
            root_groups[clear_group] = [event(root,'clear','clear_exp; '+ '; '.join(clear_commands))]
            routes['clear_expression_motion'] = clear_group+':clear'
            (directory/entry).write_text(json.dumps(root,ensure_ascii=False,indent=2),encoding='utf-8')
            routes['entry'] = entry
            routes['root_sha256'] = hashlib.sha256((directory/entry).read_bytes()).hexdigest()
            sidecar = directory/(entry+'.bandori.json')
            if sidecar.exists(): raise ValueError('Generated route sidecar already exists')
            sidecar.write_text(json.dumps(routes,ensure_ascii=False,indent=2),encoding='utf-8')
            for name, child in documents.items():
                if name == entry: continue
                identity = identifier(child)
                if not identity: continue
                child_routes = {'kind':'child','entry':entry,'root_sha256':routes['root_sha256'],
                                'motions':{k:v for k,v in routes['motions'].items() if k.startswith(identity+'/')},
                                'expressions':{k:v for k,v in routes['expressions'].items() if k.startswith(identity+'/')},
                                'clear_expression_motion':routes['clear_expression_motion']}
                target = directory/(name+'.bandori.json')
                if not target.exists():
                    target.write_text(json.dumps(child_routes,ensure_ascii=False,indent=2),encoding='utf-8')

        summaries.append({'entry':entry,'mode':'forwarding' if clear_commands else 'native',
                          'child_models':len(documents)-1,'motions':len(routes['motions']),
                          'expressions':len(routes['expressions']),'warnings':routes['warnings']})
    return summaries


def unpack(source, destination, workshop=None):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if destination.exists():
        raise ValueError('Output directory already exists; choose a new directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(source) as archive:
        files = {}
        total = 0
        seen = set()
        for item in archive.infolist():
            name = safe_name(item.filename.rstrip('/'))
            if item.is_dir(): continue
            if name.casefold() in seen or len(files) >= 20000:
                raise ValueError('Duplicate or excessive archive members')
            seen.add(name.casefold()); files[name] = item
            total += item.file_size
            if total > LIMIT: raise ValueError('Archive exceeds 2 GiB decoded size')
        meta_name = META if META in files else 'config.mlve'
        if meta_name not in files or files[meta_name].file_size > JSON_LIMIT:
            raise ValueError('Missing or oversized LPK metadata')
        metadata = object_json(archive.read(files[meta_name]))
        kind = metadata.get('type')
        if kind not in ('STD2_0', 'STM_1_0'): raise ValueError('Unsupported LPK type')
        identity = str(metadata.get('id', ''))
        if not identity or len(identity)>128: raise ValueError('Invalid model ID')
        sidecar = {}
        if kind == 'STM_1_0':
            config_path = Path(workshop) if workshop else source.parent / 'config.json'
            if config_path.stat().st_size > JSON_LIMIT: raise ValueError('Oversized workshop config')
            sidecar = object_json(config_path.read_bytes())
            item_id = str(sidecar.get('fileId') or PurePosixPath(str(sidecar.get('lpkFile',''))).stem)
            tag = sidecar.get('metaData')
            if not item_id.isdecimal() or len(item_id)>24 or not isinstance(tag,str) or not 0<len(tag)<=256:
                raise ValueError('Invalid workshop metadata')
        plain = str(metadata.get('encrypt','true')).lower() == 'false'
        entries = [c['path'] for r in metadata.get('list',[]) for c in r.get('costume',[]) if c.get('path')]
        zero_seed = False
        if plain and kind == 'STM_1_0' and entries:
            raw = archive.read(files[safe_name(entries[0])])
            zero_seed = not raw.lstrip(b'\xef\xbb\xbf \r\n\t').startswith(b'{')
        with tempfile.TemporaryDirectory(prefix='lpk-', dir=destination.parent) as temporary:
            staging = Path(temporary) / 'output'; staging.mkdir()
            renames, documents = {}, {}
            output_names = {'unpack-report.json', 'package-metadata.json'}
            for name, member in files.items():
                if name == meta_name: continue
                seed = identity+name if kind=='STD2_0' else identity+item_id+name+tag
                key = mask('') if zero_seed else (b'' if plain else mask(seed))
                data = decode(archive.read(member), key)
                suffix, document = resource_kind(data)
                target = name + suffix if suffix else name
                safe_name(target)
                if target.casefold() in output_names: raise ValueError('Output filename collision')
                output_names.add(target.casefold()); renames[name] = target
                output = staging / target; output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(data)
                if document is not None: documents[target] = document
            # Replace references in both JSON fields and ViewerEX command strings.
            pattern = re.compile('|'.join(re.escape(n) for n in sorted(renames, key=len, reverse=True))) if renames else None
            def rewrite(value):
                if isinstance(value,str): return pattern.sub(lambda match:renames[match[0]],value) if pattern else value
                if isinstance(value,list): return [rewrite(v) for v in value]
                if isinstance(value,dict): return {k:rewrite(v) for k,v in value.items()}
                return value
            models = []
            for name, document in documents.items():
                document = rewrite(document)
                (staging/name).write_text(json.dumps(document,ensure_ascii=False,indent=2),encoding='utf-8')
                if name.endswith(('.model3.json','.model.json')):
                    refs = document.get('FileReferences', document)
                    motions = refs.get('Motions',refs.get('motions',{}))
                    expressions = refs.get('Expressions',refs.get('expressions',[]))
                    models.append({'file':name,'motions':sum(len(v) for v in motions.values()),'expressions':len(expressions)})
            forwarding = build_forwarding(staging, [renames.get(n,n) for n in entries])
            report = {'forwarding':forwarding, 'source':str(source),'type':kind,'entries':[renames.get(n,n) for n in entries],
                      'models':models,'files':len(renames),'decoded_bytes':total,'renames':renames}
            (staging/'unpack-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            (staging/'package-metadata.json').write_text(json.dumps(rewrite(metadata),ensure_ascii=False,indent=2),encoding='utf-8')
            os.rename(staging,destination)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('destination',type=Path)
    parser.add_argument('--workshop-config',type=Path)
    args=parser.parse_args()
    result=unpack(args.source,args.destination,args.workshop_config)
    print(json.dumps({k:result[k] for k in ('type','files','entries','models')},ensure_ascii=False,indent=2))

if __name__=='__main__': main()
