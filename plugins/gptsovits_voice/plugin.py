"""BandoriBotV2 GPT-SoVITS voice generation plugin.

The plugin watches the accepted reply at S8 (delivery plan), synthesizes a WAV
in the background, and stores it together with consumer-friendly JSON indexes.
It never sends QQ / L2DViewerEX messages itself.

The plugin launches the installation's native api_v2.py and uses only its
/tts, /set_sovits_weights and /set_gpt_weights endpoints.

All user-facing paths are relative by default.  ``gsv_path``, ``ref_audio_path``
and ``output_dir`` are resolved against the BandoriBotV2 root; ``gsv_python``,
``gsv_config_path`` and the two model paths are relative to the GSV root.
Absolute paths are still accepted for unusual layouts.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import hashlib
import io
import json
import logging
import os
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unicodedata
import uuid
import wave
from urllib.parse import urlsplit, urlunsplit

import httpx
import yaml
from core.sdk.voice_terms import VoiceTerms
from core.contracts import ConversationKey


PLUGIN_ID = "gptsovits_voice"
PLUGIN_VERSION = "V1.0"
RECORD_VERSION = 2

DEFAULT_API_URL = "http://127.0.0.1:9880/tts"
DEFAULT_GSV_PYTHON = "runtime/python.exe"
DEFAULT_OUTPUT_DIR = "data/gptsovits_voice"
DEFAULT_REF_AUDIO = ""
DEFAULT_PROMPT_TEXT = ""

LANG_TO_API = {"中文": "all_zh", "日语": "all_ja", "英语": "en", "韩语": "all_ko"}
ALLOWED_API_LANGS = ("all_zh", "all_ja", "all_ko", "en")

LOG = logging.getLogger("bandoribot.plugin.gptsovits_voice")


class GptsovitsError(Exception):
    """Base error for this plugin."""




class TTSError(GptsovitsError):
    """Synthesis failed."""


class ServiceNotStartedError(TTSError):
    """Public capability error: enabled plugin has no reachable GSV service."""
    code = "service_not_started"

    def __init__(self):
        super().__init__("GSV 服务未启动")


class TTSHTTPError(TTSError):
    def __init__(self, status: int, detail: str = ""):
        super().__init__(f"GPT-SoVITS HTTP {status}" + (f"：{detail}" if detail else ""))
        self.status = status
        self.detail = detail


def api_error_detail(response) -> str:
    """Keep bounded native error fields instead of logging an arbitrary response body."""
    try:
        data = response.json()
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    parts = [data[key] for key in ("message", "Exception", "detail") if isinstance(data.get(key), str)]
    return re.sub(r"[\r\n\t]+", " ", "; ".join(parts))[:600]


class _ConnectFailure(TTSError):
    """The API port is not accepting connections yet."""


class WavInfo:
    __slots__ = ("frames", "sample_rate", "channels", "sample_width", "duration_seconds")

    def __init__(
        self,
        frames: int,
        sample_rate: int,
        channels: int,
        sample_width: int,
        duration_seconds: float,
    ):
        self.frames = frames
        self.sample_rate = sample_rate
        self.channels = channels
        self.sample_width = sample_width
        self.duration_seconds = duration_seconds


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def as_bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "是", "开启", "启用"}
    return default


def as_int(value, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def as_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def parse_list(value) -> tuple[str, ...]:
    return tuple(item for item in re.split(r"[,，;；\s]+", as_text(value)) if item)


def match_id(config_value: str, actual: str) -> bool:
    """Match ``123`` / ``group:123`` against ``group:123`` / ``123``."""
    token = as_text(config_value)
    value = as_text(actual)
    if not token or not value:
        return False
    token_ids = {token, token.rsplit(":", 1)[-1]}
    actual_ids = {value, value.rsplit(":", 1)[-1]}
    return bool(token_ids & actual_ids)


def detect_text_language(text: str):
    """Return ``(text_lang, counts)`` using Unicode script counts."""
    counts = dict.fromkeys(("zh", "ja", "en", "ko", "unknown"), 0)
    for sentence in re.split(r"""[\r\n。！？.!?,，、；;：:“”‘’「」『』"'…]+""", text):
        scripts = []
        for char in sentence:
            if not unicodedata.category(char).startswith("L"):
                continue
            name = unicodedata.name(char, "")
            if "HIRAGANA" in name or "KATAKANA" in name:
                scripts.append("ja")
            elif (
                name.startswith(("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH"))
                or char == "々"
            ):
                scripts.append("han")
            elif name.startswith("HANGUL"):
                scripts.append("ko")
            elif name.startswith("LATIN"):
                scripts.append("en")
            else:
                scripts.append("unknown")
        han_language = "zh"
        if "ja" in scripts:
            han_language = "ja"
        elif "ko" in scripts:
            han_language = "ko"
        for script in scripts:
            counts[han_language if script == "han" else script] += 1

    total = sum(counts.values())
    for language, api_language in (("ja", "all_ja"), ("en", "en"), ("ko", "all_ko")):
        if counts[language] * 4 > total * 3:
            return api_language, counts
    return "all_zh", counts


def language_ratios(counts) -> str:
    total = sum(counts.values()) or 1
    return " ".join(
        f"{label}={counts[language] / total:.1%}"
        for language, label in (
            ("zh", "中"),
            ("ja", "日"),
            ("en", "英"),
            ("ko", "韩"),
            ("unknown", "未识别"),
        )
    )


def clean_reply_text(text: str, enabled: bool = True) -> str:
    """Make chat markup more speakable without changing normal punctuation."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("<split>", "\n")
    if not enabled:
        return text.strip()
    text = "".join(char for char in text if unicodedata.category(char) not in {"So", "Cf"})
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://[^\s)）」』】]+", "", text, flags=re.I)
    text = re.sub(r"<[^>\n]{1,120}>", "", text)
    text = re.sub(r"^\s*#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*>\s?", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.M)
    text = re.sub(r"[*_~]{1,3}", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def is_absolute_path(path: str) -> bool:
    if not path:
        return False
    return (
        PureWindowsPath(path).is_absolute()
        or PurePosixPath(path).is_absolute()
        or Path(path).is_absolute()
    )


def tts_endpoint(api_url: str) -> str:
    """Accept a native /tts endpoint or an API base URL (including proxy prefix)."""
    parts = urlsplit(as_text(api_url))
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("GPT-SoVITS API 地址无效")
    path = parts.path.rstrip('/')
    if not path.endswith('/tts'):
        path += '/tts'
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ''))


def safe_url(api_url: str) -> str:
    """Drop query / fragment, which may contain a proxy key."""
    try:
        parts = urlsplit(as_text(api_url))
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except ValueError:
        return ""


def url_is_local(api_url: str) -> bool:
    try:
        host = (urlsplit(as_text(api_url)).hostname or "").lower()
    except ValueError:
        return False
    return host in {"127.0.0.1", "localhost", "::1"} or host.startswith("127.")


def wav_info(data: bytes) -> WavInfo:
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            frames = wav.getnframes()
            sample_rate = wav.getframerate()
            channels = wav.getnchannels()
            sample_width = wav.getsampwidth()
            if frames <= 0 or sample_rate <= 0 or channels <= 0 or sample_width <= 0:
                raise ValueError("空 WAV")
            expected = frames * channels * sample_width
            if expected > len(data) + 4096:
                raise ValueError("WAV 头部长度异常")
            raw = wav.readframes(frames)
            if len(raw) != expected:
                raise ValueError("WAV 帧不完整")
    except (wave.Error, EOFError, ValueError) as exc:
        raise TTSError("返回数据不是有效的非空 WAV") from exc
    return WavInfo(
        frames=frames,
        sample_rate=sample_rate,
        channels=channels,
        sample_width=sample_width,
        duration_seconds=frames / sample_rate,
    )


def _safe_component(value: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "", as_text(value))
    return cleaned[:80] or fallback


def _safe_record_key(value: str) -> str:
    raw = as_text(value) or "conversation"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
    return f"{_safe_component(raw, 'conversation')}-{digest}"


def _project_relative(path: Path, root: Path) -> str:
    try:
        return os.path.relpath(path, root).replace("\\", "/")
    except ValueError:
        return str(path)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    try:
        temporary.write_text(text, encoding="utf-8")
        last_error: OSError | None = None
        for _ in range(5):
            try:
                os.replace(temporary, path)
                return
            except PermissionError as exc:
                last_error = exc
                time.sleep(0.05)
        if last_error is not None:
            raise last_error
        raise OSError(f"无法写入 {path.name}")
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _write_json_atomic(path: Path, value) -> None:
    _write_text_atomic(path, json.dumps(value, ensure_ascii=False, indent=2))


def _append_json_line(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError, TypeError):
        return default


def _find_bot_root(plugin_dir: Path) -> Path:
    override = as_text(os.environ.get("BANDORIBOTV2_ROOT", ""))
    if override:
        candidate = Path(os.path.expandvars(os.path.expanduser(override)))
        if candidate.is_dir():
            return candidate.resolve()
    for parent in plugin_dir.parents:
        if (parent / "config.yaml").is_file() and (parent / "core").is_dir():
            return parent
        if parent.name.lower() == "bandoribotv2":
            return parent
    return plugin_dir.parent.parent.resolve() if len(plugin_dir.parents) >= 2 else plugin_dir




def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            process_query_limited_information = 0x1000
            still_active = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == still_active
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _resolve_relative(value: str, base: Path) -> Path:
    expanded = Path(os.path.expandvars(os.path.expanduser(as_text(value))))
    if expanded.is_absolute():
        return expanded.resolve()
    return (base / expanded).resolve()




# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


class VoiceProfile:
    def __init__(self, name, selected, root, remote_gsv):
        self.active_profile = name
        required = ("gpt_weights_path", "sovits_weights_path", "ref_audio_path", "prompt_text", "prompt_lang")
        if any(key not in selected for key in required):
            raise ValueError("语音存档缺少模型或模板字段")
        profile_get = selected.get
        self.gpt_weights_path = as_text(profile_get("gpt_weights_path", ""))
        self.sovits_weights_path = as_text(profile_get("sovits_weights_path", ""))

        raw_ref = as_text(profile_get("ref_audio_path", DEFAULT_REF_AUDIO)).strip()
        if remote_gsv:
            self.ref_audio_path = raw_ref
        elif raw_ref:
            self.ref_audio_path = _resolve_relative(raw_ref, root)
        else:
            self.ref_audio_path = ""
        self.prompt_text = as_text(profile_get("prompt_text", DEFAULT_PROMPT_TEXT))
        self.prompt_lang = as_text(profile_get("prompt_lang", "all_ja")) or "all_ja"
        if self.prompt_lang not in ALLOWED_API_LANGS:
            self.prompt_lang = "all_ja"


class Settings(VoiceProfile):
    def __init__(self, ctx, plugin_dir: Path):
        get = ctx.get_plugin_config
        self.plugin_dir = plugin_dir.resolve()
        self.root = _find_bot_root(self.plugin_dir).resolve()

        self.enabled = as_bool(get("enabled", True), True)
        self.whitelist_groups = parse_list(get("whitelist_groups", ""))
        self.whitelist_users = parse_list(get("whitelist_users", ""))
        self.allow_all_private = as_bool(get("allow_all_private", False), False)
        self.channels = parse_list(get("channels", "web,cli,qq,napcatqq,l2dviewerex"))

        self.gsv_path = as_text(get("gsv_path", ""))
        self.gsv_root = (
            _resolve_relative(self.gsv_path, self.root)
            if self.gsv_path
            else None
        )
        self.gsv_python = as_text(get("gsv_python", DEFAULT_GSV_PYTHON)) or DEFAULT_GSV_PYTHON
        self.gsv_python_path = (
            _resolve_relative(self.gsv_python, self.gsv_root)
            if self.gsv_root is not None
            else _resolve_relative(self.gsv_python, self.plugin_dir)
        )
        self.gsv_config_path = None
        raw_config = as_text(get("gsv_config_path", ""))
        if raw_config:
            self.gsv_config_path = _resolve_relative(
                raw_config,
                self.gsv_root if self.gsv_root is not None else self.root,
            )

        self.api_url = as_text(get("api_url", DEFAULT_API_URL)) or DEFAULT_API_URL
        # Remote connections use the server's filesystem and never launch locally.
        self.remote_gsv = not url_is_local(self.api_url)
        self.auto_start_gsv = as_bool(get("auto_start_gsv", True), True) and not self.remote_gsv

        # Config is frozen by the SDK, so accept Mapping rather than dict only.
        from collections.abc import Mapping
        self.active_profile = as_text(get("active_profile", "默认配置"))
        self.follow_persona_profile = as_bool(get("follow_persona_profile", False), False)
        profiles = get("voice_profiles", {})
        if not isinstance(profiles, Mapping) or not self.active_profile or self.active_profile not in profiles:
            raise ValueError(f"语音存档不存在：{self.active_profile}")
        if not isinstance(profiles[self.active_profile], Mapping):
            raise ValueError("语音存档必须是对象")
        super().__init__(self.active_profile, profiles[self.active_profile], self.root, self.remote_gsv)
        self.voice_profiles = profiles
        self.text_lang = as_text(get("text_lang", "all_zh")) or "all_zh"
        if self.text_lang not in ALLOWED_API_LANGS:
            self.text_lang = "all_zh"
        self.auto_text_lang = as_bool(get("auto_text_lang", True), True)

        self.translate_enabled = as_bool(get("translate_enabled", False), False)
        self.force_json_output = as_bool(get("force_json_output", False), False)
        self.terms = VoiceTerms(as_text(get('translation_terms', '')))
        self.translation_terms = self.terms.hint
        self.translate_language = as_text(get("translate_language", "日语")) or "日语"
        if self.translate_language not in LANG_TO_API:
            self.translate_language = "日语"
        self.max_text_chars = as_int(get("max_text_chars", 300), 300, 20, 2000)
        self.clean_text = as_bool(get("clean_text", True), True)
        self.max_audio_bytes = as_int(get("max_audio_mb", 16), 16, 1, 64) * 1024 * 1024
        self.auto_cleanup_audio = as_bool(get("auto_cleanup_audio", False), False)
        self.audio_retention_minutes = as_int(get("audio_retention_minutes", 60), 60, 1, 43200)
        self.max_pending = as_int(get("max_pending", 3), 3, 1, 16)
        self.service_start_timeout = as_int(get("service_start_timeout", 180), 180, 10, 600)
        self.api_timeout = as_int(get("api_timeout", 120), 120, 10, 600)
        self.connect_timeout = as_int(get("connect_timeout", 5), 5, 1, 60)

        self.output_dir = _resolve_relative(
            as_text(get("output_dir", DEFAULT_OUTPUT_DIR)) or DEFAULT_OUTPUT_DIR,
            self.root,
        )
        self.server_dir = self.output_dir / "server"
        self.audio_dir = self.output_dir / "audio"
        self.by_conversation_dir = self.output_dir / "by_conversation"
        self.log_file = self.output_dir / "gptsovits_voice.log"
        self.service_log = self.output_dir / "gsv_service.log"
        self.pid_file = self.output_dir / "gsv_service.pid"
        self.latest_json = self.output_dir / "latest.json"
        self.latest_txt = self.output_dir / "latest.txt"
        self.latest_absolute_txt = self.output_dir / "latest-absolute.txt"
        self.latest_relative_txt = self.output_dir / "latest-relative.txt"
        self.conversations_json = self.output_dir / "conversations.json"
        self.index_jsonl = self.output_dir / "index.jsonl"



# ---------------------------------------------------------------------------
# Plugin implementation
# ---------------------------------------------------------------------------


class GptsovitsVoicePlugin:
    def __init__(self, ctx, plugin_dir: Path):
        self.ctx = ctx
        self.settings = Settings(ctx, plugin_dir)
        self._turn_meta: OrderedDict[str, dict] = OrderedDict()
        self._tasks: set[asyncio.Task] = set()
        self._audio_jobs = OrderedDict()
        self._synth_lock = asyncio.Lock()
        # Per-core history; never inherit another core's selected voice.
        self._last_voice_profile = self.settings.active_profile
        self._service_requested = False
        self._service_checked = False
        self._service_process = None
        self._dirs_ready = self._ensure_dirs()

    # -- files / logging ---------------------------------------------------

    def _ensure_dirs(self) -> bool:
        try:
            for path in (
                self.settings.output_dir,
                self.settings.server_dir,
                self.settings.audio_dir,
                self.settings.by_conversation_dir,
            ):
                path.mkdir(parents=True, exist_ok=True)
            return True
        except OSError as exc:
            LOG.error("GPT-SoVITS 输出目录不可用：%s", type(exc).__name__)
            return False

    def _log(self, message: str, level: str = "INFO") -> None:
        message = str(message).replace("\n", " ")
        line = (
            f"{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S')} "
            f"[{level}] {message}"
        )
        try:
            self.settings.output_dir.mkdir(parents=True, exist_ok=True)
            with self.settings.log_file.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass
        if level == "ERROR":
            LOG.error(message)
        elif level == "WARNING":
            LOG.warning(message)
        else:
            LOG.info(message)

    # -- service -----------------------------------------------------------

    def _port_open(self) -> bool:
        try:
            parts = urlsplit(self.settings.api_url)
            host = parts.hostname
            if not host:
                return False
            port = parts.port or (443 if parts.scheme == "https" else 80)
            with socket.create_connection((host, port), timeout=0.4):
                return True
        except (OSError, ValueError):
            return False

    def _server_config(self) -> Path | None:
        source = self.settings.gsv_config_path
        if source is None:
            root = self.settings.gsv_root
            if root is None:
                return None
            candidates = (
                root / "tts_infer.yaml",
                root / "GPT_SoVITS" / "configs" / "tts_infer.yaml",
            )
            source = next((candidate for candidate in candidates if candidate.is_file()), None)
        if source is None or not source.is_file():
            return None
        destination = self.settings.server_dir / "tts_infer.yaml"
        try:
            if source.resolve() != destination.resolve():
                self.settings.server_dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
            return destination
        except OSError as exc:
            self._log(f"复制 GSV 配置失败：{type(exc).__name__}", "ERROR")
            return None

    def _server_command(self) -> tuple[list[str], Path] | None:
        root = self.settings.gsv_root
        if root is None:
            self._log("未启动 GSV：请填写 gsv_path（GSV 软件根目录）", "WARNING")
            return None
        python_path = self.settings.gsv_python_path
        if not python_path.is_file():
            self._log(f"未启动 GSV：找不到 Python 运行时 {python_path}", "ERROR")
            return None
        if not (root / "api_v2.py").is_file():
            self._log(
                f"未启动 GSV：{root} 下找不到 api_v2.py；请填写 GSV 软件根目录",
                "ERROR",
            )
            return None
        server_script = root / "api_v2.py"
        config_path = self._server_config()
        if config_path is None:
            self._log("未启动 GSV：找不到 tts_infer.yaml 配置", "ERROR")
            return None
        parts = urlsplit(self.settings.api_url)
        host = parts.hostname or "127.0.0.1"
        port = parts.port or 9880
        return (
            [
                str(python_path),
                "-I",
                "-u",
                str(server_script),
                "-a",
                host,
                "-p",
                str(port),
                "-c",
                str(config_path),
            ],
            root,
        )

    def start_service_if_needed(self) -> None:
        if not self.settings.enabled or not self.settings.auto_start_gsv:
            return
        if not url_is_local(self.settings.api_url):
            return
        if self._port_open():
            return
        self._service_checked = True
        old_pid = self._read_pid()
        if _pid_alive(old_pid):
            self._service_requested = True
            self._log(f"GSV 启动进程已存在（pid={old_pid}），等待端口就绪")
            return
        if not self._dirs_ready:
            self._service_checked = False
            return
        built = self._server_command()
        if built is None:
            return
        command, cwd = built
        env = os.environ.copy()
        env['PATH'] = str(self.settings.gsv_python_path.parent) + os.pathsep + env.get('PATH', '')
        env['PYTHONIOENCODING'] = 'utf-8'
        cache_dir = self.settings.server_dir / 'numba-cache'
        temp_dir = self.settings.server_dir / 'tmp'
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            temp_dir.mkdir(parents=True, exist_ok=True)
            # Check the exact directory passed to the child, not the parent's
            # cached tempfile choice. This also catches ACL/disk failures early.
            with tempfile.TemporaryFile(dir=temp_dir):
                pass
        except OSError as exc:
            self._service_checked = False
            self._log(f"未启动 GSV：缓存或临时目录不可写 {temp_dir} ({type(exc).__name__})", 'ERROR')
            return
        env['NUMBA_CACHE_DIR'] = str(cache_dir)
        for name in ('TEMP', 'TMP', 'TMPDIR'):
            env[name] = str(temp_dir)
        kwargs = {'cwd': str(cwd), 'env': env, 'stdin': subprocess.DEVNULL,
                  'stderr': subprocess.STDOUT}
        if os.name == 'nt':
            kwargs['creationflags'] = subprocess.CREATE_NEW_CONSOLE
            kwargs.update(stdin=None, stderr=None)
        else:
            kwargs['start_new_session'] = True
        try:
            with self.settings.service_log.open('ab') as output:
                output.write(b'\n--- GSV service startup ---\n')
                output.flush()
                if os.name == 'nt':
                    # Keep the API in this process: its PID and exit code remain
                    # observable, while both the console and log show output.
                    visible_command = [*command[:3], str(Path(__file__).with_name('service_console.py')),
                                       str(self.settings.service_log), *command[3:]]
                    process = subprocess.Popen(visible_command, stdout=None, **kwargs)
                else:
                    process = subprocess.Popen(command, stdout=output, **kwargs)
            self._service_process = process
            self._write_pid(process.pid)
            self._service_requested = True
            self._log(
                f"已启动原生 GSV 服务 pid={process.pid} "
                f"python={self.settings.gsv_python_path}"
            )
        except (OSError, ValueError) as exc:
            self._service_checked = False
            self._log(f"启动 GSV 失败：{type(exc).__name__}", "ERROR")

    def check_service_exit(self):
        process = self._service_process
        if process is None:
            return None
        code = process.poll()
        if code is None:
            return None
        self._service_process = None
        self._service_requested = False
        self._service_checked = False
        if self._read_pid() == process.pid:
            self.settings.pid_file.unlink(missing_ok=True)
        self._log(f"GSV 服务退出：exit={code} (0x{code & 0xffffffff:08X})；"
                  f"详细输出见 {self.settings.service_log}", 'ERROR')
        return code

    def _read_pid(self) -> int:
        try:
            first = self.settings.pid_file.read_text("utf-8").splitlines()[0].strip()
            return int(first)
        except (OSError, ValueError, IndexError):
            return 0

    def _write_pid(self, pid: int) -> None:
        try:
            _write_text_atomic(self.settings.pid_file, f"{pid}\n{time.time():.3f}\n")
        except OSError:
            pass

    async def _wait_for_service(self) -> bool:
        if not (self.settings.auto_start_gsv and url_is_local(self.settings.api_url)):
            return False
        if self._port_open():
            return True
        if not self._service_requested and not _pid_alive(self._read_pid()):
            return False
        deadline = asyncio.get_running_loop().time() + self.settings.service_start_timeout
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(1.0)
            if self.check_service_exit() is not None:
                return False
            if self._port_open():
                return True
            pid = self._read_pid()
            if pid and not _pid_alive(pid):
                break
        self._service_requested = False
        self._service_checked = False
        return False

    async def _ensure_service(self) -> None:
        if not (self.settings.auto_start_gsv and url_is_local(self.settings.api_url)):
            return
        if self._port_open():
            return
        if self._service_requested:
            pid = self._read_pid()
            if pid and _pid_alive(pid):
                return
            self._service_requested = False
            self._service_checked = False
        if self._service_checked:
            return
        pid = self._read_pid()
        if _pid_alive(pid):
            self._service_requested = True
            return
        self.start_service_if_needed()

    # -- hooks -------------------------------------------------------------

    def remember_ingress(self, raw, frame) -> None:
        if not self.settings.enabled:
            return
        turn_id = as_text(getattr(frame, "turn_id", ""))
        if not turn_id:
            return
        now = time.time()
        conversation_type = as_text(getattr(raw, "conversation_type", ""))
        conversation_id = as_text(getattr(raw, "conversation_id", ""))
        channel = as_text(getattr(raw, "channel", ""))
        tenant_id = as_text(getattr(raw, "tenant_id", "default")) or "default"
        name = self.settings.active_profile
        matched = True
        if self.settings.follow_persona_profile:
            persona_name = as_text(getattr(frame, "persona_name", ""))
            matched = persona_name in self.settings.voice_profiles
            name = persona_name if matched else self._last_voice_profile
        self._turn_meta[turn_id] = {
            "voice_profile": name,
            "follow_profile_fallback": not matched,
            "turn_id": turn_id,
            "trace_id": as_text(getattr(frame, "trace_id", "")),
            "message_id": as_text(getattr(raw, "message_id", "")),
            "tenant_id": tenant_id,
            "channel": channel,
            "conversation_type": conversation_type,
            "conversation_id": conversation_id,
            "conversation_key": f"{tenant_id}:{channel}:{conversation_type}:{conversation_id}",
            "core_conversation_key": ConversationKey(tenant_id, channel, conversation_type,
                conversation_id if conversation_id.startswith(conversation_type + ':') else conversation_type + ':' + conversation_id,
                getattr(raw, 'thread_id', None)).key,
            "user_id": as_text(getattr(raw, "user_id", "")),
            "at": now,
        }
        self._turn_meta.move_to_end(turn_id)
        while len(self._turn_meta) > 128:
            self._turn_meta.popitem(last=False)
        cutoff = now - 600
        while self._turn_meta:
            _, oldest = next(iter(self._turn_meta.items()))
            if oldest.get("at", 0) >= cutoff:
                break
            self._turn_meta.popitem(last=False)

    def _reply_json_protocol(self):
        try:
            return self.ctx.capability('expression:reply_json')()
        except KeyError:
            return None

    def prepare_core_translation(self, packet, frame):
        meta = self._turn_meta.get(as_text(frame.turn_id))
        if not (self.settings.enabled and self.settings.translate_enabled and meta and meta["voice_profile"] and self._allowed(meta)):
            return packet
        protocol = self._reply_json_protocol()
        if protocol is not None:
            protocol.request_field(frame.turn_id, 'voice_translation',
                f'reply 完整对应的{self.settings.translate_language}译文字符串；NO_SPEAK 时为空。{self.settings.translation_terms}')
            meta['core_translation_requested'] = True
            meta['delegated_json'] = True
            return packet
        instruction = (
            "\n[语音输出协议] 本次最终回复必须是单个 JSON 对象，不加代码围栏或解释："
            '{"reply":"原语言的正常回复","voice_translation":"对应译文"}。'
            f"voice_translation 必须是 reply 完整对应的{self.settings.translate_language}译文。"
            f"{self.settings.translation_terms}"
            "reply 保持正常回复语言、人设、安全约束和 <split> 分段。"
            "只返回中文原句、JSON字符串或缺少 voice_translation 的对象都不满足输出协议。"
            '例如日语目标：{"reply":"你好","voice_translation":"こんにちは"}。' 
            "如决定不发言，reply 为 NO_SPEAK，voice_translation 为空。工具调用照常进行，仅最终回复使用此格式。"
        )
        system = packet.system + instruction
        messages = [dict(packet.messages[0], content=system), *packet.messages[1:]]
        # Repeat the transport contract after volatile context/user preferences.
        reminder = (f"\n\n[本次输出格式提醒] 返回 JSON 对象，必须同时含 reply 原文和 voice_translation "
                    f"{self.settings.translate_language}译文。不要只返回带引号的原文。")
        messages[-1] = dict(messages[-1], content=messages[-1]['content'] + reminder)
        messages = tuple(messages)
        self._log(f"核心翻译协议已拼接 turn={frame.turn_id} system_chars={len(system)} "
                  f"protocol_offset={len(packet.system)} protocol_chars={len(instruction)} "
                  f"messages={len(messages)} reminder_at_user_tail=True force_json={self.settings.force_json_output} target={self.settings.translate_language}")
        meta['core_translation_requested'] = True
        from core.contracts import PromptSection, digest
        # A registered, non-locked plugin section keeps this output-format contract
        # auditable and inside the core prompt budget; it can never replace persona,
        # safety or subject-profile sections.
        section = PromptSection('plugin:gptsovits_voice', instruction, locked=False,
                                source='gptsovits_voice')
        return replace(packet, system=system, messages=messages, sections=(*packet.sections, section),
                       hash=digest(messages),
                       generation_params={**packet.generation_params, **({"response_format": {"type": "json_object"}} if self.settings.force_json_output else {})})

    def extract_core_translation(self, response, frame):
        meta = self._turn_meta.get(as_text(frame.turn_id))
        if meta:
            # Shared main reply, already accounted by core. Keep a reference only.
            meta['llm_usage'] = {'usage': dict(response.usage), 'usage_id': response.usage_id, 'shared': True}
        if response.model == 'command' or not meta or not meta.get('core_translation_requested'):
            return response
        meta.pop("core_voice_text", None)
        meta.pop("core_reply_text", None)
        if meta.get('delegated_json'):
            protocol = self._reply_json_protocol()
            data = protocol.result(frame.turn_id) if protocol is not None else None
            if data and data.get('reply') == response.text:
                voice = data.get('voice_translation')
                if isinstance(voice, str) and voice.strip() and len(voice.strip()) <= self.settings.max_text_chars:
                    meta['core_voice_text'] = self.settings.terms.apply(voice.strip())
                    meta['core_reply_text'] = response.text
            return response
        raw = response.text.strip()
        if raw.startswith('```'):
            raw = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw, flags=re.I)
        try:
            try:
                data = json.loads(raw, strict=False)
            except ValueError:
                # Recover a complete envelope surrounded by prose/code fences.
                data = None
                decoder = json.JSONDecoder(strict=False)
                for start in re.finditer(r'[\{\[]', raw):
                    try:
                        candidate, _ = decoder.raw_decode(raw[start.start():])
                    except ValueError:
                        continue
                    if isinstance(candidate, dict) and isinstance(candidate.get('reply'), str):
                        data = candidate
                        break
                if data is None:
                    raise ValueError('invalid translation envelope')
            if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
                data = data[0]
            if isinstance(data, str):
                # Some endpoints return a JSON string instead of the requested object.
                self._log(f'核心翻译结构为JSON字符串 turn={frame.turn_id}，已解包原文；未收到译文', 'WARNING')
                return replace(response, text=data)
            if not isinstance(data, dict) or not isinstance(data.get('reply'), str) or not data['reply'].strip():
                raise ValueError('missing reply')
            text = data['reply']
            voice = data.get('voice_translation', '')
            if isinstance(voice, str) and voice.strip() and len(voice.strip()) <= self.settings.max_text_chars:
                meta['core_voice_text'] = self.settings.terms.apply(voice.strip())
                meta['core_reply_text'] = text
                self._log(f'核心译文已提取 turn={frame.turn_id} reply_chars={len(text)} voice_chars={len(voice.strip())} target={self.settings.translate_language}')
            else:
                self._log(f'核心翻译对象缺少有效译文 turn={frame.turn_id}，回退原文', 'WARNING')
        except (ValueError, TypeError):
            # Plain replies remain usable when the model ignores the JSON protocol.
            structured = raw.startswith(('{', '[', '```')) or bool(re.search(r'"(?:reply|voice_translation)"\s*:', raw))
            if not structured:
                self._log('核心未返回翻译结构，保留原回复并使用原文合成', 'WARNING')
                return response
            # A complete reply string is recoverable even if translation JSON is truncated.
            match = re.search(r'"reply"\s*:\s*', raw)
            text = ''
            if match:
                try:
                    recovered, _ = json.JSONDecoder(strict=False).raw_decode(raw[match.end():])
                    if isinstance(recovered, str):
                        text = recovered.strip()
                except ValueError:
                    pass
            if text:
                self._log('核心翻译结构损坏，已提取原回复并回退原文合成', 'WARNING')
            else:
                self._log(f'核心翻译结构损坏且无法恢复原回复，停止本次发送 turn={frame.turn_id} '
                          f'chars={len(raw)} finish_reason={response.finish_reason or "unknown"} '
                          f'completion_tokens={response.usage.get("completion_tokens", 0)}', 'WARNING')
                meta['skip_voice'] = True
                # Empty output fails the kernel llm guard. Do not send an error
                # placeholder or let malformed JSON reach the channel.
                text = ''
        return replace(response, text=text)

    def on_delivery(self, plan, frame) -> None:
        if not self.settings.enabled:
            return
        turn_id = as_text(getattr(frame, "turn_id", ""))
        meta = self._turn_meta.pop(turn_id, None)
        if not meta:
            self._log(f"跳过语音 turn={turn_id}：没有 ingress 会话信息", "WARNING")
            return
        if meta.get('skip_voice') or not meta['voice_profile']:
            return
        if not self._allowed(meta):
            self._log(f"跳过语音 turn={turn_id} channel={meta['channel']} "
                      f"type={meta['conversation_type']} conversation={meta['conversation_id']}："
                      "频道未允许或会话不在白名单，请检查 channels/whitelist_groups/whitelist_users/allow_all_private")
            return
        parts = getattr(plan, "parts", ()) or ()
        text = "\n".join(
            text
            for text in (as_text(getattr(part, "text", "")) for part in parts)
            if text
        ).strip()
        if not text:
            return
        self._log(f"语音已排队 turn={turn_id} profile={meta['voice_profile']} chars={len(text)}")
        self._schedule(meta, text)

    def _allowed(self, meta: dict) -> bool:
        channel = as_text(meta.get("channel", "")).lower()
        allowed_channels = {item.lower() for item in self.settings.channels}
        if allowed_channels and "*" not in allowed_channels and channel not in allowed_channels:
            return False
        conversation_type = as_text(meta.get("conversation_type", ""))
        if conversation_type == "group":
            return any(
                match_id(token, meta.get("conversation_id", ""))
                for token in self.settings.whitelist_groups
            )
        if conversation_type == "private":
            if self.settings.allow_all_private:
                return True
            return any(
                match_id(token, meta.get("user_id", ""))
                for token in self.settings.whitelist_users
            )
        return False

    def _schedule(self, meta: dict, text: str) -> None:
        if len(self._tasks) >= self.settings.max_pending:
            self._log(
                f"跳过语音：合成排队已满（{len(self._tasks)}/{self.settings.max_pending}）"
            )
            return
        try:
            task = asyncio.create_task(
                self._run(meta, text),
                name=f"gptsovits-{as_text(meta.get('turn_id', ''))[:12]}",
            )
        except RuntimeError as exc:
            self._log(f"跳过语音：无法创建后台任务（{type(exc).__name__}）", "WARNING")
            return
        self._tasks.add(task)
        self._audio_jobs[meta['turn_id']] = task
        while len(self._audio_jobs) > 256:
            key = next((key for key, job in self._audio_jobs.items() if job.done()), None)
            if key is None:
                break
            self._audio_jobs.pop(key)
        task.add_done_callback(self._tasks.discard)

    async def wait_audio(self, turn_id, timeout=600):
        job = self._audio_jobs.get(turn_id)
        if not self._port_open():
            raise ServiceNotStartedError()
        if job is None:
            return None
        result = await asyncio.wait_for(asyncio.shield(job), timeout)
        if result is None and not self._port_open():
            raise ServiceNotStartedError()
        if result:
            self.touch_audio(result)
        return result

    def touch_audio(self, record):
        """Refresh persisted last-use time and give consumers a ten-minute lease."""
        path = Path(record["absolute_file"])
        if path.is_symlink() or path.resolve().parent != self.settings.audio_dir.resolve():
            raise ValueError("Audio usage path outside output audio directory")
        sidecar = path.with_suffix(".json")
        saved = _read_json(sidecar, {})
        if saved.get("absolute_file") != record["absolute_file"] or saved.get("turn_id") != record.get("turn_id"):
            return
        now = time.time()
        saved["last_used_ts"] = now
        saved["usage_lease_until"] = now + 600
        _write_json_atomic(sidecar, saved)

    def cleanup_expired_audio(self, now=None):
        """Remove only verified plugin WAV records; malformed/foreign files stay intact."""
        if not self.settings.enabled or not self.settings.auto_cleanup_audio:
            return 0
        now = time.time() if now is None else now
        cutoff = now - self.settings.audio_retention_minutes * 60
        removed = 0
        for sidecar in self.settings.audio_dir.glob("*.json"):
            try:
                if sidecar.is_symlink():
                    continue
                record = _read_json(sidecar, {})
                if not isinstance(record, dict) or record.get("plugin") != PLUGIN_ID:
                    continue
                if not all(key in record for key in ("absolute_file", "turn_id", "conversation_key", "created_ts")):
                    continue
                path = sidecar.with_suffix(".wav")
                if path.is_symlink() or path.resolve().parent != self.settings.audio_dir.resolve():
                    continue
                if record["absolute_file"] != str(path.resolve()) or not path.is_file():
                    continue
                last_use = max(float(record["created_ts"]), float(record.get("last_used_ts", 0)))
                if last_use >= cutoff or float(record.get("usage_lease_until", 0)) > now:
                    continue
                job = self._audio_jobs.get(record["turn_id"])
                if job is not None and not job.done():
                    continue
                self.release_audio(record)
                removed += 1
            except (OSError, ValueError, TypeError, KeyError) as exc:
                self._log(f"过期音频清理跳过 {sidecar.name}: {type(exc).__name__}", "WARNING")
        if removed:
            self._log(f"自动清理过期音频 {removed} 条，保留时长={self.settings.audio_retention_minutes} 分钟")
        return removed

    def discard_audio(self, turn_id):
        """Clean a late result even if its consumer has timed out or reloaded."""
        job = self._audio_jobs.get(turn_id)
        if job is None:
            return
        def discard(completed):
            try:
                if not completed.cancelled():
                    record = completed.result()
                    if record:
                        self.release_audio(record)
            except Exception as exc:
                self._log(f'放弃音频结果清理失败 turn={turn_id} error={type(exc).__name__}', 'WARNING')
            finally:
                self._audio_jobs.pop(turn_id, None)
        if job.done():
            discard(job)
        else:
            job.add_done_callback(discard)

    def release_audio(self, record):
        """Delete only a verified generated audio/sidecar and matching indexes."""
        path = Path(record['absolute_file']).resolve()
        if path.parent != self.settings.audio_dir.resolve() or path.suffix != '.wav':
            raise ValueError('Audio cleanup path outside output audio directory')
        sidecar = path.with_suffix('.json')
        saved = _read_json(sidecar, {})
        if saved.get('turn_id') != record.get('turn_id') or saved.get('absolute_file') != record.get('absolute_file'):
            return
        path.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)
        def matches(value):
            return isinstance(value, dict) and value.get('absolute_file') == record['absolute_file']
        if matches(_read_json(self.settings.latest_json, {})):
            for index in (self.settings.latest_json, self.settings.latest_txt, self.settings.latest_absolute_txt, self.settings.latest_relative_txt):
                index.unlink(missing_ok=True)
        key = record['conversation_key']
        base = self.settings.by_conversation_dir / _safe_record_key(key)
        if matches(_read_json(Path(str(base) + '.json'), {})):
            for suffix in ('.json', '.txt', '.absolute.txt'):
                Path(str(base) + suffix).unlink(missing_ok=True)
        conversations = _read_json(self.settings.conversations_json, {})
        if isinstance(conversations, dict) and matches(conversations.get(key)):
            conversations.pop(key)
            _write_json_atomic(self.settings.conversations_json, conversations)
        # index.jsonl is an append-only generation audit, not a live file queue.
        self._audio_jobs.pop(record['turn_id'], None)

    async def wait_idle(self) -> None:
        """Test / shutdown helper: wait for all scheduled synthesis tasks."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            await asyncio.sleep(0)

    async def _run(self, meta: dict, text: str) -> None:
        label = f"{meta.get('conversation_type', '?')} {meta.get('conversation_id', '?')}"
        lock = self._synth_lock
        workspace = getattr(self, '_synth_workspace', None)
        resources = getattr(workspace, 'resources', None)
        # The native API owns mutable model weights. Share the lock across
        # cores for both registry implementations, through the entire TTS job.
        key = 'gptsovits_voice:synth'
        if isinstance(resources, dict):
            lock = resources.setdefault(key, asyncio.Lock())
        elif resources is not None:
            lock = resources.get(key, asyncio.Lock)
        try:
            async with lock:
                return await self._synthesize(meta, text, label)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._log(f"{label} 语音生成失败：{self._error_text(exc)}", "ERROR")

    @staticmethod
    def _error_text(exc: Exception) -> str:
        if isinstance(exc, (GptsovitsError, ValueError)):
            return f"{type(exc).__name__}: {exc}"
        return type(exc).__name__

    async def _synthesize(self, meta: dict, text: str, label: str) -> None:
        if not self.settings.enabled:
            return
        original = text.strip()
        if not original:
            return
        cleaned = clean_reply_text(original, self.settings.clean_text) or original
        if len(cleaned) > self.settings.max_text_chars:
            self._log(
                f"{label} 跳过语音：正文 {len(cleaned)} 字超过上限 "
                f"{self.settings.max_text_chars}"
            )
            return

        normalize = lambda value: re.sub(r'<split>|\s', '', value)
        if (self.settings.translate_enabled and meta.get('core_voice_text')
                and normalize(meta.get('core_reply_text', '')) == normalize(original)):
            voice_text = meta['core_voice_text']
            text_lang = LANG_TO_API[self.settings.translate_language]
            translated, translate_note = True, self.settings.translate_language
        else:
            voice_text, text_lang, translated, translate_note = await self._prepare_text(cleaned, label)
        voice_text = clean_reply_text(voice_text, self.settings.clean_text) or voice_text
        if not voice_text:
            return
        if len(voice_text) > self.settings.max_text_chars:
            self._log(
                f"{label} 跳过语音：译文 {len(voice_text)} 字超过上限 "
                f"{self.settings.max_text_chars}"
            )
            return

        # Resolve fallback after acquiring the lock: earlier queued jobs may
        # have successfully selected a different profile since ingress.
        name = (self._last_voice_profile if meta.get("follow_profile_fallback")
                else meta["voice_profile"])
        profile = self.settings
        if name != self.settings.active_profile:
            profile = VoiceProfile(name, self.settings.voice_profiles[name], self.settings.root, self.settings.remote_gsv)
        ref_path = profile.ref_audio_path
        if not self.settings.remote_gsv and not is_absolute_path(str(ref_path)):
            self._log(f"{label} 跳过语音：模板音频路径无法解析为绝对路径")
            return
        if bool(profile.gpt_weights_path) != bool(profile.sovits_weights_path):
            self._log(f"{label} 跳过语音：GPT 模型和 SoVITS 模型路径必须一起填写")
            return

        use_models = bool(profile.gpt_weights_path)
        try:
            endpoint = tts_endpoint(self.settings.api_url)
        except ValueError as exc:
            self._log(f"{label} 跳过语音：{exc}")
            return

        payload = {
            "text": voice_text,
            "text_lang": text_lang,
            "ref_audio_path": str(ref_path),
            "prompt_lang": profile.prompt_lang,
            "prompt_text": profile.prompt_text,
            "text_split_method": "cut1",
            "speed_factor": 1.0,
            "fragment_interval": 0.3,
            "top_k": 15,
            "top_p": 1.0,
            "temperature": 1.0,
            "media_type": "wav",
            "streaming_mode": False,
            "parallel_infer": False,
            "split_bucket": False,
            "batch_size": 1,
        }
        await self._ensure_service()
        if use_models:
            await self._select_native_models(endpoint, profile)
        audio = await self._request_complete_audio(endpoint, payload, label)
        info = wav_info(audio)
        self._last_voice_profile = name
        record = self._save(
            profile=profile,
            meta=meta,
            original_text=original,
            voice_text=voice_text,
            text_lang=text_lang,
            translated=translated,
            translate_note=translate_note,
            endpoint=endpoint,
            audio=audio,
            info=info,
        )
        self._log(
            f"{label} 语音已生成 turn={meta.get('turn_id', '')} "
            f"file={Path(record['file']).name} bytes={len(audio)} "
            f"duration={info.duration_seconds:.2f}s lang={text_lang} "
            f"translated={translated}"
        )
        return record

    async def _prepare_text(self, text: str, label: str):
        """Return (voice_text, text_lang, translated, note)."""
        # Translation is generated by the main reply request; no second LLM call.
        if self.settings.auto_text_lang:
            text_lang, counts = detect_text_language(text)
            self._log(f"{label} 自动目标语种={text_lang} {language_ratios(counts)}")
        else:
            text_lang = self.settings.text_lang
        return text, text_lang, False, ""




    async def _select_native_models(self, endpoint, profile):
        """Native model selection is global; caller holds the synthesis lock."""
        parts = urlsplit(endpoint)
        base = parts.path[:-len('/tts')]
        for route, weight in (("set_sovits_weights", profile.sovits_weights_path),
                              ("set_gpt_weights", profile.gpt_weights_path)):
            url = urlunsplit((parts.scheme, parts.netloc, base + '/' + route, parts.query, ''))
            for attempt in range(2):
                try:
                    async with httpx.AsyncClient(timeout=self.settings.api_timeout, trust_env=False) as client:
                        response = await client.get(url, params={"weights_path": weight})
                    if response.status_code != 200:
                        raise TTSError(f"原生模型切换失败 {route}: HTTP {response.status_code}：{api_error_detail(response)}")
                    break
                except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                    if attempt == 0 and await self._wait_for_service():
                        continue
                    raise ServiceNotStartedError() from exc
                except httpx.HTTPError as exc:
                    raise TTSError(f"原生模型切换请求失败 {type(exc).__name__}") from exc

    async def _request_complete_audio(self, endpoint, payload, label):
        # Each paragraph gets a complete WAV; concatenate PCM, never WAV headers.
        paragraphs = [part.strip() for part in re.split(r'\n+', payload['text']) if part.strip()]
        pieces = []
        total = 0
        for index, paragraph in enumerate(paragraphs, 1):
            data = await self._request_audio(endpoint, dict(payload, text=paragraph), label)
            info = wav_info(data)
            total += len(data)
            if total > self.settings.max_audio_bytes:
                raise TTSError('合并音频超过大小上限')
            self._log(f'{label} 音频分段 {index}/{len(paragraphs)} chars={len(paragraph)} duration={info.duration_seconds:.2f}s')
            pieces.append(data)
        if len(pieces) == 1:
            return pieces[0]
        output = io.BytesIO()
        expected = None
        with wave.open(output, 'wb') as target:
            for data in pieces:
                with wave.open(io.BytesIO(data), 'rb') as source:
                    params = (source.getnchannels(), source.getsampwidth(), source.getframerate())
                    if expected is None:
                        expected = params
                        target.setnchannels(params[0])
                        target.setsampwidth(params[1])
                        target.setframerate(params[2])
                    elif params != expected:
                        raise TTSError('分段音频格式不一致，无法合并')
                    target.writeframes(source.readframes(source.getnframes()))
        return output.getvalue()

    async def _request_audio(self, endpoint: str, payload: dict, label: str) -> bytes:
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                return await self._post_tts(endpoint, payload)
            except _ConnectFailure as exc:
                last_exc = exc
                if attempt == 0 and await self._wait_for_service():
                    continue
                raise TTSError("无法连接 GPT-SoVITS API，请检查服务和端口") from exc
            except TTSHTTPError as exc:
                last_exc = exc
                self._log_http_error(label, exc)
                if attempt == 0 and exc.status in (502, 503, 504):
                    await asyncio.sleep(3.0)
                    continue
                raise
        raise TTSError(f"语音合成失败：{type(last_exc).__name__ if last_exc else 'unknown'}")

    def _log_http_error(self, label: str, exc: TTSHTTPError) -> None:
        if exc.status == 404:
            reason = "原生 API 路由不存在，请确认 api_v2.py 服务和 API 地址"
        elif exc.status == 503:
            reason = "API 正在加载模型或暂时不可用"
        elif exc.status == 400:
            reason = "请求被 API 拒绝，请检查模板音频与参数"
        else:
            reason = f"HTTP {exc.status}"
        self._log(f"{label} 语音合成失败：{reason}" + (f"；服务详情：{exc.detail}" if exc.detail else ""), "WARNING")

    async def _post_tts(self, endpoint: str, payload: dict) -> bytes:
        timeout = httpx.Timeout(
            self.settings.api_timeout,
            connect=self.settings.connect_timeout,
            read=self.settings.api_timeout,
            write=min(30.0, float(self.settings.api_timeout)),
        )
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                async with client.stream("POST", endpoint, json=payload) as response:
                    if response.status_code != 200:
                        await response.aread()
                        raise TTSHTTPError(response.status_code, api_error_detail(response))
                    audio = bytearray()
                    async for chunk in response.aiter_bytes():
                        if not chunk:
                            continue
                        if len(audio) + len(chunk) > self.settings.max_audio_bytes:
                            raise TTSError(
                                f"音频超过 {self.settings.max_audio_bytes // (1024 * 1024)} MiB"
                            )
                        audio.extend(chunk)
        except TTSHTTPError:
            raise
        except TTSError:
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError) as exc:
            raise _ConnectFailure(type(exc).__name__) from exc
        except httpx.TimeoutException as exc:
            raise TTSError("语音合成超时") from exc
        except httpx.HTTPError as exc:
            raise TTSError(f"语音合成请求失败 {type(exc).__name__}") from exc
        if not audio:
            raise TTSError("语音合成返回空音频")
        return bytes(audio)

    # -- persistence -------------------------------------------------------

    def _save(
        self,
        *,
        profile: VoiceProfile,
        meta: dict,
        original_text: str,
        voice_text: str,
        text_lang: str,
        translated: bool,
        translate_note: str,
        endpoint: str,
        audio: bytes,
        info: WavInfo,
    ) -> dict:
        now = datetime.now(timezone.utc)
        local = now.astimezone()
        stamp = local.strftime("%Y%m%d-%H%M%S")
        turn_part = _safe_component(meta.get("turn_id", ""), "turn")[:12]
        base_name = f"{stamp}-{turn_part}"
        audio_path = self.settings.audio_dir / f"{base_name}.wav"
        counter = 1
        while audio_path.exists():
            audio_path = self.settings.audio_dir / f"{base_name}-{counter}.wav"
            counter += 1
        temporary = audio_path.with_name(f"{audio_path.name}.tmp-{os.getpid()}")
        temporary.write_bytes(audio)
        os.replace(temporary, audio_path)
        record_path = audio_path.with_suffix(".json")

        relative_file = audio_path.relative_to(self.settings.output_dir).as_posix()
        project_relative_file = _project_relative(audio_path, self.settings.root)
        project_relative_record = _project_relative(record_path, self.settings.root)
        output_relative = _project_relative(self.settings.output_dir, self.settings.root)
        template_relative = (str(profile.ref_audio_path) if self.settings.remote_gsv
                             else _project_relative(profile.ref_audio_path, self.settings.root))
        gsv_root_relative = (
            _project_relative(self.settings.gsv_root, self.settings.root)
            if self.settings.gsv_root
            else ""
        )
        gsv_python_relative = _project_relative(
            self.settings.gsv_python_path, self.settings.root
        )
        record = {
            "record_version": RECORD_VERSION,
            "plugin": PLUGIN_ID,
            "plugin_version": PLUGIN_VERSION,
            "created_at": now.isoformat(),
            "created_at_local": local.isoformat(),
            "created_ts": now.timestamp(),
            "turn_id": as_text(meta.get("turn_id", "")),
            "trace_id": as_text(meta.get("trace_id", "")),
            "message_id": as_text(meta.get("message_id", "")),
            "channel": as_text(meta.get("channel", "")),
            "conversation_type": as_text(meta.get("conversation_type", "")),
            "conversation_id": as_text(meta.get("conversation_id", "")),
            "conversation_key": as_text(meta.get("conversation_key", "")),
            "core_conversation_key": as_text(meta.get("core_conversation_key", "")),
            "tenant_id": as_text(meta.get("tenant_id", "default")),
            "user_id": as_text(meta.get("user_id", "")),
            "text": original_text,
            "voice_text": voice_text,
            "text_lang": text_lang,
            "translated": bool(translated),
            "llm_usage": meta.get('llm_usage', {}),
            "translate_note": as_text(translate_note),
            "file": project_relative_file,
            "absolute_file": str(audio_path),
            "file_uri": audio_path.as_uri(),
            "relative_file": relative_file,
            "project_relative_file": project_relative_file,
            "record_file": project_relative_record,
            "absolute_record_file": str(record_path),
            "bot_root": str(self.settings.root),
            "output_dir": output_relative,
            "absolute_output_dir": str(self.settings.output_dir),
            "output_dir_relative": output_relative,
            "audio_bytes": len(audio),
            "wav": {
                "frames": info.frames,
                "sample_rate": info.sample_rate,
                "channels": info.channels,
                "sample_width": info.sample_width,
                "duration_seconds": round(info.duration_seconds, 3),
            },
            "template": {
                "ref_audio_path": template_relative,
                "absolute_ref_audio": ("" if self.settings.remote_gsv else str(profile.ref_audio_path)),
                "path_scope": "gsv_server" if self.settings.remote_gsv else "bot_host",
                "prompt_text": profile.prompt_text,
                "prompt_lang": profile.prompt_lang,
            },
            "voice_profile": profile.active_profile,
            "model": {
                "api_url": safe_url(endpoint),
                "gpt_weights_path": profile.gpt_weights_path,
                "sovits_weights_path": profile.sovits_weights_path,
            },
            "service": {
                "remote": self.settings.remote_gsv,
                "gsv_root": gsv_root_relative,
                "absolute_gsv_root": str(self.settings.gsv_root) if self.settings.gsv_root else "",
                "gsv_python": gsv_python_relative,
                "absolute_gsv_python": str(self.settings.gsv_python_path),
            },
        }
        _write_json_atomic(record_path, record)
        _write_json_atomic(self.settings.latest_json, record)
        _write_text_atomic(self.settings.latest_txt, project_relative_file)
        _write_text_atomic(self.settings.latest_absolute_txt, str(audio_path))
        _write_text_atomic(self.settings.latest_relative_txt, project_relative_file)
        try:
            _append_json_line(
                self.settings.index_jsonl,
                {
                    "created_at": record["created_at"],
                    "turn_id": record["turn_id"],
                    "conversation_key": record["conversation_key"],
                    "file": record["file"],
                    "absolute_file": record["absolute_file"],
                    "project_relative_file": record["project_relative_file"],
                },
            )
        except OSError as exc:
            self._log(f"index.jsonl 追加失败：{type(exc).__name__}", "WARNING")
        self._write_conversation_index(meta, record, record_path)
        return record

    def _write_conversation_index(self, meta: dict, record: dict, record_path: Path) -> None:
        key = as_text(meta.get("conversation_key", "")) or "unknown"
        safe = _safe_record_key(key)
        conversation_path = self.settings.by_conversation_dir / f"{safe}.json"
        conversation_txt = self.settings.by_conversation_dir / f"{safe}.txt"
        conversation_absolute_txt = self.settings.by_conversation_dir / f"{safe}.absolute.txt"
        _write_json_atomic(conversation_path, record)
        _write_text_atomic(conversation_txt, record["file"])
        _write_text_atomic(conversation_absolute_txt, record["absolute_file"])
        conversations = _read_json(self.settings.conversations_json, {})
        if not isinstance(conversations, dict):
            conversations = {}
        conversations[key] = {
            "record_file": record["record_file"],
            "absolute_record_file": record["absolute_record_file"],
            "file": record["file"],
            "absolute_file": record["absolute_file"],
            "project_relative_file": record["project_relative_file"],
            "turn_id": record["turn_id"],
            "created_at": record["created_at"],
        }
        if len(conversations) > 500:
            ordered = sorted(
                conversations.items(),
                key=lambda item: item[1].get("created_at", "") if isinstance(item[1], dict) else "",
                reverse=True,
            )[:500]
            conversations = dict(ordered)
        _write_json_atomic(self.settings.conversations_json, conversations)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def register(ctx):
    plugin = GptsovitsVoicePlugin(ctx, Path(__file__).resolve().parent)
    ctx.provide('expression:gsv_audio', lambda: plugin)

    @ctx.hook("ingress", "observe", phase="pre", priority=10)
    async def remember_turn(raw, frame):
        # The senders select Irodori first. Avoid a second JSON envelope and synthesis.
        try:
            ctx.capability('expression:irodori_audio')
        except KeyError:
            pass
        else:
            return None
        plugin.remember_ingress(raw, frame)
        return None

    @ctx.hook("prompt.compile", "transform", phase="post", priority=9000)
    async def request_translation(packet, frame):
        return plugin.prepare_core_translation(packet, frame)

    @ctx.hook("llm.invoke", "transform", phase="post", priority=1)
    async def extract_translation(response, frame):
        return plugin.extract_core_translation(response, frame)

    @ctx.hook("delivery", "observe", phase="post", priority=9999)
    async def schedule_voice(plan, frame):
        if frame.turn_id in plugin._turn_meta:
            plugin.on_delivery(plan, frame)
        return None

    return plugin
