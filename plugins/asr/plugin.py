"""Public facade; the trusted host owns devices and background work."""


class VoiceInput:
    service = None

    def ready(self):
        if self.service is None or not self.service.active:
            raise ValueError('语音输入宿主尚未启动')
        return self.service

    async def transcribe(self, audio, *, request_id='', language=None):
        return await self.ready().transcribe(audio, request_id=request_id, language=language)

    async def pause(self, owner, reason='播放语音'):
        return self.ready().pause(owner, reason)

    async def resume(self, token):
        return self.ready().resume(token)

    def status(self):
        return self.ready().status()


def register(ctx):
    voice = VoiceInput()
    ctx.provide('expression:asr', lambda: voice)
