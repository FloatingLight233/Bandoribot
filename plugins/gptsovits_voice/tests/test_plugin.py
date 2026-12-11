r"""Focused tests for the standalone gptsovits_voice plugin.

Run from the Bandoribot project root:

    $env:PYTHONDONTWRITEBYTECODE = "1"
    .\.venv\Scripts\python.exe -m pytest plugins/gptsovits_voice/tests -q -p no:cacheprovider

The DSH shell sandbox denies writes below Bandoribot/, so the tests use
GSV_TEST_ROOT (or the plugin directory's .test-tmp) instead of pytest's
tmp_path for all runtime output.
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace
import uuid
import wave

import httpx
import pytest
import yaml

from core.plugins import PluginManager
from core.sdk import PluginContext


PLUGIN_DIR = Path(__file__).resolve().parents[1]
PLUGIN_FILE = PLUGIN_DIR / "plugin.py"
MANIFEST = yaml.safe_load((PLUGIN_DIR / "manifest.yaml").read_text("utf-8"))
SCHEMA = json.loads((PLUGIN_DIR / "config.schema.json").read_text("utf-8"))
TEST_ROOT = Path(
    os.environ.get(
        "GSV_TEST_ROOT",
        str(PLUGIN_DIR.parent / ".test-tmp" / "gptsovits_voice"),
    )
)
TEST_ROOT.mkdir(parents=True, exist_ok=True)


def load_plugin_module():
    spec = importlib.util.spec_from_file_location(
        "gptsovits_voice_plugin_under_test", PLUGIN_FILE
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PLUGIN = load_plugin_module()


def default_config(**overrides):
    config = {
        key: definition.get("default")
        for key, definition in SCHEMA["properties"].items()
    }
    config.update(
        auto_start_gsv=False,
        ref_audio_path=str(TEST_ROOT / "reference.wav"),
        channels="qq",
        whitelist_groups="123",
        output_dir=str(TEST_ROOT / uuid.uuid4().hex),
    )
    config.update(overrides)
    return config


def make_plugin(**overrides):
    config = default_config(**overrides)
    ctx = PluginContext("gptsovits_voice", config, MANIFEST["attach"], {})
    plugin = PLUGIN.register(ctx)
    plugin._port_open = lambda: True
    return plugin, ctx


def wav_bytes(seconds: float = 0.1, rate: int = 16000) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))
    return output.getvalue()


AUDIO = wav_bytes()


def raw_message(
    *,
    channel="qq",
    conversation_type="group",
    conversation_id="123",
    user_id="42",
    tenant_id="default",
    message_id="m1",
):
    return SimpleNamespace(
        tenant_id=tenant_id,
        channel=channel,
        conversation_type=conversation_type,
        conversation_id=conversation_id,
        user_id=user_id,
        message_id=message_id,
    )


def frame(turn_id="t1", trace_id="trace-1"):
    return SimpleNamespace(turn_id=turn_id, trace_id=trace_id)


def delivery_plan(text="今天一起玩吧。"):
    return SimpleNamespace(parts=(SimpleNamespace(text=text, channel="qq"),))


def install_transport(monkeypatch, handler):
    real_client = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(PLUGIN.httpx, "AsyncClient", factory)


async def run_hooks(plugin, ctx, *, text="今天一起玩吧。", raw=None, turn_id="t1", voice=""):
    hooks = {hook.stage: hook for hook in ctx.hooks}
    await hooks["ingress"].fn(raw or raw_message(), frame(turn_id))
    if plugin.settings.translate_enabled:
        from core.contracts import PromptPacket, LLMResponse
        packet = PromptPacket("system", ({"role":"system", "content":"system"}, {"role":"user", "content":"hi"}), (), "")
        hook = next(h for h in ctx.hooks if h.stage == "prompt.compile")
        await hook.fn(packet, frame(turn_id))
        response = plugin.extract_core_translation(LLMResponse(json.dumps({"reply":text,"voice_translation":voice}, ensure_ascii=False)), frame(turn_id))
        text = response.text
    await hooks["delivery"].fn(delivery_plan(text), frame(turn_id))
    await plugin.wait_idle()


@pytest.mark.asyncio
async def test_audio_handoff_preserves_newer_indexes_and_cleans_files(monkeypatch):
    install_transport(monkeypatch, lambda request: httpx.Response(200, content=AUDIO))
    plugin, ctx = make_plugin(channels='napcatqq')
    assert ctx.capability('expression:gsv_audio')() is plugin
    await run_hooks(plugin,ctx,text='第一条',raw=raw_message(channel='napcatqq'),turn_id='first')
    first = await plugin.wait_audio('first')
    await run_hooks(plugin,ctx,text='第二条',raw=raw_message(channel='napcatqq'),turn_id='second')
    second = await plugin.wait_audio('second')
    assert first['core_conversation_key'] == '["default","napcatqq","group","group:123",null]'
    plugin.release_audio(first)
    assert not Path(first['absolute_file']).exists()
    assert read_latest(plugin)['turn_id'] == 'second'
    assert Path(second['absolute_file']).exists()
    plugin.release_audio(second)
    assert not list(plugin.settings.audio_dir.glob('*.wav'))
    assert not list(plugin.settings.audio_dir.glob('*.json'))
    assert not plugin.settings.latest_json.exists()
    assert not list(plugin.settings.by_conversation_dir.glob('*'))


@pytest.mark.asyncio
async def test_abandoned_wait_does_not_cancel_synthesis_and_cleans_late_result(monkeypatch):
    gate = asyncio.Event()
    async def handler(request):
        await gate.wait()
        return httpx.Response(200, content=AUDIO)
    install_transport(monkeypatch,handler)
    plugin, ctx = make_plugin()
    plugin.remember_ingress(raw_message(),frame('late'))
    plugin.on_delivery(delivery_plan('稍后生成'),frame('late'))
    with pytest.raises(TimeoutError):
        await plugin.wait_audio('late',.01)
    assert not plugin._audio_jobs['late'].cancelled()
    plugin.discard_audio('late')
    gate.set()
    await plugin.wait_idle()
    await asyncio.sleep(0)
    assert not list(plugin.settings.audio_dir.glob('*.wav'))
    assert not plugin.settings.latest_json.exists()


def read_latest(plugin):
    return json.loads(plugin.settings.latest_json.read_text("utf-8"))


@pytest.fixture(scope="session", autouse=True)
def cleanup_test_root():
    yield
    shutil.rmtree(TEST_ROOT, ignore_errors=True)


@pytest.mark.asyncio
async def test_generates_wav_and_writes_consumer_index(monkeypatch):
    captured = {}

    async def handler(request):
        if request.url.path.endswith("/chat/completions"):
            raise AssertionError("translation must be off")
        captured["url"] = str(request.url)
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, content=AUDIO)

    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin()

    await run_hooks(plugin, ctx, text="今天一起玩吧。")

    record = read_latest(plugin)
    assert captured["url"].endswith("/tts")
    assert captured["payload"]["text"] == "今天一起玩吧。"
    assert captured["payload"]["text_lang"] == "all_zh"
    assert captured["payload"]["streaming_mode"] is False
    assert "gpt_weights_path" not in captured["payload"]
    assert Path(record["absolute_file"]).read_bytes() == AUDIO
    assert not Path(record["file"]).is_absolute()
    assert record["conversation_id"] == "123"
    assert record["conversation_key"] == "default:qq:group:123"
    assert record["translated"] is False
    assert record["text_lang"] == "all_zh"
    assert record["wav"]["duration_seconds"] == pytest.approx(0.1, abs=0.01)
    assert (plugin.settings.output_dir / "index.jsonl").is_file()
    assert plugin.settings.latest_txt.read_text("utf-8") == record["file"]
    assert plugin.settings.latest_absolute_txt.read_text("utf-8") == record["absolute_file"]
    assert record["project_relative_file"].endswith(".wav")
    assert plugin.settings.latest_relative_txt.read_text("utf-8") == record["project_relative_file"]
    conversation_txt = [
        path
        for path in plugin.settings.by_conversation_dir.glob("*.txt")
        if not path.name.endswith(".absolute.txt")
    ]
    assert conversation_txt and conversation_txt[0].read_text("utf-8") == record["file"]
    conversation_absolute_txt = list(plugin.settings.by_conversation_dir.glob("*.absolute.txt"))
    assert conversation_absolute_txt and conversation_absolute_txt[0].read_text("utf-8") == record["absolute_file"]
    conversations = json.loads(
        (plugin.settings.output_dir / "conversations.json").read_text("utf-8")
    )
    assert "default:qq:group:123" in conversations
    assert Path(conversations["default:qq:group:123"]["absolute_record_file"]).is_file()


@pytest.mark.asyncio
async def test_model_selection_uses_native_endpoints(monkeypatch):
    captured = {"models": []}

    async def handler(request):
        if request.method == 'GET':
            captured['models'].append((request.url.path, request.url.params['weights_path']))
            return httpx.Response(200, json={'message':'success'})
        captured["path"] = request.url.path
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, content=AUDIO)

    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(
        gpt_weights_path="GPT_weights/voice.ckpt",
        sovits_weights_path="SoVITS_weights/voice.pth",
    )

    await run_hooks(plugin, ctx, text="测试")

    assert captured["path"] == "/tts"
    assert captured['models'] == [('/set_sovits_weights','SoVITS_weights/voice.pth'),('/set_gpt_weights','GPT_weights/voice.ckpt')]
    assert 'gpt_weights_path' not in captured['payload']
    assert captured["payload"]["text_lang"] == "all_zh"


@pytest.mark.asyncio
async def test_single_model_path_is_rejected_without_http(monkeypatch):
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(200, content=AUDIO)

    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(gpt_weights_path="GPT_weights/voice.ckpt")

    await run_hooks(plugin, ctx)

    assert calls == []
    assert not plugin.settings.latest_json.exists()


@pytest.mark.asyncio
async def test_whitelist_skips_unlisted_group(monkeypatch):
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(200, content=AUDIO)

    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin()

    await run_hooks(plugin, ctx, raw=raw_message(conversation_id="999"))

    assert calls == []
    assert not plugin.settings.latest_json.exists()


@pytest.mark.asyncio
async def test_private_whitelist(monkeypatch):
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(200, content=AUDIO)

    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(whitelist_groups="", whitelist_users="42")

    await run_hooks(
        plugin,
        ctx,
        raw=raw_message(conversation_type="private", conversation_id="private:42", user_id="42"),
    )

    assert len(calls) == 1


@pytest.mark.asyncio
async def test_translation_uses_target_language(monkeypatch):
    captured = {}

    async def handler(request):
        if request.url.path.endswith("/chat/completions"):
            captured["translate_payload"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "「こんにちは」"}}]},
            )
        captured["tts_payload"] = json.loads(request.content)
        return httpx.Response(200, content=AUDIO)

    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(
        translate_enabled=True,
        translate_language="日语",
        translate_api_base="http://translate.test/v1",
        translate_model="translator",
        translate_api_key="test-key",
    )

    await run_hooks(plugin, ctx, text="今天一起玩吧。", voice="こんにちは")

    assert "translate_payload" not in captured
    assert captured["tts_payload"]["text"] == "こんにちは"
    assert captured["tts_payload"]["text_lang"] == "all_ja"
    record = read_latest(plugin)
    assert record["translated"] is True
    assert record["translate_note"] == "日语"


@pytest.mark.asyncio
async def test_translation_failure_falls_back_to_original(monkeypatch):
    captured = {}

    async def handler(request):
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(500, text="upstream error")
        captured["tts_payload"] = json.loads(request.content)
        return httpx.Response(200, content=AUDIO)

    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(
        translate_enabled=True,
        translate_language="日语",
        translate_api_base="http://translate.test/v1",
        translate_model="translator",
        translate_api_key="test-key",
    )

    await run_hooks(plugin, ctx, text="今天一起玩吧。")

    assert captured["tts_payload"]["text"] == "今天一起玩吧。"
    assert captured["tts_payload"]["text_lang"] == "all_zh"
    assert read_latest(plugin)["translated"] is False


@pytest.mark.asyncio
async def test_translation_skipped_when_text_already_target(monkeypatch):
    calls = []

    async def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, content=AUDIO)

    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(
        translate_enabled=True,
        translate_language="日语",
        translate_api_base="http://translate.test/v1",
        translate_model="translator",
        translate_api_key="test-key",
    )

    await run_hooks(plugin, ctx, text="今日はいい天気ですね。")

    assert all(not path.endswith("/chat/completions") for path in calls)
    record = read_latest(plugin)
    assert record["text_lang"] == "all_ja"
    assert record["translate_note"] == ""


@pytest.mark.asyncio
async def test_oversized_text_is_skipped(monkeypatch):
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(200, content=AUDIO)

    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(max_text_chars=50)

    await run_hooks(plugin, ctx, text="文" * 51)

    assert calls == []


@pytest.mark.asyncio
async def test_invalid_wav_is_not_indexed(monkeypatch):
    async def handler(request):
        return httpx.Response(200, content=b"not a wav")

    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin()

    await run_hooks(plugin, ctx)

    assert not plugin.settings.latest_json.exists()


def test_detect_text_language_cases():
    cases = (
        ("今天一起玩吧。", "all_zh"),
        ("今日はいい天気ですね。", "all_ja"),
        ("Hello world!", "en"),
        ("오늘 날씨 좋네요!", "all_ko"),
        ("中文「ありがとう」中文中文", "all_zh"),
        ("中文 hello", "all_zh"),
        ("日本語", "all_zh"),
        ("中文\nありがとう\nありがとう", "all_ja"),
        ("😀 123 ! \t\n", "all_zh"),
        ("ｶﾀｶﾅ", "all_ja"),
    )
    for text, expected in cases:
        assert PLUGIN.detect_text_language(text)[0] == expected


def test_clean_reply_text():
    text = "**你好** `code` https://example.test/a <split> 再见"
    cleaned = PLUGIN.clean_reply_text(text)
    assert "**" not in cleaned
    assert "`" not in cleaned
    assert "https://" not in cleaned
    assert "<split>" not in cleaned
    assert "你好" in cleaned and "再见" in cleaned


def test_tts_endpoint_normalisation():
    assert PLUGIN.tts_endpoint("http://127.0.0.1:9880/tts").endswith("/tts")
    assert PLUGIN.tts_endpoint("http://127.0.0.1:9880").endswith("/tts")
    assert PLUGIN.tts_endpoint("http://proxy.test/api/tts?key=demo") == "http://proxy.test/api/tts?key=demo"


def test_relative_gsv_command_and_config_copy():
    plugin, _ = make_plugin()
    gsv_root = plugin.settings.output_dir / "fake-gsv"
    (gsv_root / "runtime").mkdir(parents=True)
    python_path = gsv_root / "runtime" / "python.exe"
    python_path.write_bytes(b"")
    (gsv_root / "api_v2.py").write_text("# fake\n", encoding="utf-8")
    source_config = gsv_root / "tts_infer.yaml"
    source_config.write_text("custom:\n  version: v2ProPlus\n", encoding="utf-8")

    relative_gsv = os.path.relpath(gsv_root, plugin.settings.root)
    plugin, _ = make_plugin(
        gsv_path=relative_gsv,
        gsv_config_path="tts_infer.yaml",
        output_dir=str(plugin.settings.output_dir),
    )

    built = plugin._server_command()
    assert built is not None
    command, cwd = built
    assert cwd == gsv_root.resolve()
    assert command[0] == str(python_path.resolve())
    assert command[1] == str((gsv_root / "api_v2.py").resolve())
    assert command[2:4] == ["-a", "127.0.0.1"]
    assert command[4:6] == ["-p", "9880"]
    copied_config = Path(command[-1])
    assert copied_config == plugin.settings.server_dir / "tts_infer.yaml"
    assert copied_config.read_text("utf-8") == source_config.read_text("utf-8")


def test_relative_ref_audio_resolves_against_bot_root():
    plugin, _ = make_plugin()
    template = plugin.settings.output_dir / "template.mp3"
    template.write_bytes(b"fake audio")
    relative_template = os.path.relpath(template, plugin.settings.root)

    plugin, _ = make_plugin(ref_audio_path=relative_template)
    assert plugin.settings.ref_audio_path == template.resolve()


def test_plugin_manager_loads_manifest():
    config = default_config()
    manager_root = TEST_ROOT / f"manager-{uuid.uuid4().hex}"
    shutil.copytree(PLUGIN_DIR, manager_root / "gptsovits_voice")
    manager = PluginManager(manager_root)
    manager.reload({"gptsovits_voice": {"enabled": True, "config": config}})
    item = next(item for item in manager.items if item["id"] == "gptsovits_voice")
    assert item["state"] == "enabled"
    assert [(hook.stage, hook.op) for hook in manager.hooks] == [
        ("ingress", "observe"),
        ("llm.invoke", "transform"),
        ("prompt.compile", "transform"),
        ("delivery", "observe"),
    ]


def test_voice_profile_overrides_legacy_fields():
    profile = dict(gpt_weights_path="GPT_weights/a.ckpt", sovits_weights_path="SoVITS_weights/a.pth",
                   ref_audio_path="reference.wav", prompt_text="存档文本", prompt_lang="all_zh")
    plugin, _ = make_plugin(active_profile="角色A", voice_profiles={"角色A": profile}, prompt_text="旧文本")
    assert plugin.settings.prompt_text == "存档文本"
    assert plugin.settings.gpt_weights_path == profile["gpt_weights_path"]
    assert plugin.settings.prompt_lang == "all_zh"
    assert plugin.settings.active_profile == "角色A"


def test_missing_profile_is_rejected():
    with pytest.raises(ValueError, match="存档不存在"):
        make_plugin(active_profile="不存在")


def test_register_does_not_start_service(monkeypatch):
    def unexpected(self):
        raise AssertionError("register must not start services")
    monkeypatch.setattr(PLUGIN.GptsovitsVoicePlugin, "start_service_if_needed", unexpected)
    make_plugin(auto_start_gsv=True)


@pytest.mark.asyncio
async def test_wait_audio_reports_service_not_started_without_job():
    plugin, _ = make_plugin()
    plugin._port_open = lambda: False
    with pytest.raises(PLUGIN.ServiceNotStartedError, match="GSV 服务未启动") as error:
        await plugin.wait_audio("missing")
    assert error.value.code == "service_not_started"


@pytest.mark.asyncio
async def test_wait_audio_reports_service_not_started_with_pending_job():
    plugin, _ = make_plugin()
    plugin._port_open = lambda: False
    job = asyncio.create_task(asyncio.sleep(60))
    plugin._audio_jobs["pending"] = job
    try:
        with pytest.raises(PLUGIN.ServiceNotStartedError):
            await plugin.wait_audio("pending")
        assert not job.done()
    finally:
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)


@pytest.mark.asyncio
async def test_wait_audio_missing_job_when_service_available():
    plugin, _ = make_plugin()
    assert await plugin.wait_audio("missing") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("reference", ["reference/voice.wav", "/srv/gsv/reference/voice.wav", r"D:\GSV\reference\voice.wav"])
async def test_remote_gsv_preserves_server_paths_and_saves_locally(monkeypatch, reference):
    captured = {"models": []}
    async def handler(request):
        if request.method == 'GET':
            captured['models'].append((request.url.path, request.url.params['weights_path']))
            return httpx.Response(200, json={'message':'success'})
        captured["host"] = request.url.host
        captured["path"] = request.url.path
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, content=AUDIO)
    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(api_url="http://192.0.2.10:9880/tts", auto_start_gsv=True,
                             gsv_path="", ref_audio_path=reference,
                             gpt_weights_path="GPT_weights/test.ckpt",
                             sovits_weights_path="SoVITS_weights/test.pth")
    assert plugin.settings.remote_gsv
    assert not plugin.settings.auto_start_gsv
    def unexpected():
        raise AssertionError("Remote service must never launch a local process")
    monkeypatch.setattr(plugin, "_server_command", unexpected)
    plugin.start_service_if_needed()
    await run_hooks(plugin, ctx, text="远程语音测试。")
    record = read_latest(plugin)
    assert captured["host"] == "192.0.2.10"
    assert captured["path"] == "/tts"
    assert captured["payload"]["ref_audio_path"] == reference
    assert captured["models"][1] == ("/set_gpt_weights", "GPT_weights/test.ckpt")
    assert Path(record["absolute_file"]).read_bytes() == AUDIO
    assert record["template"]["ref_audio_path"] == reference
    assert record["template"]["absolute_ref_audio"] == ""
    assert record["template"]["path_scope"] == "gsv_server"
    assert record["service"]["remote"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,expired,expected", [(False, True, 0), (True, False, 0), (True, True, 1)])
async def test_cleanup_only_expired_audio(monkeypatch, enabled, expired, expected):
    async def handler(request):
        return httpx.Response(200, content=AUDIO)
    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(auto_cleanup_audio=enabled, audio_retention_minutes=1)
    await run_hooks(plugin, ctx, text="清理测试。")
    record = read_latest(plugin)
    sidecar = Path(record["absolute_record_file"])
    record["created_ts"] = 100 if expired else 999
    sidecar.write_text(json.dumps(record), encoding="utf-8")
    assert plugin.cleanup_expired_audio(now=1000) == expected
    assert Path(record["absolute_file"]).exists() == (expected == 0)
    assert sidecar.exists() == (expected == 0)
    assert plugin.settings.latest_json.exists() == (expected == 0)


@pytest.mark.asyncio
async def test_cleanup_preserves_used_audio_and_foreign_files(monkeypatch):
    async def handler(request):
        return httpx.Response(200, content=AUDIO)
    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(auto_cleanup_audio=True, audio_retention_minutes=1)
    await run_hooks(plugin, ctx, text="使用测试。")
    record = read_latest(plugin)
    sidecar = Path(record["absolute_record_file"])
    record["created_ts"] = 100
    sidecar.write_text(json.dumps(record), encoding="utf-8")
    plugin.touch_audio(record)
    assert json.loads(sidecar.read_text("utf-8"))["last_used_ts"] > 100
    assert plugin.cleanup_expired_audio() == 0
    orphan = plugin.settings.audio_dir / "foreign.wav"
    orphan.write_bytes(AUDIO)
    orphan.with_suffix(".json").write_text("{}", encoding="utf-8")
    assert plugin.cleanup_expired_audio(now=10**11) == 1
    assert orphan.exists()


@pytest.mark.asyncio
async def test_cleanup_preserves_newer_indexes(monkeypatch):
    async def handler(request):
        return httpx.Response(200, content=AUDIO)
    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(auto_cleanup_audio=True, audio_retention_minutes=1)
    await run_hooks(plugin, ctx, turn_id="old", text="旧音频。")
    old = read_latest(plugin)
    old["created_ts"] = 100
    Path(old["absolute_record_file"]).write_text(json.dumps(old), encoding="utf-8")
    await run_hooks(plugin, ctx, turn_id="new", text="新音频。")
    latest = read_latest(plugin)
    assert plugin.cleanup_expired_audio() == 1
    assert read_latest(plugin)["turn_id"] == "new"
    assert Path(latest["absolute_file"]).exists()


def test_core_translation_envelope_is_private_and_turn_scoped():
    from core.contracts import PromptPacket, LLMResponse
    plugin, ctx = make_plugin(translate_enabled=True)
    plugin.remember_ingress(raw_message(), frame("one"))
    packet = PromptPacket("system", ({"role":"system","content":"system"},{"role":"user","content":"hi"}), (), "")
    prepared = plugin.prepare_core_translation(packet, frame("one"))
    assert 'voice_translation' in prepared.system
    response = plugin.extract_core_translation(LLMResponse('{"reply":"你好","voice_translation":"こんにちは"}'), frame("one"))
    assert response.text == "你好"
    assert plugin._turn_meta['one']['core_voice_text'] == "こんにちは"
    other = LLMResponse('另一个回合')
    assert plugin.extract_core_translation(other, frame("two")) is other
    malformed = plugin.extract_core_translation(LLMResponse('{"reply":"你好", "voice_translation":'), frame("one"))
    assert malformed.text == '你好'


def test_translation_disabled_does_not_modify_main_request():
    from core.contracts import PromptPacket
    plugin, _ = make_plugin(translate_enabled=False)
    plugin.remember_ingress(raw_message(), frame("one"))
    packet = PromptPacket("system", ({"role":"system","content":"system"},), (), "")
    assert plugin.prepare_core_translation(packet, frame("one")) is packet


def test_core_command_response_bypasses_translation_protocol():
    from core.contracts import LLMResponse
    plugin, _ = make_plugin(translate_enabled=True)
    plugin.remember_ingress(raw_message(), frame("command"))
    plugin._turn_meta["command"]["core_translation_requested"] = True
    response = LLMResponse("命令执行成功", model="command")
    assert plugin.extract_core_translation(response, frame("command")) is response


@pytest.mark.parametrize("text", ["汐见萤是……", "普通回复，包含引号和换行。\n第二行。"])
def test_plain_core_reply_is_preserved_when_protocol_ignored(text):
    from core.contracts import LLMResponse
    plugin, _ = make_plugin(translate_enabled=True)
    plugin.remember_ingress(raw_message(), frame("plain"))
    plugin._turn_meta['plain']['core_translation_requested'] = True
    response = LLMResponse(text)
    assert plugin.extract_core_translation(response, frame("plain")) is response
    assert 'core_voice_text' not in plugin._turn_meta['plain']


@pytest.mark.asyncio
async def test_broken_envelope_does_not_synthesize_error_message():
    from core.contracts import LLMResponse
    plugin, _ = make_plugin(translate_enabled=True)
    plugin.remember_ingress(raw_message(), frame("broken"))
    plugin._turn_meta['broken']['core_translation_requested'] = True
    response = plugin.extract_core_translation(LLMResponse('{"reply":"truncated'), frame("broken"))
    assert response.text == '回复生成失败，请重试。'
    plugin.on_delivery(delivery_plan(response.text), frame("broken"))
    assert not plugin._tasks


@pytest.mark.asyncio
@pytest.mark.parametrize('force_json',[False,True])
async def test_core_translation_passes_json_mode_to_model_router(force_json):
    from core.contracts import PromptPacket, LLMResponse
    from core.services.llm import ModelRouter
    plugin, _ = make_plugin(translate_enabled=True,force_json_output=force_json)
    plugin.remember_ingress(raw_message(), frame("json"))
    packet = PromptPacket("system", ({"role":"system","content":"system"},{"role":"user","content":"hi"}), (), "")
    prepared = plugin.prepare_core_translation(packet, frame("json"))
    class Provider:
        async def generate(self, request, endpoint, timeout):
            if force_json: assert request.params['response_format']['type'] == 'json_object'
            else: assert 'response_format' not in request.params
            return LLMResponse('{"reply":"你好","voice_translation":"こんにちは"}')
    config = {'llm':{'providers':[{'id':'test','model':'test'}], 'primary':'test', 'attempts':1, 'timeout':10}}
    context = SimpleNamespace(config=SimpleNamespace(values=config), turn_id='json', trace=[])
    result = await ModelRouter(real=Provider()).generate(prepared, context)
    assert plugin.extract_core_translation(result, frame('json')).text == '你好'
    assert plugin._turn_meta['json']['core_voice_text'] == 'こんにちは'


@pytest.mark.asyncio
async def test_multiple_paragraphs_merge_all_wav_frames(monkeypatch):
    texts = []
    async def handler(request):
        payload = json.loads(request.content)
        texts.append(payload['text'])
        assert payload['split_bucket'] is False
        assert payload['batch_size'] == 1
        return httpx.Response(200, content=AUDIO)
    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin()
    await run_hooks(plugin, ctx, text='哎呀，萤同学吗？♪\n\n她是我们乐队的主唱，也是我最喜欢的天才哦。')
    record = read_latest(plugin)
    assert len(texts) == 2
    assert '主唱' in texts[1]
    assert record['wav']['duration_seconds'] == pytest.approx(.2)
    with wave.open(record['absolute_file'], 'rb') as wav:
        assert wav.getnframes() == 3200


def test_speech_cleaning_removes_nonspoken_decorations():
    assert PLUGIN.clean_reply_text('哎呀，萤同学吗？♪\n她是主唱哦♡') == '哎呀，萤同学吗？\n她是主唱哦'


def test_translation_protocol_after_context_and_json_string_unwrapped():
    from core.contracts import PromptPacket, LLMResponse
    plugin, _ = make_plugin(translate_enabled=True)
    plugin.remember_ingress(raw_message(), frame('order'))
    original = '问题\n[动态上下文]\n严格遵守：单次回复字数不超过50字'
    packet = PromptPacket('人设', ({'role':'system','content':'人设'},{'role':'user','content':original}), (), '')
    prepared = plugin.prepare_core_translation(packet, frame('order'))
    assert prepared.system.startswith('人设')
    assert '字数限制' not in prepared.system
    assert '50字' not in prepared.system
    assert '只算 reply' not in prepared.messages[-1]['content']
    assert prepared.messages[-1]['content'].startswith(original)
    assert prepared.messages[-1]['content'].endswith('不要只返回带引号的原文。')
    result = plugin.extract_core_translation(LLMResponse(json.dumps('你好',ensure_ascii=False)), frame('order'))
    assert result.text == '你好'
    assert 'core_voice_text' not in plugin._turn_meta['order']


@pytest.mark.asyncio
async def test_native_model_failure_prevents_tts(monkeypatch):
    calls = []
    async def handler(request):
        calls.append(request.url.path)
        return httpx.Response(400, json={'message':'load failed'})
    install_transport(monkeypatch, handler)
    plugin, ctx = make_plugin(gpt_weights_path='GPT_weights/a.ckpt', sovits_weights_path='SoVITS_weights/a.pth')
    await run_hooks(plugin, ctx)
    assert calls == ['/set_sovits_weights']
    assert not plugin.settings.latest_json.exists()


@pytest.mark.asyncio
async def test_native_tts_error_retains_missing_reference_detail(monkeypatch):
    async def handler(request):
        return httpx.Response(400, json={'message':'tts failed','Exception':'reference/voice.wav not exists'})
    install_transport(monkeypatch, handler)
    plugin, _ = make_plugin()
    with pytest.raises(PLUGIN.TTSHTTPError, match='reference/voice.wav not exists') as error:
        await plugin._post_tts('http://127.0.0.1:9880/tts', {})
    assert error.value.status == 400


def test_api_error_detail_ignores_arbitrary_body_and_bounds_fields():
    assert PLUGIN.api_error_detail(httpx.Response(500,text='<html>error</html>')) == ''
    assert len(PLUGIN.api_error_detail(httpx.Response(400,json={'Exception':'x'*1000}))) == 600
