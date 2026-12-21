"""Lifecycle owner for trusted plugin composition roots (not SDK hooks)."""
import asyncio
import importlib.util
import inspect
import logging
import sys
import uuid

LOG = logging.getLogger('bandoribot.hosts')


class PluginHosts:
    def __init__(self, application):
        self.application = application
        self.instances = []
        self.status = {}
        self.task = None
        self.generation = None
        self.modules = {}
        self.registrations = {}

    async def start(self):
        if self.task is not None:
            return
        await self.refresh()
        self.task = asyncio.create_task(self.watch(), name='plugin-host-lifecycle')

    async def watch(self):
        try:
            while True:
                await asyncio.sleep(.2)
                if self.generation != self.application.plugins.generation:
                    await self.refresh()
        except asyncio.CancelledError:
            raise

    async def dispose(self, keep=()):
        # Reverse dependency order also unwinds host-installed wrappers correctly.
        for pid, instance in reversed(self.instances):
            if pid in keep:
                continue
            try:
                async with asyncio.timeout(10):
                    await instance.stop()
                self.status[pid] = {'state': 'stopped'}
                LOG.info('插件宿主已停止 plugin=%s', pid)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.status[pid] = {'state': 'failed', 'error': type(exc).__name__}
                LOG.error('插件宿主停止失败 plugin=%s error=%s', pid, type(exc).__name__)
        self.instances = [(pid, obj) for pid, obj in self.instances if pid in keep]
        for pid in self.modules.keys() - set(keep):
            sys.modules.pop(self.modules.pop(pid), None)
        self.registrations = {pid: self.registrations[pid] for pid in keep}

    async def refresh(self):
        registry = self.application.plugins
        keep = {pid for pid, registration in self.registrations.items()
                if registry.registrations.get(pid) is registration}
        await self.dispose(keep)
        self.registrations = registry.registrations
        self.generation = registry.generation
        for pid, path, factory_name in registry.host_specs:
            if pid in keep:
                continue
            instance = None
            try:
                name = 'plugin_host_' + uuid.uuid4().hex
                spec = importlib.util.spec_from_file_location(name, path)
                module = importlib.util.module_from_spec(spec)
                self.modules[pid] = name
                sys.modules[name] = module
                spec.loader.exec_module(module)
                factory = getattr(module, factory_name)
                instance = factory(self.application)
                if not all(inspect.iscoroutinefunction(getattr(instance, method, None)) for method in ('start', 'stop')):
                    raise ValueError('Plugin host must implement async start/stop')
                # Include partially started instances in cleanup even on cancellation.
                self.instances.append((pid, instance))
                async with asyncio.timeout(15):
                    await instance.start()
                self.status[pid] = {'state': 'running'}
                LOG.info('插件宿主已启动 plugin=%s', pid)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.status[pid] = {'state': 'failed', 'error': type(exc).__name__}
                LOG.error('插件宿主启动失败 plugin=%s error=%s', pid, type(exc).__name__)
                if self.instances and self.instances[-1] == (pid, instance):
                    self.instances.pop()
                    try:
                        async with asyncio.timeout(10):
                            await instance.stop()
                    except Exception:
                        LOG.error('插件宿主启动失败后的清理失败 plugin=%s', pid)
                sys.modules.pop(self.modules.pop(pid, ''), None)
        order = {spec[0]: i for i, spec in enumerate(registry.host_specs)}
        self.instances.sort(key=lambda pair: order[pair[0]])

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        await self.dispose()
        self.generation = None
