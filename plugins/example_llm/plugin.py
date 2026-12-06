from core.contracts import LLMResponse


def register(ctx):
    model = ctx.get_plugin_config('model', 'example')
    reply = ctx.get_plugin_config('reply', '示例插件已替换 S6。')

    @ctx.hook('llm.invoke', 'replace', priority=100)
    async def generate(packet, frame):
        return LLMResponse(reply, model=model, usage={'prompt_tokens': 0, 'completion_tokens': 0})
