"""Workspace-owned lifecycle. The WebUI does not belong to any bot instance."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
import uuid

from core.bootstrap import Application
from core.config.workspace import WorkspaceConfig
from core.core_cleanup import CoreFiles, recover_core_files
from core.contracts import PublicError
from core.launch import LauncherRegistry
from core.observability import core_context, event
from core.services.storage import SQLiteStore


@dataclass
class Slot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    state: str = 'stopped'
    error: str = ''
    runtime: Application | None = None
    requests: set = field(default_factory=set)
    router: object | None = None


class CoreUnavailable(PublicError):
    pass


class CoreManager:
    def __init__(self, root, config_path=None):
        self.root = Path(root).resolve()
        self.resources = {}
        self.config = WorkspaceConfig(self.root, config_path)
        self.launchers = LauncherRegistry(self.root)
        self.slots = {cid: Slot() for cid in self.config.cores}
        self.closing = False
        self.shutdown = asyncio.Event()
        self.config.on_change = self._changed
        self.warnings = recover_core_files(self.root, self.launchers, self.config.cores)
        self.warnings += self.launchers.recover({cid: item['name'] for cid, item in self.config.cores.items()})
        for warning in self.warnings:
            event('启动脚本需要检查', warning=warning)
        # Migrate historical memory even when the first requested core is new.
        if 'default' in self.config.cores:
            SQLiteStore(self.root / 'data' / 'chatbot.sqlite3',
                        self.config.view('default').values['memory']['migration_default_importance'],
                        core_id='default').close()

    def describe(self, cid):
        item = self.config.cores[cid]
        slot = self.slots[cid]
        return {'id': cid, 'name': item['name'], 'state': slot.state, 'error': slot.error,
                'plugin_revision': slot.runtime.plugin_revision if slot.runtime else None,
                'launcher': self.launchers.filename(item['name']), 'revision': self.config.revision(cid)}

    def create(self, name, copy_from=None):
        if copy_from and copy_from not in self.slots:
            raise PublicError('找不到要复制的核心')
        cid = str(uuid.uuid4())
        with self.launchers.change(cid, name):
            self.config.create(cid, name, copy_from or None)
        self.slots[cid] = Slot()
        return self.describe(cid)

    def rename(self, cid, name):
        if self.slots[cid].state in ('starting', 'stopping', 'deleting'):
            raise CoreUnavailable('核心正在切换状态，请稍后重试')
        old = self.config.cores[cid]['name']
        if old != name:
            with self.launchers.change(cid, name, old):
                self.config.rename(cid, name)
        return self.describe(cid)

    async def delete(self, cid):
        slot = self.slots[cid]
        async with slot.lock:
            if self.closing or self.slots.get(cid) is not slot:
                raise CoreUnavailable('核心已删除或管理服务正在退出')
            if len(self.slots) == 1:
                raise CoreUnavailable('至少保留一个核心')
            name = self.config.cores[cid]['name']
            slot.state = 'deleting'
            try:
                await self._release(slot)
                if len(self.slots) == 1:
                    raise CoreUnavailable('至少保留一个核心')
                files = CoreFiles(self.root, self.launchers, cid, name)
                files.prepare(other for other in self.slots if other != cid)
                try:
                    self.config.delete(cid)
                except BaseException:
                    files.finish(restore=True)
                    raise
            except BaseException:
                slot.state = 'stopped' if slot.runtime is None else 'failed'
                raise
            del self.slots[cid]
            result = {'id': cid, 'deleted': True}
            try:
                files.finish()
            except (OSError, ValueError):
                warning = '核心已删除，私有文件清理未完成；重启管理服务后会重试'
                self.warnings.append(warning)
                result['warning'] = warning
            event('核心已删除', core_id=cid)
            return result

    def _changed(self, core_ids, shared_changed):
        # Called synchronously after a validated config commit. Running and offline
        # views both see the new snapshot, but host processes only run online.
        for cid in core_ids:
            slot = self.slots.get(cid)
            app = slot.runtime if slot else None
            if app is None or app.saving_config or slot.state == 'deleting':
                continue
            if app.plugin_settings == app.config.values['plugins']:
                continue
            try:
                app.install_plugins(app.prepare_plugins(app.config.values))
            except Exception as exc:
                slot.error = '共享配置已保存，插件刷新失败：' + type(exc).__name__
                event('插件刷新失败', core=cid, error=type(exc).__name__)

    def reload_personas(self):
        for slot in self.slots.values():
            if slot.runtime:
                slot.runtime.personas.reload()

    def _application(self, cid):
        slot = self.slots[cid]
        if not slot.runtime:
            slot.runtime = Application(self.root, workspace=self, core_id=cid)
        return slot.runtime

    @asynccontextmanager
    async def request(self, cid, *, online=True):
        slot = self.slots[cid]
        if self.closing or slot.state in ('starting', 'stopping', 'deleting'):
            raise CoreUnavailable('核心正在切换运行状态，请稍后重试')
        if online and slot.state != 'running':
            raise CoreUnavailable('核心未运行，请先启动该核心')
        task = asyncio.current_task()
        slot.requests.add(task)
        try:
            with core_context(self.config.cores[cid]['name']):
                yield self._application(cid)
        finally:
            slot.requests.discard(task)

    async def start(self, cid):
        slot = self.slots[cid]
        async with slot.lock:
            if self.slots.get(cid) is not slot:
                raise CoreUnavailable('核心已删除')
            if self.closing:
                raise CoreUnavailable('管理服务正在退出')
            if slot.state == 'running':
                return self.describe(cid)
            slot.state, slot.error = 'starting', ''
            with core_context(self.config.cores[cid]['name']):
                try:
                    app = self._application(cid)
                    app.run_id = uuid.uuid4().hex
                    await app.start()
                    slot.state = 'running'
                    event('核心已启动', core_id=cid)
                except BaseException as exc:
                    slot.error = '启动失败：' + type(exc).__name__
                    event('核心启动失败', core_id=cid, error=slot.error)
                    try:
                        await self._release(slot)
                    finally:
                        slot.state = 'failed'
                        # Constructor failures can leave a partially built app
                        # retaining a SQLite handle; release unreachable objects.
                        import gc
                        gc.collect()
                    if not isinstance(exc, Exception):
                        raise
        return self.describe(cid)

    async def _release(self, slot):
        app = slot.runtime
        if app is None:
            return
        # All HTTP jobs, including detached chat turns, are scoped to this run.
        pending = {t for t in (*slot.requests, *app.web_tasks.values()) if not t.done()}
        if pending:
            _, pending = await asyncio.wait(pending, timeout=8)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        # An in-flight request can have published a turn while we were draining.
        late = [t for t in app.web_tasks.values() if not t.done()]
        for task in late:
            task.cancel()
        await asyncio.gather(*late, return_exceptions=True)
        if app.started:
            await app.stop()
        app.close()
        slot.runtime = slot.router = None

    async def stop(self, cid):
        slot = self.slots.get(cid)
        if slot is None:
            return {'id': cid, 'deleted': True}
        async with slot.lock:
            if self.slots.get(cid) is not slot:
                return {'id': cid, 'deleted': True}
            with core_context(self.config.cores[cid]['name']):
                slot.state = 'stopping'
                try:
                    await self._release(slot)
                except BaseException as exc:
                    slot.state, slot.error = 'failed', '停止失败：' + type(exc).__name__
                    raise
                slot.state, slot.error = 'stopped', ''
                event('核心已停止', core_id=cid)
        return self.describe(cid)

    async def close(self):
        self.closing = True
        await asyncio.gather(*(self.stop(cid) for cid in list(self.slots)))
        self.resources.clear()
