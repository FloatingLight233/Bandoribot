from __future__ import annotations

"""Workspace-level shared/per-core configuration repository."""

import copy
import os
import re
import shutil
import threading
from pathlib import Path

import yaml

from core.contracts import ConfigSnapshot, digest, PublicError
from core.observability import register_secrets
from . import DEFAULTS, SCHEMA, ConfigManager, merge, normalize_legacy

WORKSPACE_VERSION = 1
_NAME_MAX = 80
_CORE_ID = re.compile(r"^(?:default|[A-Za-z0-9][A-Za-z0-9_-]{0,63}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$")


def _parts(pointer):
    if not isinstance(pointer, str) or not pointer.startswith('/'):
        raise ValueError('config_scope paths must be absolute JSON Pointers')
    out = []
    for part in pointer[1:].split('/'):
        if re.search(r'~(?![01])', part):
            raise ValueError('Invalid JSON Pointer escape')
        part = part.replace('~1', '/').replace('~0', '~')
        if part == '-' or part.isdigit():
            raise ValueError('config_scope cannot address array items')
        out.append(part)
    return out


def _get(root, path):
    node = root
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _put(root, path, value, *, remove=False):
    node = root
    for key in path[:-1]:
        if not isinstance(node, dict):
            return
        if remove:
            if key not in node:
                return
            node = node[key]
        else:
            node = node.setdefault(key, {})
    if not isinstance(node, dict):
        return
    if remove:
        node.pop(path[-1], None)
    else:
        node[path[-1]] = copy.deepcopy(value)


def _manifest_scopes(root):
    result = {}
    plugin_root = Path(root) / 'plugins'
    for file in sorted(plugin_root.glob('*/manifest.yaml')) if plugin_root.exists() else ():
        manifest = yaml.safe_load(file.read_text('utf-8')) or {}
        pid = manifest.get('id')
        raw = manifest.get('config_scope')
        if not pid or raw is None:
            continue
        if not isinstance(raw, dict) or set(raw) - {'default', 'shared', 'core'}:
            raise ValueError(f'Invalid config_scope in {file}')
        default = raw.get('default', 'core')
        shared, core = raw.get('shared', []), raw.get('core', [])
        if default not in ('core', 'shared') or not isinstance(shared, list) or not isinstance(core, list):
            raise ValueError(f'Invalid config_scope in {file}')
        shared_parts, core_parts = tuple(_parts(p) for p in shared), tuple(_parts(p) for p in core)
        for a in shared_parts:
            for b in core_parts:
                if a[:len(b)] == b or b[:len(a)] == a:
                    raise ValueError(f'Overlapping config_scope paths in {file}')
        result[pid] = {'default': default, 'shared': shared_parts, 'core': core_parts}
    return result


def _merge_into(dst, src):
    for key, value in src.items():
        if isinstance(value, dict) and isinstance(dst.get(key), dict):
            _merge_into(dst[key], value)
        else:
            dst[key] = copy.deepcopy(value)
    return dst


def _split(values, scopes):
    core, shared = copy.deepcopy(values), {}
    providers = core.get('llm', {}).pop('providers', None)
    if providers is not None:
        shared.setdefault('llm', {})['providers'] = copy.deepcopy(providers)
    for pid, scope in scopes.items():
        plugin = _get(core, ['plugins', pid])
        if plugin is None:
            continue
        if scope['default'] == 'shared':
            _put(shared, ['plugins', pid], plugin)
            _put(core, ['plugins', pid], None, remove=True)
            for path in scope['core']:
                full = ['plugins', pid, *path]
                value = _get(values, full)
                if value is not None:
                    _put(core, full, value)
                    _put(shared, full, None, remove=True)
        else:
            for path in scope['shared']:
                full = ['plugins', pid, *path]
                value = _get(core, full)
                if value is not None:
                    _put(shared, full, value)
                    _put(core, full, None, remove=True)
    return core, shared


def _effective(core, shared, scopes):
    # Shared plugin fragments must never be merged as standalone plugin entries:
    # an empty core has no local enabled/config pair for profile-only plugins.
    shared_rest = copy.deepcopy(shared)
    shared_plugins = shared_rest.pop('plugins', {})
    core = normalize_legacy(core)
    values = merge(DEFAULTS, core)
    values = merge(values, shared_rest)
    values = merge(values, core)
    values.setdefault('plugins', {})
    for pid, scope in scopes.items():
        record = shared_plugins.get(pid) if isinstance(shared_plugins, dict) else None
        if scope['default'] == 'shared':
            if record is not None:
                values['plugins'][pid] = copy.deepcopy(record)
            for path in scope['core']:
                local = _get(core, ['plugins', pid, *path])
                if local is not None:
                    _put(values, ['plugins', pid, *path], local)
        else:
            local = _get(core, ['plugins', pid])
            if local is None:
                if not record:
                    continue
                # A blank core still sees the shared library. Supply the required
                # plugin envelope without inheriting another core's enablement.
                local = {'enabled': False, 'config': {}}
            # Shared profile maps are fragments merged into this core's record.
            values['plugins'][pid] = merge(local, record) if isinstance(record, dict) else copy.deepcopy(local)
    return values


def _name(value):
    if not isinstance(value, str):
        raise ValueError('核心名称必须是文本')
    value = value.strip()
    if not value or len(value) > _NAME_MAX or any(ord(c) < 32 for c in value):
        raise ValueError('核心名称不能为空、不能超过 80 字符或包含控制字符')
    return value


class ConfigConflict(PublicError):
    status = 409


class ConfigView:
    """A cached, ConfigManager-compatible effective view for one core."""
    def __init__(self, workspace, core_id):
        self.workspace, self.core_id = workspace, core_id
        self.path = workspace.path
        self.generation = 1
        self._shared_revision = workspace.shared_revision
        self.values = workspace._validated_effective(core_id)
        self._register_keys()

    @property
    def revision(self):
        return self.workspace.revision(self.core_id)

    def _register_keys(self):
        register_secrets(p.get('api_key', '') for p in self.values['llm']['providers'])

    def public_values(self):
        result = copy.deepcopy(self.values)
        for provider in result['llm']['providers']:
            provider['api_key_configured'] = bool(provider.pop('api_key', ''))
        return result

    def prepare_update(self, values):
        return ConfigManager.prepare_update(self, values)

    def validate(self, values):
        return ConfigManager.validate(self, values)

    def snapshot(self):
        return ConfigSnapshot(1, self.generation, self.values, digest(SCHEMA))

    def save(self, values, expected_revision=None):
        return self.workspace._save(self.core_id, values, expected_revision)


class WorkspaceConfig:
    """Workspace config with shared resources and named core projections."""
    def __init__(self, root, path=None):
        self.root = Path(root).resolve()
        self.path = Path(path or self.root / 'config.yaml').resolve()
        self.scopes = _manifest_scopes(self.root)
        self._lock = threading.RLock()
        self._views = {}
        self.on_change = None
        self._doc = self._load()
        self._validate_doc(self._doc)
        self.cores = copy.deepcopy(self._doc['cores'])
        self.shared_revision = self._doc['shared_revision']
        self._revision = self._doc['revision']

    def _load(self):
        loaded = yaml.safe_load(self.path.read_text('utf-8')) if self.path.exists() else {}
        loaded = loaded or {}
        if not isinstance(loaded, dict):
            raise ValueError('Configuration must be an object')
        if 'workspace_version' in loaded:
            if loaded.get('workspace_version') != WORKSPACE_VERSION:
                raise ValueError('Unsupported workspace config version')
            loaded.setdefault('revision', 1)
            loaded.setdefault('shared_revision', 1)
            return loaded
        version = loaded.get('config_version', 1)
        if version not in (1, 2):
            raise ValueError('Unsupported configuration version')
        if self.path.exists() and version == 1:
            backup = Path(str(self.path) + '.pre-m2.bak')
            if not backup.exists():
                shutil.copy2(self.path, backup)
        values = ConfigManager.validate(self, merge(DEFAULTS, normalize_legacy(loaded)))
        core, shared = _split(values, self.scopes)
        doc = {'workspace_version': WORKSPACE_VERSION, 'revision': 1, 'shared_revision': 1,
               'shared': shared, 'cores': {'default': {'name': '默认', 'revision': 1, 'values': core}}}
        self._atomic_write(doc)
        return doc

    def _validated_effective(self, core_id, doc=None):
        doc = doc or self._doc
        entry = doc['cores'].get(core_id)
        if entry is None:
            raise KeyError(core_id)
        return ConfigManager.validate(self, _effective(entry['values'], doc['shared'], self.scopes))

    def _validate_doc(self, doc):
        cores = doc.get('cores')
        if not isinstance(cores, dict) or not cores:
            raise ValueError('Workspace must contain at least one core')
        names = []
        for cid, record in cores.items():
            if not isinstance(cid, str) or not _CORE_ID.fullmatch(cid):
                raise ValueError(f'Invalid core id: {cid!r}')
            if not isinstance(record, dict) or set(record) != {'name', 'revision', 'values'}:
                raise ValueError(f'Invalid core record: {cid}')
            record['name'] = _name(record['name'])
            if not isinstance(record['revision'], int) or record['revision'] < 1 or not isinstance(record['values'], dict):
                raise ValueError(f'Invalid core config: {cid}')
            names.append(record['name'].casefold())
        if len(names) != len(set(names)):
            raise ValueError('核心名称重复')
        if not isinstance(doc.get('shared'), dict):
            raise ValueError('Workspace shared config must be an object')
        if not isinstance(doc.get('revision'), int) or not isinstance(doc.get('shared_revision'), int):
            raise ValueError('Invalid workspace revisions')
        for cid in cores:
            self._validated_effective(cid, doc)

    def view(self, core_id):
        with self._lock:
            if core_id not in self._doc['cores']:
                raise KeyError(core_id)
            if core_id not in self._views:
                self._views[core_id] = ConfigView(self, core_id)
            return self._views[core_id]

    def revision(self, core_id):
        with self._lock:
            record = self._doc['cores'].get(core_id)
            if record is None:
                raise KeyError(core_id)
            return f"{self._doc['revision']}:{self._doc['shared_revision']}:{record['revision']}"

    def create(self, core_id, name, copy_from=None):
        name = _name(name)
        with self._lock:
            if not isinstance(core_id, str) or not _CORE_ID.fullmatch(core_id) or core_id in self._doc['cores']:
                raise ValueError('核心 ID 无效或已存在')
            if any(r['name'].casefold() == name.casefold() for r in self._doc['cores'].values()):
                raise ValueError('核心名称重复')
            if copy_from is not None and copy_from not in self._doc['cores']:
                raise ValueError('复制来源核心不存在')
            doc = copy.deepcopy(self._doc)
            local = copy.deepcopy(doc['cores'][copy_from]['values']) if copy_from else {}
            doc['cores'][core_id] = {'name': name, 'revision': 1, 'values': local}
            doc['revision'] += 1
            self._commit(doc, False, [core_id])
            return copy.deepcopy(self.cores[core_id])

    def rename(self, core_id, name):
        name = _name(name)
        with self._lock:
            if core_id not in self._doc['cores']:
                raise KeyError(core_id)
            if any(cid != core_id and r['name'].casefold() == name.casefold()
                   for cid, r in self._doc['cores'].items()):
                raise ValueError('核心名称重复')
            if self._doc['cores'][core_id]['name'] == name:
                return copy.deepcopy(self._doc['cores'][core_id])
            doc = copy.deepcopy(self._doc)
            doc['cores'][core_id]['name'] = name
            doc['cores'][core_id]['revision'] += 1
            doc['revision'] += 1
            self._commit(doc, False, [core_id])
            return copy.deepcopy(self.cores[core_id])

    def delete(self, core_id):
        with self._lock:
            if core_id not in self._doc['cores']:
                raise KeyError(core_id)
            if len(self._doc['cores']) == 1:
                raise PublicError('至少保留一个核心')
            doc = copy.deepcopy(self._doc)
            del doc['cores'][core_id]
            doc['revision'] += 1
            self._commit(doc, False, [])
            self._views.pop(core_id, None)

    def _save(self, core_id, values, expected_revision):
        with self._lock:
            view = self.view(core_id)
            if expected_revision is not None and expected_revision != self.revision(core_id):
                raise ConfigConflict('配置已被其他操作更新，请刷新后重试')
            # Secret preservation is keyed by provider id and never exposed by public_values.
            candidate = view.validate(view.prepare_update(values))
            local, shared_values = _split(candidate, self.scopes)
            view_shared = _split(view.values, self.scopes)[1]
            old_shared = self._doc['shared']
            new_shared = copy.deepcopy(old_shared)
            # Only fields changed relative to this view's snapshot touch the
            # shared section. Unchanged shared settings in a stale full-form
            # payload must not revert edits made through another core.
            if shared_values.get('llm', {}).get('providers') != view_shared.get('llm', {}).get('providers'):
                new_shared.setdefault('llm', {})['providers'] = copy.deepcopy(
                    shared_values.get('llm', {}).get('providers', []))
            for pid, scope in self.scopes.items():
                if scope['default'] == 'shared':
                    plugin = _get(shared_values, ['plugins', pid])
                    before = _get(view_shared, ['plugins', pid])
                    if plugin != before:
                        _put(new_shared, ['plugins', pid], plugin, remove=plugin is None)
                else:
                    for path in scope['shared']:
                        full = ['plugins', pid, *path]
                        value = _get(shared_values, full)
                        before = _get(view_shared, full)
                        if value != before:
                            _put(new_shared, full, value, remove=value is None)
            shared_changed = new_shared != old_shared
            doc = copy.deepcopy(self._doc)
            doc['cores'][core_id]['values'] = local
            doc['cores'][core_id]['revision'] += 1
            if shared_changed:
                doc['shared'] = new_shared
                doc['shared_revision'] += 1
            doc['revision'] += 1
            self._validate_doc(doc)
            if shared_changed:
                self._check_removed_profiles(old_shared, new_shared)
            affected = list(doc['cores']) if shared_changed else [core_id]
            self._commit(doc, shared_changed, affected)
            return self.view(core_id).generation

    def _check_removed_profiles(self, old_shared, new_shared):
        for pid, scope in self.scopes.items():
            pointers = [()] if scope['default'] == 'shared' else scope['shared']
            for pointer in pointers:
                base = ['plugins', pid, *pointer]
                before, after = _get(old_shared, base), _get(new_shared, base)
                if not isinstance(before, dict) or not isinstance(after, dict):
                    continue
                removed = set(before) - set(after)
                if not removed:
                    continue
                for cid in self._doc['cores']:
                    cfg = self._validated_effective(cid).get('plugins', {}).get(pid, {}).get('config', {})
                    for selector in ('active_profile', 'active_costume'):
                        if cfg.get(selector) in removed:
                            raise ValueError(f'不能删除仍被核心 {cid} 使用的 {pid} 配置：{cfg[selector]}')

    def _commit(self, doc, shared_changed, affected):
        self._validate_doc(doc)
        self._atomic_write(doc)
        self._doc = doc
        self.cores = copy.deepcopy(doc['cores'])
        self.shared_revision = doc['shared_revision']
        self._revision = doc['revision']
        for cid in affected:
            view = self._views.get(cid)
            if view:
                view.values = self._validated_effective(cid)
                view._shared_revision = self.shared_revision
                view.generation += 1
                view._register_keys()
        if self.on_change:
            self.on_change(tuple(affected), bool(shared_changed))

    def _atomic_write(self, doc):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + f'.{os.getpid()}.{threading.get_ident()}.tmp')
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
                yaml.safe_dump(doc, stream, allow_unicode=True, sort_keys=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.path)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
