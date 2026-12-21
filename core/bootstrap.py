from pathlib import Path
import time
import uuid
from core.config import ConfigManager
from core.contracts import Receipt
from core.kernel import Kernel
from core.plugins import PluginManager
from core.services.storage import SQLiteStore
from core.services.persona import PersonaRegistry
from core.services.subject_profiles import SubjectProfiles
from core.services.llm import ModelRouter
from core.services.media import MediaService
from core.services.plugin_services import PluginServices
from core.stages import DefaultStages
from core.observability import event
from core.services.identity import IdentityService
from core.services.memory import MemoryService
from core.services.relationship import RelationshipService
from core.services.auxiliary import AuxiliaryModels
from core.services.background import BackgroundWorker
from core.services.tools import Agent, ToolRegistry, ApprovalManager
from core.services.mcp import MCPManager
from core.services.proactive import InitiativeScheduler
from core.services.management import Management
from core.hosts import PluginHosts
from core.services.tasks import TaskService
from core.services.commands import CommandService


async def local_sender(part, ctx, index):
    # Delivery is to the local mailbox persisted by S10, not to a remote IM user.
    return Receipt(part.channel, ctx.turn_id + ':' + str(index), 'delivered', time.time())


local_sender.supports_attachments = True


class Application:
    def __init__(self, root, config_path=None, db_path=None, router=None, senders=None,
                 *, workspace=None, core_id='default'):
        self.root = Path(root)
        self.workspace, self.core_id = workspace, core_id
        self.run_id = None
        self.web_tasks, self.web_results = {}, {}
        self.saving_config = False
        self.config = (workspace.config.view(core_id) if workspace else
                       ConfigManager(config_path or self.root / 'config.yaml'))
        self.plugin_settings = self.config.values['plugins']
        self.run_root = self.root / 'data'
        if workspace and core_id != 'default':
            self.run_root = self.run_root / 'cores' / core_id
        self.store = SQLiteStore(db_path or self.root / 'data' / 'chatbot.sqlite3',
                                 self.config.values['memory']['migration_default_importance'],
                                 core_id=core_id if workspace else None)
        self.personas = PersonaRegistry(self.root / 'personas')
        self.subject_profiles = SubjectProfiles(self.root / 'data' / 'subject_profiles')
        self.plugins = PluginManager(self.root / 'plugins', self.config.values['compat']['plugin_api_version'])
        self.plugins.reload(self.config.values['plugins'])
        router=router or ModelRouter()
        router.usage = self.store.usage
        self.media = MediaService(self.root / 'data' / 'media', router, lambda: self.plugins.capabilities)
        self.services = PluginServices(self, router)
        self.identity=IdentityService(self.store)
        self.memory=MemoryService(self.store,lambda:self.plugins)
        self.relationships=RelationshipService(self.store)
        self.aux=AuxiliaryModels(router)
        self.mcp=MCPManager()
        self.approvals=ApprovalManager(self.store)
        self.tools=ToolRegistry(self)
        self.agent=Agent(self,router)
        self.defaults = DefaultStages(self.store, self.personas, router,
                                      {'web': local_sender, 'cli': local_sender, **(senders or {})},self)
        self.kernel = Kernel(self.defaults.specs(), self.config, self.plugins, self.personas, self.store, self.defaults.guard,self.identity,self.subject_profiles)
        self.kernel.media = self.media
        self.kernel.trace_root = self.root / 'data' / 'trace'
        self.kernel.trace_root.mkdir(parents=True, exist_ok=True)
        self.plugin_revision = uuid.uuid4().hex
        self.prompt_revision = uuid.uuid4().hex
        self.kernel.live_prompts = {}
        def publish_prompt(turn_id, packet, request, *, role, purpose):
            if purpose != 'reply' or role != 'main':
                return
            from core.contracts import plain
            from core.services.prompt_layout import structure
            self.kernel.live_prompts.pop(turn_id, None)
            self.kernel.live_prompts[turn_id] = {**plain(packet), 'messages': plain(request.messages),
                'tools': plain(request.tools), 'params': plain(request.params), 'is_demo': request.model == 'fake',
                'structure': structure(request.messages, packet.sections, request.tools)}
            self.prompt_revision = uuid.uuid4().hex
            while len(self.kernel.live_prompts) > 100:
                self.kernel.live_prompts.pop(next(iter(self.kernel.live_prompts)))
        router.publish = publish_prompt
        self.worker=BackgroundWorker(self)
        self.initiative=InitiativeScheduler(self)
        self.kernel.initiative = self.initiative
        self.started=False
        self.management=Management(self)
        self.hosts = PluginHosts(self)
        self.tasks = TaskService(self)
        self.tasks.validate_extensions()
        self.store.task_service = self.tasks
        self.commands = CommandService(self)
        self.kernel.commands = self.commands
        self.services.tasks = self.tasks

    async def start(self):
        if self.started:return
        self.started=True
        # Approvals never survive process restart as implicit authorization.
        self.store.expire_approvals()
        await self.mcp.refresh(self.config.values['mcp']['servers'])
        self.worker.start();self.initiative.start()
        try:
            await self.hosts.start()
            await self.tasks.start()
        except BaseException:
            await self.stop()
            raise

    async def stop(self):
        await self.tasks.stop()
        await self.hosts.stop()
        await self.initiative.stop();await self.worker.stop();await self.mcp.close();self.started=False

    def prepare_plugins(self, checked, *, force_reload=False, plugin_id=None):
        self.personas.reload()
        self.personas.resolve(checked['persona']['default'])
        candidate = PluginManager(self.root / 'plugins', checked['compat']['plugin_api_version'])
        settings = checked['plugins']
        changed = {pid for pid in self.plugin_settings.keys() | settings.keys()
                   if self.plugin_settings.get(pid) != settings.get(pid)}
        if plugin_id:
            changed.add(plugin_id)
        previous = None if force_reload or candidate.api_version != self.plugins.api_version else self.plugins
        candidate.reload(settings, previous=previous, changed=changed)
        CommandService.validate(candidate.capabilities)
        self.tasks.validate_extensions(candidate.capabilities)
        if checked['memory']['backend']=='provider':
            self.memory.backend(checked['memory'],candidate.capabilities)
        return candidate

    def install_plugins(self, candidate):
        candidate.generation = self.plugins.generation + 1
        for pid, registration in candidate.registrations.items():
            if self.plugins.registrations.get(pid) is registration:
                failures = self.kernel.failures.get((self.plugins.generation, pid))
                if failures:
                    self.kernel.failures[candidate.generation, pid] = failures
        candidate.activate()
        self.plugins = candidate
        self.plugin_revision = uuid.uuid4().hex
        self.kernel.plugins = candidate
        self.plugin_settings = self.config.values['plugins']

    def update_config(self, values, *, force_reload=False, expected_revision=None, plugin_id=None):
        checked = self.config.validate(self.config.prepare_update(values))
        candidate = self.prepare_plugins(checked, force_reload=force_reload, plugin_id=plugin_id)
        reload_needed = force_reload or plugin_id or not self.workspace or self.plugin_settings != checked['plugins']
        self.saving_config = True
        try:
            if self.workspace:
                self.config.save(checked, expected_revision=expected_revision)
            else:
                self.config.save(checked)
        finally:
            self.saving_config = False
        if reload_needed:
            self.install_plugins(candidate)
        self.store.audit('config.update', {'generation': self.config.generation})
        event('配置已更新', generation=self.config.generation, providers=len(self.config.values['llm']['providers']))

    def close(self):
        self.memory.close()
        self.store.close()
