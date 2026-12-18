"""Shared resource coordination for multi-core plugin hosts.

The manager is intentionally duck-typed: legacy Application instances have no
``workspace``/``resources`` and continue to use per-host state.
"""
from __future__ import annotations
import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
import time


@dataclass
class SharedResource:
    value: object = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: set[str] = field(default_factory=set)
    updated_at: float = field(default_factory=time.monotonic)


class ResourceRegistry:
    """Lazily-created process-local resources shared by core instances."""
    def __init__(self):
        self._items: dict[str, SharedResource] = {}
        self._guard = asyncio.Lock()

    def get(self, key: str, factory=None):
        item = self._items.get(key)
        if item is None:
            item = self._items[key] = SharedResource(value=factory() if factory else None)
        return item.value

    def lock(self, key: str) -> asyncio.Lock:
        item = self._items.get(key)
        if item is None:
            item = self._items[key] = SharedResource()
        return item.lock

    def acquire(self, key: str, owner: str, factory=None):
        item = self._items.get(key)
        if item is None:
            item = self._items[key] = SharedResource(value=factory() if factory else None)
        item.users.add(str(owner))
        item.updated_at = time.monotonic()
        return item.value

    def release(self, key: str, owner: str):
        item = self._items.get(key)
        if item:
            item.users.discard(str(owner))
            item.updated_at = time.monotonic()

    def users(self, key: str) -> frozenset[str]:
        item = self._items.get(key)
        return frozenset(item.users) if item else frozenset()

    def snapshot(self):
        return {k: {'users': sorted(v.users), 'has_value': v.value is not None}
                for k, v in self._items.items()}


def registry_for(application):
    """Return the workspace registry, preserving legacy single-core behavior."""
    workspace = getattr(application, 'workspace', None)
    registry = getattr(workspace, 'resources', None) if workspace is not None else None
    if registry is None:
        registry = getattr(application, 'resources', None)
    if registry is None:
        # Do not mutate old Applications; callers retain local fallback state.
        return None
    return registry


def core_id(application) -> str:
    return str(getattr(application, 'core_id', 'default') or 'default')


def shared_resource(application, key: str, factory=None):
    """Get/create a value in workspace.resources (plain dict or registry)."""
    workspace = getattr(application, 'workspace', None)
    resources = getattr(workspace, 'resources', None) if workspace is not None else None
    if resources is None:
        return None
    getter = getattr(resources, 'get', None)
    if callable(getter) and not isinstance(resources, dict):
        return getter(key, factory)
    if key not in resources:
        resources[key] = factory() if factory else None
    return resources[key]


def shared_lock(application, key: str):
    """Return one asyncio lock per key when a workspace is present."""
    value = shared_resource(application, key, asyncio.Lock)
    return value if value is not None else asyncio.Lock()


def core_path(application, base: Path, *parts) -> Path:
    """Put mutable plugin output in a core namespace when multi-core is active."""
    if getattr(application, 'workspace', None) is None:
        return base.joinpath(*parts)
    return base / 'cores' / core_id(application) / Path(*parts)


__all__ = ['ResourceRegistry', 'SharedResource', 'registry_for', 'core_id', 'core_path']
