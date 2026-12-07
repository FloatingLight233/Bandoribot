from types import SimpleNamespace
import pytest
from core.hosts import PluginHosts
from core.plugins import PluginManager


@pytest.mark.asyncio
async def test_generic_hosts_order_reload_failure_cleanup(tmp_path):
    module = tmp_path / 'host.py'
    module.write_text('''
class Host:
    def __init__(self, app): self.app = app
    async def start(self): self.app.events.append('start')
    async def stop(self): self.app.events.append('stop')
def create(app): return Host(app)
def broken(app): raise ValueError('private details')
''', 'utf-8')
    registry = SimpleNamespace(generation=1, host_specs=(('one',module,'create'),('bad',module,'broken'),('two',module,'create')))
    app = SimpleNamespace(plugins=registry, events=[])
    hosts = PluginHosts(app)
    await hosts.start()
    try:
        assert hosts.status['bad'] == {'state':'failed','error':'ValueError'}
        assert [p for p,_ in hosts.instances] == ['one','two']
        registry.generation = 2
        registry.host_specs = ()
        await hosts.refresh()
        assert app.events == ['start','start','stop','stop']
    finally:
        await hosts.stop()
    assert hosts.task is None and not hosts.instances


def test_host_entry_cannot_escape_plugin(tmp_path):
    root = tmp_path / 'plugins'
    plugin = root / 'bad'
    plugin.mkdir(parents=True)
    (tmp_path / 'outside.py').write_text('def create(app): pass', 'utf-8')
    (plugin / 'plugin.py').write_text('def register(ctx): pass', 'utf-8')
    (plugin / 'manifest.yaml').write_text('''
id: bad
version: 1.0.0
api_version: 1
entry: plugin.py:register
host_entry: ../../outside.py:create
''', 'utf-8')
    with pytest.raises(ValueError, match='host entry path'):
        PluginManager(root).reload({'bad':{'enabled':True}})
