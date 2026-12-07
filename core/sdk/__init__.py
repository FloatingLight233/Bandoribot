"""Public plugin SDK. Trusted plugins must import only this and contracts."""
from dataclasses import dataclass, field
from typing import Any, Protocol
from core.contracts import freeze


class PluginHost(Protocol):
    """Trusted manifest host_entry factory returns this lifecycle object."""
    async def start(self) -> None: ...
    async def stop(self) -> None: ...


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
        if name.split(':')[0] not in {'tool', 'retriever', 'channel', 'memory', 'llm', 'expression'}:
            raise ValueError('Unknown capability kind')
        if name in self._capabilities:
            raise ValueError('Duplicate capability')
        self._capabilities[name] = factory

    def capability(self, name):
        return self._capabilities[name]
