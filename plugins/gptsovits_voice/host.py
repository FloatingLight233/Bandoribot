"""Start services only during the application lifecycle, never config validation."""
import asyncio
from pathlib import Path
from core.services.plugin_resources import shared_lock, core_id

class Host:
    def __init__(self, application):
        self.application = application
        self.plugin = None
        self.cleanup_task = None
        self.monitor_task = None

    async def start(self):
        # Hook bound methods close over the same registered plugin instance.
        for hook in self.application.plugins.hooks:
            if hook.plugin_id == "gptsovits_voice" and hook.stage == "ingress":
                for cell in hook.fn.__closure__ or ():
                    value = cell.cell_contents
                    if hasattr(value, "start_service_if_needed"):
                        self.plugin = value
                        # Native GSV weights are global to a service. All cores
                        # sharing this workspace must serialize weight switch + TTS.
                        self.plugin._synth_workspace = getattr(self.application, 'workspace', None)
                        self.plugin.start_service_if_needed()
                        self.monitor_task = asyncio.create_task(self.monitor_service(), name="gsv-service-monitor")
                        if self.plugin.settings.auto_cleanup_audio:
                            self.cleanup_task = asyncio.create_task(self.cleanup_loop(), name="gsv-audio-cleanup")
                        return
        raise RuntimeError("GPT-SoVITS hooks are unavailable")

    async def monitor_service(self):
        while True:
            self.plugin.check_service_exit()
            await asyncio.sleep(1)

    async def cleanup_loop(self):
        while True:
            try:
                self.plugin.cleanup_expired_audio()
            except Exception as exc:
                self.plugin._log(f"过期音频清理失败：{type(exc).__name__}", "WARNING")
            await asyncio.sleep(60)

    async def stop(self):
        if self.monitor_task is not None:
            self.monitor_task.cancel()
            await asyncio.gather(self.monitor_task, return_exceptions=True)
            self.monitor_task = None
        if self.cleanup_task is not None:
            self.cleanup_task.cancel()
            await asyncio.gather(self.cleanup_task, return_exceptions=True)
            self.cleanup_task = None
        if self.plugin is not None:
            tasks = list(self.plugin._tasks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self.plugin = None
        # The GSV process is reused on reload; its output remains in gsv_service.log.

def create_host(application):
    return Host(application)
