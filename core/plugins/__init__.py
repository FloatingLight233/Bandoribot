from __future__ import annotations
import ast
import hashlib
from dataclasses import replace
import inspect
import json
from pathlib import Path
import types
import yaml
from jsonschema import Draft202012Validator
from core.sdk import PluginContext

STAGES = ('ingress', 'normalize', 'session', 'trigger', 'context', 'prompt.compile',
          'llm.invoke', 'validate', 'delivery', 'send', 'commit')
COMMIT_SUB_STEPS = ('commit.memory', 'commit.relation', 'commit.audit')
REPLACEABLE_SERVICES = frozenset({'proactive'})


class PluginManager:
    def __init__(self, root, api_version=1):
        self.root = Path(root)
        self.api_version = api_version
        self.hooks = ()
        self.capabilities = {}
        self.items = []
        self.generation = 0
        self.host_specs = ()
        self.editor_specs = {}
        self.service_owners = {}
        self.web_assets = {}

    def reload(self, settings):
        candidates, manifests = [], {}
        for path in sorted(self.root.glob('*/manifest.yaml')):
            meta = yaml.safe_load(path.read_text('utf-8'))
            pid = meta['id']
            if pid in manifests:
                raise ValueError('Duplicate plugin id')
            manifests[pid] = (path, meta)
        ordered, visiting = [], set()
        def visit(pid):
            if pid in ordered:
                return
            if pid in visiting:
                raise ValueError('Plugin dependency cycle')
            if pid not in manifests:
                raise ValueError('Missing plugin dependency')
            visiting.add(pid)
            for dep in manifests[pid][1].get('requires', {}).get('plugins', []):
                if not settings.get(dep, {}).get('enabled', False):
                    raise ValueError('Plugin dependency disabled')
                visit(dep)
            visiting.remove(pid)
            ordered.append(pid)
        for pid in manifests:
            if settings.get(pid, {}).get('enabled', False):
                visit(pid)
        capabilities, hooks = {}, []
        items = []
        editors = {}
        service_owners = {}
        web_assets = {}
        for pid, (path, meta) in manifests.items():
            replacements = meta.get('replaces_services', [])
            if (not isinstance(replacements, list) or any(not isinstance(name, str) or name not in REPLACEABLE_SERVICES for name in replacements)
                    or len(replacements) != len(set(replacements))):
                raise ValueError('Invalid replaces_services declaration')
            if replacements and not meta.get('host_entry'):
                raise ValueError('Service replacement requires host_entry')
            if pid in ordered:
                for name in replacements:
                    if name in service_owners:
                        raise ValueError('Conflicting service replacements: ' + name)
                    service_owners[name] = pid
            attach = []
            if meta.get('api_version') != self.api_version or meta.get('runtime', 'in_process') != 'in_process':
                raise ValueError('Unsupported plugin API/runtime')
            if meta.get('requires', {}).get('contracts', '>=1.0,<2.0') != '>=1.0,<2.0':
                raise ValueError('Unsupported contract version range')
            if meta.get('error_policy', 'skip') not in ('skip', 'abort', 'fallback'):
                raise ValueError('Invalid error policy')
            allowed_permissions = {'read:context', 'read:config', 'write:prompt', 'write:output', 'register:capability', 'send:channel'}
            if not set(meta.get('permissions', [])).issubset(allowed_permissions):
                raise ValueError('Unknown plugin permission')
            for item in meta.get('attach', []):
                declaration = {'phase': 'pre', 'priority': 100, **item}
                stage, op = declaration['stage'], declaration['op']
                if stage not in STAGES + COMMIT_SUB_STEPS or op not in ('observe', 'transform', 'around', 'replace', 'provide'):
                    raise ValueError('Invalid hook')
                if (stage == 'commit') or (stage in COMMIT_SUB_STEPS and op not in ('observe', 'transform')):
                    raise ValueError('S10 allows only observe/transform substeps')
                if declaration['phase'] not in ('pre', 'post') or not isinstance(declaration['priority'], int):
                    raise ValueError('Invalid hook order')
                attach.append(declaration)
            schema = None
            schema_name = meta.get('config_schema')
            if schema_name:
                schema_path = (path.parent / schema_name).resolve()
                if not schema_path.is_relative_to(path.parent.resolve()):
                    raise ValueError('Plugin schema path escaped')
                schema = json.loads(schema_path.read_text('utf-8'))
                Draft202012Validator.check_schema(schema)
            config = dict(settings.get(pid, {}).get('config', {}))
            if schema:
                for key, definition in schema.get('properties', {}).items():
                    if 'default' in definition:
                        config.setdefault(key, definition['default'])
            if 'editor_entry' in meta:
                entry = meta['editor_entry']
                if not isinstance(entry, str) or entry.count(':') != 1:
                    raise ValueError('Invalid plugin editor_entry')
                filename, factory = entry.split(':')
                editor_path = (path.parent / filename).resolve()
                if not editor_path.is_relative_to(path.parent.resolve()) or not editor_path.is_file() or not factory.isidentifier():
                    raise ValueError('Invalid plugin editor path or factory')
                editors[pid] = (editor_path, factory)
            meta['_attach'] = attach
            meta['_schema'] = schema
            ui = meta.get('web_ui')
            public_ui = None
            if ui is not None:
                if not isinstance(ui, dict) or set(ui) - {'entry', 'slots', 'settings_when_disabled', 'assets'}:
                    raise ValueError('Invalid web_ui declaration')
                slots = ui.get('slots', [])
                if (not isinstance(slots, list) or not slots or any(s not in ('chat', 'settings') for s in slots)
                        or len(slots) != len(set(slots)) or not isinstance(ui.get('settings_when_disabled', False), bool)):
                    raise ValueError('Invalid web_ui slots')
                entry = ui.get('entry')
                assets = ui.get('assets', [])
                if not isinstance(entry, str) or not entry.endswith('.js') or not isinstance(assets, list):
                    raise ValueError('Invalid web_ui entry/assets')
                revision = hashlib.sha256()
                for filename in [entry, *assets]:
                    if not isinstance(filename, str) or '\\' in filename or Path(filename).is_absolute():
                        raise ValueError('Invalid web_ui asset path')
                    asset = (path.parent / filename).resolve()
                    if (not asset.is_relative_to(path.parent.resolve()) or not asset.is_file()
                            or asset.suffix.lower() not in ('.js', '.css', '.png', '.svg', '.jpg', '.webp')):
                        raise ValueError('Invalid web_ui asset path')
                    web_assets[(pid, filename)] = asset
                    revision.update(asset.read_bytes())
                public_ui = {**ui, 'revision': revision.hexdigest()[:16]}
            items.append({'id': pid, 'name': meta.get('name', pid), 'version': meta['version'],
                          'state': 'disabled', 'error': '', 'description': meta.get('description', ''),
                          'replaces_services': list(replacements),
                          'runtime': meta.get('runtime', 'in_process'), 'error_policy': meta.get('error_policy', 'skip'),
                          'permissions': list(meta.get('permissions', [])), 'attach': attach,
                          'config_schema': schema, 'config': config, 'web_ui': public_ui})
        states = {i['id']: i for i in items}
        hosts = []
        for pid in ordered:
            path, meta = manifests[pid]
            if 'host_entry' in meta:
                value = meta['host_entry']
                if not isinstance(value, str) or value.count(':') != 1:
                    raise ValueError('Invalid plugin host_entry')
                filename, factory = value.split(':')
                host_path = (path.parent / filename).resolve()
                if not host_path.is_relative_to(path.parent.resolve()) or not host_path.is_file() or not factory.isidentifier():
                    raise ValueError('Invalid plugin host entry path or factory')
                hosts.append((pid, host_path, factory))
            config = dict(states[pid]['config'])
            schema = meta.get('_schema')
            if schema:
                Draft202012Validator(schema).validate(config)
            entry, function = meta.get('entry', 'plugin.py:register').split(':')
            source = (path.parent / entry).resolve()
            if not source.is_relative_to(path.parent.resolve()):
                raise ValueError('Plugin entry path escaped')
            code = source.read_text('utf-8')
            # Dependency contract for trusted plugins, not a security sandbox.
            for node in ast.walk(ast.parse(code)):
                imports = [n.name for n in node.names] if isinstance(node, ast.Import) else ([node.module or ''] if isinstance(node, ast.ImportFrom) else [])
                if isinstance(node, ast.ImportFrom) and node.level:
                    raise ValueError('Relative plugin imports not supported')
                for name in imports:
                    if name == 'core' or (name.startswith('core.') and not name.startswith(('core.sdk', 'core.contracts'))):
                        raise ValueError('Plugin imports implementation')
            context = PluginContext(pid, config, meta['_attach'], capabilities,
                                    float(meta.get('timeout', 5)), meta.get('error_policy', 'skip'))
            module = types.ModuleType('bandoribot_plugin_' + pid)
            module.__file__ = str(source)
            exec(compile(code, str(source), 'exec'), module.__dict__)
            getattr(module, function)(context)
            if len(context.hooks) != len(meta['_attach']):
                raise ValueError('Manifest hook registration mismatch')
            for hook in context.hooks:
                if not inspect.iscoroutinefunction(hook.fn):
                    raise ValueError('Hooks must be async for cancellation/timeouts')
                inspect.signature(hook.fn).bind(*([None] * (3 if hook.op == 'around' else 2)))
                if hook.timeout <= 0 or hook.timeout > 120:
                    raise ValueError('Invalid plugin timeout')
            hooks.extend(context.hooks)
            states[pid]['state'] = 'enabled'
        replacements = [h.stage for h in hooks if h.op == 'replace']
        if len(replacements) != len(set(replacements)):
            raise ValueError('Conflicting stage replacements')
        self.hooks = tuple(sorted(hooks, key=lambda h: (0 if h.phase == 'pre' else 1, h.priority, h.plugin_id)))
        self.capabilities, self.items = capabilities, items
        self.host_specs = tuple(hosts)
        self.editor_specs = editors
        self.service_owners = service_owners
        self.web_assets = web_assets
        self.generation += 1

    def snapshot(self):
        return self.generation, self.hooks
