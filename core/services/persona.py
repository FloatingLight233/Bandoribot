from pathlib import Path
import os
import re
import shutil
import tempfile
import uuid
import yaml
from core.contracts import PersonaText

# A/soul are immutable prompt content, not a startup-size gate. The active turn's
# configured prompt budget is enforced by S5; unused large personas must still load.
MAX_PERSONA_CHARS = None
MAX_USER_CHARS = 2000
RECOMMENDED_PERSONA_CHARS = 12000
MAX_TRIGGER_NAMES = 20
MAX_TRIGGER_NAME_CHARS = 64


def _atomic_write(path, data):
    target = Path(path)
    temporary = target.with_name(target.name + '.tmp')
    temporary.write_bytes(data)
    os.replace(temporary, target)


class PersonaRegistry:
    def __init__(self, root):
        self.root = Path(root)
        self.reload()

    def reload(self):
        personas, aliases, folders, metas = {}, {}, {}, {}
        for path in sorted(self.root.glob('*/persona.yaml')):
            meta = yaml.safe_load(path.read_text('utf-8'))
            if (not isinstance(meta, dict) or not isinstance(meta.get('id'), str) or not meta['id']
                    or not isinstance(meta.get('name'), str) or not meta['name'] or meta.get('version') is None):
                raise ValueError('人格元数据格式无效')
            folder = path.parent

            def read(name):
                target = (folder / name).resolve()
                if not target.is_relative_to(folder.resolve()):
                    raise ValueError('人格路径越界')
                # read_bytes preserves CRLF and trailing whitespace exactly.
                return target.read_bytes().decode('utf-8')

            raw_aliases = meta.get('aliases') or []
            if not isinstance(raw_aliases, list) or any(not isinstance(item, str) for item in raw_aliases):
                raise ValueError('人格别名格式无效')
            files = sorted(folder.glob('A_*.md'))
            if not files:
                raise ValueError('人格缺少 A_*.md')
            text = ''.join(read(p.name) for p in files) + read('soul.md')
            user = read('user.md') if (folder / 'user.md').exists() else ''
            raw_trigger = meta.get('trigger_names')
            if raw_trigger is None:
                raw_trigger = [meta['name'], *raw_aliases]
            if not isinstance(raw_trigger, list) or any(not isinstance(item, str) for item in raw_trigger):
                raise ValueError('人格触发名字格式无效')
            trigger = tuple(dict.fromkeys(item.strip() for item in raw_trigger if item.strip()))
            if not trigger:
                trigger = tuple(dict.fromkeys([meta['name'], *raw_aliases]))
            persona = PersonaText(meta['id'], meta['name'], str(meta['version']), text, user,
                                  tuple(raw_aliases), trigger)
            if persona.id in personas:
                raise ValueError('人格 id 冲突')
            personas[persona.id] = persona
            folders[persona.id] = folder
            metas[persona.id] = meta
            for alias in {folder.name, meta['id'], meta['name'], *raw_aliases}:
                if alias in aliases and aliases[alias] != persona.id:
                    raise ValueError('人格别名冲突')
                aliases[alias] = persona.id
        self.personas, self.aliases = personas, aliases
        self.folders, self.metas = folders, metas

    def resolve(self, alias):
        if alias not in self.aliases:
            raise ValueError('未知人格')
        return self.personas[self.aliases[alias]]

    def select(self, store, conv, person, default):
        alias = store.binding('conversation', conv.key)
        if not alias and conv.conversation_type == 'private':
            alias = store.binding('person', person.person_id)
        alias = alias or store.binding('tenant', conv.tenant_id) or default
        return self.resolve(alias)

    def listing(self):
        return [{'id': p.id, 'name': p.name, 'version': p.version,
                 'aliases': list(p.aliases), 'trigger_names': list(p.trigger_names),
                 **self.length_info(p)}
                for p in self.personas.values()]

    @staticmethod
    def length_info(persona):
        return {'persona_chars':len(persona.text),'user_chars':len(persona.user),
                'recommended_persona_chars':RECOMMENDED_PERSONA_CHARS,
                'recommended_user_chars':MAX_USER_CHARS,
                'over_recommended':len(persona.text)>RECOMMENDED_PERSONA_CHARS or len(persona.user)>MAX_USER_CHARS}

    def create(self, name, files, trigger_names=None, pid=None):
        if not isinstance(name,str) or not name.strip() or len(name)>64 or any(ord(c)<32 for c in name):
            raise ValueError('人格名称应为 1–64 个字符')
        name=name.strip()
        pid=pid or 'persona_'+uuid.uuid4().hex[:12]
        if not isinstance(pid,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',pid):raise ValueError('人格 ID 格式无效')
        self.reload()
        if pid in self.aliases or name in self.aliases or (self.root/pid).exists():raise ValueError('人格名称或 ID 已存在')
        if not isinstance(files,dict) or not files:raise ValueError('请导入 .md 或填写人格内容')
        imported={}
        for filename,text in files.items():
            if not isinstance(filename,str) or not filename.lower().endswith('.md') or any(c in filename for c in '/\\:<>"|?*') or any(ord(c)<32 for c in filename) or filename in ('.','..'):
                raise ValueError('只允许导入当前目录的 .md 文件')
            if not isinstance(text,str) or '\x00' in text:raise ValueError('人格文件内容无效')
            filename=filename[:-3]+'.md'
            target=filename if filename in ('soul.md','user.md') or filename.startswith('A_') else 'A_'+filename
            if target.casefold() in {f.casefold() for f in imported}:raise ValueError('导入文件名称冲突')
            imported[target]=text
        if not any(v.strip() for v in imported.values()):raise ValueError('人格内容不能为空')
        if not any(f.startswith('A_') for f in imported):imported['A_persona.md']=''
        imported.setdefault('soul.md','');imported.setdefault('user.md','')
        triggers=trigger_names if trigger_names is not None else [name]
        if not isinstance(triggers,list) or len(triggers)>MAX_TRIGGER_NAMES or any(not isinstance(t,str) or not t.strip() or len(t.strip())>MAX_TRIGGER_NAME_CHARS or any(ord(c)<32 for c in t) for t in triggers):
            raise ValueError('触发名字格式无效')
        triggers=list(dict.fromkeys(t.strip() for t in triggers)) or [name]
        self.root.mkdir(parents=True,exist_ok=True)
        staging=Path(tempfile.mkdtemp(prefix='.persona-',dir=self.root))
        try:
            for filename,text in imported.items():(staging/filename).write_bytes(text.encode('utf-8'))
            meta={'id':pid,'name':name,'version':'1.0.0','aliases':[],'trigger_names':triggers,'files':sorted(imported)}
            (staging/'persona.yaml').write_text(yaml.safe_dump(meta,allow_unicode=True,sort_keys=False),'utf-8')
            staging.rename(self.root/pid)
        finally:
            # Only the exact staging directory created above can be removed here.
            if staging.exists() and staging.resolve().is_relative_to(self.root.resolve()) and staging.name.startswith('.persona-'):
                shutil.rmtree(staging)
        self.reload()
        return self.details(pid)

    def details(self, pid):
        if pid not in self.personas:
            raise ValueError('未知人格')
        folder = self.folders[pid]
        names = [p.name for p in sorted(folder.glob('A_*.md'))] + ['soul.md', 'user.md']
        files = []
        for name in names:
            path = folder / name
            files.append({'name': name,
                          'text': path.read_bytes().decode('utf-8') if path.exists() else '',
                          'max_chars': None})
        persona = self.personas[pid]
        return {'id': persona.id, 'name': persona.name, 'version': persona.version,
                'aliases': list(persona.aliases), 'trigger_names': list(persona.trigger_names),
                'files': files, 'max_persona_chars': MAX_PERSONA_CHARS,
                'max_user_chars': None,**self.length_info(persona)}

    def save(self, pid, files=None, trigger_names=None):
        if pid not in self.personas:
            raise ValueError('未知人格')
        if files is None:
            files = {}
        if not isinstance(files, dict):
            raise ValueError('人格文件格式无效')
        folder = self.folders[pid]
        allowed = {p.name for p in sorted(folder.glob('A_*.md'))} | {'soul.md', 'user.md'}
        if any(name not in allowed for name in files):
            raise ValueError('不支持的人格文件')
        if not files and trigger_names is None:
            raise ValueError('没有可保存的修改')
        for name, text in files.items():
            if not isinstance(text, str) or '\x00' in text:
                raise ValueError('人格文件内容无效')

        def read(name):
            path = folder / name
            return path.read_bytes().decode('utf-8') if path.exists() else ''

        a_names = [p.name for p in sorted(folder.glob('A_*.md'))]
        a_text = ''.join(files.get(name, read(name)) for name in a_names)
        soul = files.get('soul.md', read('soul.md'))
        user = files.get('user.md', read('user.md'))

        clean_trigger = None
        if trigger_names is not None:
            if not isinstance(trigger_names, list):
                raise ValueError('触发名字格式无效')
            clean_trigger = []
            for item in trigger_names:
                if not isinstance(item, str):
                    raise ValueError('触发名字格式无效')
                value = item.strip()
                if not value or len(value) > MAX_TRIGGER_NAME_CHARS or any(ord(ch) < 32 for ch in value):
                    raise ValueError('触发名字格式无效')
                if value not in clean_trigger:
                    clean_trigger.append(value)
            if len(clean_trigger) > MAX_TRIGGER_NAMES:
                raise ValueError('触发名字过多')

        changed = {}
        for name, text in files.items():
            old = read(name)
            # Textareas normalize CRLF to LF; do not rewrite a file the user did not edit.
            if text == old or text.replace('\r\n', '\n') == old.replace('\r\n', '\n'):
                continue
            changed[name] = text
        for name, text in changed.items():
            _atomic_write(folder / name, text.encode('utf-8'))
        if clean_trigger is not None:
            meta = dict(self.metas[pid])
            if meta.get('trigger_names') != clean_trigger:
                meta['trigger_names'] = clean_trigger
                _atomic_write(folder / 'persona.yaml',
                              yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).encode('utf-8'))
        self.reload()
        return self.details(pid)
