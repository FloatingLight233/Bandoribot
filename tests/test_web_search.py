import asyncio
from copy import deepcopy
from types import SimpleNamespace

from core.config import DEFAULTS, normalize_legacy
from core.contracts import LLMResponse, PromptPacket
from core.services.llm import ModelRouter
from core.services.tools import Agent, ToolRegistry, advertised_tools
from core.services.prompt_budget import SEARCH_GUIDANCE


def test_search_round():
    config = deepcopy(DEFAULTS)
    ctx = SimpleNamespace(config=SimpleNamespace(values=config), state={}, trace=[], turn_id="test")
    runtime = SimpleNamespace(mcp=SimpleNamespace(sessions={}))
    runtime.tools = ToolRegistry(runtime)
    providers = config["llm"]["providers"]
    providers.append(dict(id="chat", model="chat"))
    assert "web_search" not in advertised_tools(runtime, ctx)[0]
    providers.insert(0, dict(id="search", model="search", roles=["search"]))
    assert "web_search" in advertised_tools(runtime, ctx)[0]
    requests = []

    async def generate(request, endpoint, timeout):
        requests.append(request)
        if len(requests) == 1:
            return LLMResponse("", tool_calls=({"id":"s", "type":"function", "function":{
                "name":"web_search", "arguments":'{"query":"forecast"}'}},))
        return LLMResponse("sunny" if request.model == "search" else "done")

    runtime.agent = Agent(runtime, ModelRouter(real=SimpleNamespace(generate=generate)))
    packet = PromptPacket("", ({"role":"user","content":"private chat"},), (), "test")
    assert asyncio.run(runtime.agent.generate(packet, ctx)).text == "done"
    assert [r.model for r in requests] == ["chat", "search", "chat"]
    assert not requests[1].tools and "private chat" not in str(requests[1].messages)
    assert requests[1].messages[-1]["content"] == "forecast"
    assert "sunny" in requests[2].messages[-1]["content"]
    assert SEARCH_GUIDANCE not in requests[1].messages[0]["content"]
    for request in (requests[0], requests[2]):
        assert request.messages[0]["content"].count(SEARCH_GUIDANCE) == 1

    runtime.tools.failures["web_search"] = (3, float("inf"))
    asyncio.run(runtime.agent.generate(packet, ctx))
    assert requests[-1].messages == packet.messages
    assert all(t["function"]["name"] != "web_search" for t in requests[-1].tools)
    runtime.tools.failures.clear()
    config["tools"]["enabled"] = False
    asyncio.run(runtime.agent.generate(packet, ctx))
    assert requests[-1].messages == packet.messages


def test_native_search_routing():
    config = deepcopy(DEFAULTS)
    config["llm"]["providers"] = [
        dict(id="chat", model="deepseek-flash", roles=["main", "auxiliary", "search"]),
        dict(id="web", model="deepseek-flash", roles=["search"]),
    ]
    config = normalize_legacy(config)
    chat, web = config["llm"]["providers"]
    assert chat["native_search"] and chat["roles"] == ["main", "auxiliary"]
    assert web["roles"] == ["search"]
    ctx = SimpleNamespace(config=SimpleNamespace(values=config), state={}, trace=[], turn_id="test")
    requests = []

    async def generate(request, endpoint, timeout):
        requests.append((endpoint["id"], request.tools))
        assert ("response_format" in request.params) == (not request.tools)
        assert (SEARCH_GUIDANCE in request.messages[0]["content"]) == (len(requests) == 1)
        return LLMResponse("done")

    router = ModelRouter(real=SimpleNamespace(generate=generate))
    packet = PromptPacket("", ({"role":"user","content":"forecast"},), (), "test",
                          generation_params={"response_format":{"type":"json_object"}})
    local = {"type":"function", "function":{"name":"calculate"}}
    search = {"type":"function", "function":{"name":"web_search"}}
    native = {"type":"deepseek_web_search"}
    asyncio.run(router.generate(packet, ctx, tools=(local, search)))
    asyncio.run(router.generate(packet, ctx, role="auxiliary"))
    asyncio.run(router.generate(packet, ctx, role="search"))
    assert requests == [("chat", (local, native)), ("chat", ()), ("web", (native,))]


def test_search_prompt_rebuilt_on_failover():
    config = deepcopy(DEFAULTS)
    config["llm"]["providers"] = [
        dict(id="first", model="a", roles=["main"], native_search=True),
        dict(id="backup", model="b", roles=["main"]),
        dict(id="web", model="c", roles=["search"]),
    ]
    ctx = SimpleNamespace(config=SimpleNamespace(values=config), state={}, trace=[], turn_id="test")
    messages = ({"role":"system","content":"persona"}, {"role":"user","content":"hello"})
    packet = PromptPacket("persona", messages, (), "test")
    search = {"type":"function", "function":{"name":"web_search"}}
    requests = []

    async def generate(request, endpoint, timeout):
        requests.append(request)
        if endpoint["id"] == "first":
            raise TimeoutError()
        return LLMResponse("done")

    for tools, blocked in [((search,), False), ((), False), ((search,), True)]:
        router = ModelRouter(real=SimpleNamespace(generate=generate))
        if blocked:
            router.blacklist["web"] = float("inf")
        asyncio.run(router.generate(packet, ctx, tools=tools))
        first, backup = requests[-2:]
        assert first.messages[0]["content"] == "persona" + SEARCH_GUIDANCE
        assert backup.messages == (first.messages if tools and not blocked else packet.messages)
        assert backup.tools == (() if blocked else tools)
        assert packet.messages[0]["content"] == "persona"
