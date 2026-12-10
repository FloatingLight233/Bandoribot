from pathlib import Path
import time
from core.config import ConfigManager
from core.contracts import Receipt
from core.kernel import Kernel
from core.plugins import PluginManager
from core.services.storage import SQLiteStore
from core.services.persona import PersonaRegistry
from core.services.subject_profiles import SubjectProfiles
from core.services.llm import ModelRouter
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


async def local_sender(part, ctx, index):
    # Delivery is to the local mailbox persisted by S10, not to a remote IM user.
    return Receipt(part.channel, ctx.turn_id + ':' + str(index), 'delivered', time.time())


class Application:
    def __init__(self, root, config_path=None, db_path=None, router=None, senders=None):
        self.root = Path(root)
        self.config = ConfigManager(config_path or self.root / 'config.yaml')
        self.store = SQLiteStore(db_path or self.root / 'data' / 'chatbot.sqlite3',
                                 self.config.values['memory']['migration_default_importance'])
        self.personas = PersonaRegistry(self.root / 'personas')
        self.subject_profiles = SubjectProfiles(self.root / 'data' / 'subject_profiles')
        self.plugins = PluginManager(self.root / 'plugins', self.config.values['compat']['plugin_api_version'])
        self.plugins.reload(self.config.values['plugins'])
        router=router or ModelRouter()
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
        self.worker=BackgroundWorker(self)
        self.initiative=InitiativeScheduler(self)
        self.started=False
        self.management=Management(self)
        self.hosts = PluginHosts(self)

    async def start(self):
        if self.started:return
        self.started=True
        # Approvals never survive process restart as implicit authorization.
        self.store.expire_approvals()
        await self.mcp.refresh(self.config.values['mcp']['servers'])
        self.worker.start();self.initiative.start()
        try:
            await self.hosts.start()
        except BaseException:
            await self.stop()
            raise

    async def stop(self):
        await self.hosts.stop()
        await self.initiative.stop();await self.worker.stop();await self.mcp.close();self.started=False

    def update_config(self, values):
        # Validate all dependent registries before replacing the effective configuration.
        from core.plugins import PluginManager
        checked = self.config.validate(self.config.prepare_update(values))
        self.personas.reload()
        self.personas.resolve(checked['persona']['default'])
        candidate = PluginManager(self.root / 'plugins', checked['compat']['plugin_api_version'])
        candidate.reload(checked['plugins'])
        if checked['memory']['backend']=='provider':
            self.memory.backend(checked['memory'],candidate.capabilities)
        self.config.save(checked)
        candidate.generation = self.plugins.generation + 1
        self.plugins = candidate
        self.kernel.plugins = candidate
        self.store.audit('config.update', {'generation': self.config.generation})
        event('配置已更新', generation=self.config.generation, providers=len(self.config.values['llm']['providers']))

    def close(self):
        self.memory.close()
        self.store.close()
