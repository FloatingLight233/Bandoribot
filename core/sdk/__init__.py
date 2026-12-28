"""Public plugin SDK. Trusted plugins must import only this and contracts."""
from dataclasses import dataclass, field
from typing import Any, Protocol
from core.contracts import ContextSnapshot, freeze


class PluginHost(Protocol):
    """Trusted manifest host_entry factory returns this lifecycle object."""
    async def start(self) -> None: ...
    async def stop(self) -> None: ...


class UsagePort(Protocol):
    """Host services.usage: actual provider counts, idempotent by call_id."""
    def report(self, usage, *, call_id=None, ctx=None, source='core', plugin_id='',
               role='', purpose='', provider='', status='ok', turn_id='', conversation_key='', created_at=None) -> str: ...
    def calls(self, *, limit=100, offset=0, plugin_id=None, source=None, conversation_key=None) -> dict: ...
    def summary(self) -> dict: ...


@dataclass(frozen=True)
class Hook:
    plugin_id: str
    stage: str
    op: str
    fn: Any
    phase: str = 'pre'
    priority: int = 100
    timeout: float = 5
    error_policy: str = 'skip'


class PluginContext:
    def __init__(self, plugin_id, config, attach, capabilities, timeout=5, error_policy='skip'):
        self.plugin_id, self.config = plugin_id, freeze(config)
        self._attach, self._capabilities = attach, capabilities
        self._timeout, self._error_policy = timeout, error_policy
        self.hooks = []

    def get_plugin_config(self, key, default=None):
        return self.config[key] if key in self.config else default

    def hook(self, stage, op, *, phase='pre', priority=100):
        def register(fn):
            declaration = {'stage': stage, 'op': op, 'phase': phase, 'priority': priority}
            if declaration not in self._attach:
                raise ValueError('Hook not declared in manifest')
            self.hooks.append(Hook(self.plugin_id, stage, op, fn, phase, priority, self._timeout, self._error_policy))
            return fn
        return register

    def provide(self, name, factory):
        if name.split(':')[0] not in {'tool', 'retriever', 'channel', 'memory', 'llm', 'expression', 'task', 'action', 'command'}:
            raise ValueError('Unknown capability kind')
        if name.split(':')[0] in {'task', 'action', 'command'} and not name.startswith(name.split(':')[0] + ':' + self.plugin_id + ':'):
            raise ValueError('Extension must use its plugin namespace')
        if name in self._capabilities:
            raise ValueError('Duplicate capability')
        if name.startswith('tool:'):
            original = factory
            def factory():
                return original()
            factory.plugin_id = self.plugin_id
        self._capabilities[name] = factory

    def capability(self, name):
        if name=='expression:reply_json':
            raise RuntimeError('插件 '+self.plugin_id+' 需要迁移到 core:reply，详见 PLUGIN_GUIDE.md')
        return self._capabilities[name]


@dataclass(frozen=True)
class ReplyInput:
    persona_id: str
    persona_name: str
    conversation_type: str
    speaker: str
    text: str
    context: ContextSnapshot
    safety: str
    profile: str = ''
    command: str = ''
    reference: str = ''
