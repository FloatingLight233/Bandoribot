from pathlib import Path
import os
import yaml
from core.contracts import PersonaText

MAX_PERSONA_CHARS = 12000
MAX_USER_CHARS = 2000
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
            if len(text) > MAX_PERSONA_CHARS:
                raise ValueError('人格 A+soul 超过 12000 字符，不能裁剪')
            raw_trigger = meta.get('trigger_names')
            if raw_trigger is None:
                raw_trigger = [meta['name'], *raw_aliases]
            if not isinstance(raw_trigger, list) or any(not isinstance(item, str) for item in raw_trigger):
                raise ValueError('人格触发名字格式无效')
            trigger = tuple(dict.fromkeys(item.strip() for item in raw_trigger if item.strip()))
            if not trigger:
                trigger = tuple(dict.fromkeys([meta['name'], *raw_aliases]))
            persona = PersonaText(meta['id'], meta['name'], str(meta['version']), text, user[:MAX_USER_CHARS],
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
                 'aliases': list(p.aliases), 'trigger_names': list(p.trigger_names)}
                for p in self.personas.values()]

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
                          'max_chars': MAX_USER_CHARS if name == 'user.md' else None})
        persona = self.personas[pid]
        return {'id': persona.id, 'name': persona.name, 'version': persona.version,
                'aliases': list(persona.aliases), 'trigger_names': list(persona.trigger_names),
                'files': files, 'max_persona_chars': MAX_PERSONA_CHARS,
                'max_user_chars': MAX_USER_CHARS}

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
        if len(a_text + soul) > MAX_PERSONA_CHARS:
            raise ValueError('人格 A+soul 超过 12000 字符，不能保存')
        user = files.get('user.md', read('user.md'))
        if len(user) > MAX_USER_CHARS:
            raise ValueError('user.md 超过 2000 字符')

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
