# GPT-SoVITS 语音生成插件（Bandoribot）

在 LLM 回复通过 S7 校验、S8 生成投递计划后，把回复交给 GPT-SoVITS 合成 WAV，并写入固定的“消费目录”。插件本身**不发送**消息；QQ、L2DViewerEX 或其他发送插件只需读取 `latest.json` / `conversations.json` 即可拿到音频。

本版本（2.0.0）的重点变化：

- 不再调用 `XcBot_GPTsovits/start_gptsovits_api.bat`；
- 启动脚本内置为 `gsv_server.py`，由插件用 GSV 自带 Python 启动；
- 用户只需填写 GSV 软件根目录，**不需要修改 GSV 源码**；
- 配置路径改为相对路径优先；
- 默认音频目录改为相对 Bandoribot 根目录的 `data/gptsovits_voice`；
- 音频记录同时提供绝对路径、项目相对路径和输出目录相对路径。

## 1. 安装

本仓库放置两份完全相同的插件：

```text
G:\Repository\chatbot\Bandoribot\plugins\gptsovits_voice\
G:\Repository\chatbot\plugins\gptsovits_voice\
```

Bandoribot 实际加载的是第一份；第二份是共享副本。修改时请同步两份。

目录内容：

```text
gptsovits_voice/
├─ manifest.yaml
├─ config.schema.json
├─ plugin.py
├─ gsv_server.py          # 内置 GSV 启动包装器，由 GSV 自带 Python 执行
├─ README.md
└─ tests/test_plugin.py
```

启用方式：启动 Bandoribot 后打开 WebUI「插件」页，展开「GPT-SoVITS 语音生成」，填写设置并保存，然后启用插件。保存或启停会立即重建插件 registry，下一回合生效。

## 2. 路径规则（相对路径优先）

| 设置 | 相对基准 | 默认值 |
|---|---|---|
| `gsv_path` | Bandoribot 根目录 | 空，需填写 |
| `ref_audio_path` | Bandoribot 根目录（也尝试插件目录、GSV 根目录） | `../XcBot_GPTsovits/そこの…mp3` |
| `output_dir` | Bandoribot 根目录 | `data/gptsovits_voice` |
| `gsv_python` | GSV 根目录 | `runtime/python.exe` |
| `gsv_config_path` | GSV 根目录 | 空，自动查找 |
| `gpt_weights_path` | GSV 根目录 | 空，使用当前模型 |
| `sovits_weights_path` | GSV 根目录 | 空，使用当前模型 |

绝对路径仍可用于特殊布局，但推荐使用相对路径，便于整个工作区迁移。

`gsv_path` 示例（相对 Bandoribot 根目录）：

```text
../../../Mine/odd/GPT-SoVITS-v2pro-20250604-nvidia50
```

如果 GSV 与 Bandoribot 在同一层：

```text
../XcBot_GPTsovits
```

注意：`../XcBot_GPTsovits` 只是目录示例；内置启动器要求该目录内实际有 `api_v2.py`、GSV 的 Python 运行时和推理配置。真正的 GSV 软件根目录通常是 `GPT-SoVITS-v2pro-...` 这一层。

## 3. 自动启动与“是否需要改造 GSV”

**不需要修改 GSV 源码。**

插件启动 GSV 时执行的是：

```text
<GSV根目录>/runtime/python.exe <插件目录>/gsv_server.py -a 127.0.0.1 -p 9880 -c <插件数据目录>/server/tts_infer.yaml
```

`gsv_server.py` 由插件携带，它：

1. 以 GSV 根目录为工作目录启动；
2. `import api_v2`，复用 GSV 自带的 FastAPI 应用、TTS 管线和模型加载逻辑；
3. 在内存中追加 `/xcbot/tts` 路由，实现按请求切换 GPT/SoVITS 模型；
4. 不修改 GSV 的 `api_v2.py` 或其它源码；
5. 启动前把 GSV 的推理配置复制到插件自己的 `data/gptsovits_voice/server/tts_infer.yaml`，模型切换只写这份副本，不写 GSV 安装目录。

启动流程：

1. 插件 `enabled` 为真且 `auto_start_gsv` 为真；
2. `api_url` 主机是 `127.0.0.1` / `localhost` / `::1`；
3. API 端口未监听；
4. 根据 `gsv_path` 找到 GSV 根目录；
5. 找到 `gsv_python`、内置 `gsv_server.py` 和 GSV 配置；
6. 以隐藏、分离进程启动，stdout/stderr 写入 `gsv_service.log`；
7. `gsv_service.pid` 记录服务进程 PID。

已有服务（端口已监听）或已有存活进程时不会重复启动。首次合成遇到连接失败时会等待端口就绪，最长 `service_start_timeout` 秒。

**GSV 侧前提条件**：

- GSV 根目录存在 `api_v2.py`；
- 存在可执行的 `runtime/python.exe`（或通过 `gsv_python` 指定）；
- GSV 运行时自带 `fastapi` / `uvicorn`（官方 `api_v2.py` 已包含）；
- 存在 `tts_xcbot.yaml`、`tts_infer.yaml` 或 `GPT_SoVITS/configs/tts_infer.yaml` 之一，或通过 `gsv_config_path` 指定。

如果 GSV 版本改动了 `api_v2.APP`、`TTS_Request`、`tts_handle` 或 `pipeline` 的结构，内置 `gsv_server.py` 可能需要适配；这仍然不需要修改 GSV 源码，只改插件里的包装器。如果不想使用内置启动，关闭 `auto_start_gsv` 并把 `api_url` 指向现有服务即可。

停止服务：

- 使用 GSV 自带的停止脚本；或
- 结束 `gsv_service.pid` 中的 PID；或
- 直接关闭对应 Python 进程。

插件停用后不会自动停止已经拉起的 GSV 进程。

## 4. 白名单与频道

- `whitelist_groups`：群号。支持 `123`、`group:123`，用逗号/空格/换行分隔。
- `whitelist_users`：私聊用户 ID。只在 `allow_all_private` 关闭时生效。
- `allow_all_private`：开启后所有私聊都生成。
- `channels`：按 `RawInput.channel` 过滤。默认 `qq,l2dviewerex`；填 `*` 表示所有频道。WebUI/CLI 调试时可加 `web,cli`。

注意：当前 Bandoribot 默认只有 `web` / `cli` 通道，还没有 QQ 适配器。真正接入 QQ 后，适配器必须在 `RawInput` 中保留原始群号/用户号，白名单才能按预期工作。

## 5. 模型选择

两条路径都填时，插件请求内置服务的 `/xcbot/tts`：

```json
{
  "gpt_weights_path": "GPT_weights_v2ProPlus/xxx.ckpt",
  "sovits_weights_path": "SoVITS_weights_v2ProPlus/xxx.pth",
  "...": "其它 TTS 参数"
}
```

两条都留空时请求 `/tts`，使用 GSV 配置当前加载的模型。

只填一条会被拒绝并记录日志。模型路径相对于 **GSV 根目录**，例如：

```text
GPT_weights_v2ProPlus/MyGO_要乐奈_v2pp.ckpt
SoVITS_weights_v2ProPlus/MyGO_要乐奈_v2pp.pth
```

内置 `gsv_server.py` 会校验模型文件必须在 GSV 根目录的 `GPT_weights*` / `SoVITS_weights*` 或 `GPT_SoVITS/pretrained_models` 下。

## 6. 模板音频

| 设置 | 说明 |
|---|---|
| `ref_audio_path` | 模板音频路径，相对 Bandoribot 根目录；插件会转成绝对路径后交给 GSV。 |
| `prompt_text` | 模板音频中实际说出的文字，必须与音频逐字一致。 |
| `prompt_lang` | 模板音频语种：`all_zh` / `all_ja` / `all_ko` / `en`。 |

参考音频的语种和文本不匹配会明显影响音质。换音色时同时换模板音频、参考文本和参考语种。相对 `ref_audio_path` 会在本机解析成绝对路径，因此只适用于本机 GSV；如果 `api_url` 指向远程主机，请填写远端主机可读的路径。

## 7. 语种匹配与翻译

### 7.1 自动匹配

`auto_text_lang` 默认开启。算法与 XcBot 的 `gptsovits_voice` 一致：

- 去掉标点后按短句统计字母脚本；
- 日语假名计入日语，韩文计入韩语，拉丁字母计入英语；
- 汉字默认中文；同一句里出现假名时汉字计入日语，出现韩文时计入韩语；
- 日语、英语、韩语任一占比**严格超过 75%** 时使用该语种，否则使用 `all_zh`。

日志会记录本次结果和占比。

### 7.2 翻译

`translate_enabled` 开启后：

1. 先检测原文语种；如果已经是目标语言，跳过翻译；
2. 否则调用 OpenAI 兼容的 `/chat/completions` 把回复翻译成 `translate_language`；
3. 翻译成功：用译文合成，`text_lang` 取目标语言；
4. 翻译失败、译文为空或过长：回退原文，再走自动匹配/手填兜底。

翻译模型默认读取 `Bandoribot/config.yaml` 的第一个 `llm.providers`（`base_url`、`model`、`api_key` 或 `key_env`），因此通常不需要重复填 Key。需要更便宜的翻译模型时填写：

- `translate_api_base`：例如 `https://api.deepseek.com`；
- `translate_model`：例如 `deepseek-chat`；
- `translate_api_key`：留空则复用主模型 Key；
- `translate_timeout`：默认 30 秒。

## 8. 音频落盘契约（供其他插件调用）

### 8.1 默认目录

```text
Bandoribot/data/gptsovits_voice/
```

`output_dir` 默认 `data/gptsovits_voice`，相对 Bandoribot 根目录；也可填绝对路径。

### 8.2 文件布局

```text
data/gptsovits_voice/
├─ audio/
│  ├─ 20261206-193500-<turnid>.wav
│  └─ 20261206-193500-<turnid>.json
├─ latest.json                     # 最近一次成功合成（全局）
├─ latest.txt                      # 最近一次 WAV 的项目相对路径
├─ latest-absolute.txt             # 最近一次 WAV 的绝对路径
├─ latest-relative.txt             # 最近一次 WAV 的项目相对路径（别名）
├─ conversations.json              # conversation_key -> 最近记录摘要
├─ by_conversation/
│  ├─ <安全化key>-<hash>.json
│  └─ <安全化key>-<hash>.txt
├─ index.jsonl                     # 追加式摘要索引
├─ server/tts_infer.yaml           # 插件数据目录中的 GSV 配置副本
├─ gptsovits_voice.log             # 插件日志
├─ gsv_service.log                 # 内置 GSV 服务输出
└─ gsv_service.pid                 # 服务进程 PID
```

### 8.3 记录字段

```json
{
  "record_version": 2,
  "plugin": "gptsovits_voice",
  "plugin_version": "2.0.0",
  "created_at": "2026-12-06T11:35:00+00:00",
  "created_at_local": "2026-12-06T19:35:00+08:00",
  "turn_id": "…",
  "trace_id": "…",
  "channel": "qq",
  "conversation_type": "group",
  "conversation_id": "123456",
  "conversation_key": "default:qq:group:123456",
  "user_id": "42",
  "text": "LLM 原始回复",
  "voice_text": "实际送去合成的文本（可能是译文）",
  "text_lang": "all_zh",
  "translated": false,
  "translate_note": "",
  "file": "data/gptsovits_voice/audio/xxx.wav",
  "absolute_file": "G:\\Repository\\chatbot\\Bandoribot\\data\\gptsovits_voice\\audio\\xxx.wav",
  "file_uri": "file:///G:/Repository/chatbot/Bandoribot/data/gptsovits_voice/audio/xxx.wav",
  "relative_file": "audio/xxx.wav",
  "project_relative_file": "data/gptsovits_voice/audio/xxx.wav",
  "record_file": "data/gptsovits_voice/audio/xxx.json",
  "absolute_record_file": "G:\\...\\xxx.json",
  "bot_root": "G:\\Repository\\chatbot\\Bandoribot",
  "output_dir": "data/gptsovits_voice",
  "absolute_output_dir": "G:\\Repository\\chatbot\\Bandoribot\\data\\gptsovits_voice",
  "output_dir_relative": "data/gptsovits_voice",
  "audio_bytes": 123456,
  "wav": {
    "frames": 48000,
    "sample_rate": 32000,
    "channels": 1,
    "sample_width": 2,
    "duration_seconds": 1.5
  },
  "template": {
    "ref_audio_path": "../XcBot_GPTsovits/template.mp3",
    "absolute_ref_audio": "G:\\Repository\\chatbot\\XcBot_GPTsovits\\template.mp3",
    "prompt_text": "模板文本",
    "prompt_lang": "all_ja"
  },
  "model": {
    "api_url": "http://127.0.0.1:9880/tts",
    "gpt_weights_path": "",
    "sovits_weights_path": ""
  },
  "service": {
    "gsv_root": "../../../Mine/odd/GPT-SoVITS-v2pro-...",
    "absolute_gsv_root": "G:\\Mine\\odd\\GPT-SoVITS-v2pro-...",
    "gsv_python": "../../../Mine/odd/GPT-SoVITS-v2pro-.../runtime/python.exe",
    "absolute_gsv_python": "G:\\Mine\\odd\\GPT-SoVITS-v2pro-...\\runtime\\python.exe"
  }
}
```

- `file` 是相对 Bandoribot 根目录的路径，作为主路径。
- `absolute_file` 是绝对路径，方便立即播放/转码。
- `project_relative_file` 与 `file` 相同，保留给更明确的调用方。
- `relative_file` 是相对输出目录的路径。
- `latest.txt` / `latest-relative.txt` 保存 `project_relative_file`；`latest-absolute.txt` 保存 `absolute_file`。

### 8.4 其他插件读取示例

读取全局最近一条，使用相对路径：

```python
import json
from pathlib import Path

BOT_ROOT = Path(r"G:\Repository\chatbot\Bandoribot")
INDEX = BOT_ROOT / "data" / "gptsovits_voice"
record = json.loads((INDEX / "latest.json").read_text("utf-8"))
audio_path = BOT_ROOT / record["project_relative_file"]
```

读取绝对路径（最直接）：

```python
audio_path = Path(record["absolute_file"])
```

按会话读取：

```python
record = json.loads((INDEX / "conversations.json").read_text("utf-8"))[
    "default:qq:group:123456"
]
audio_path = BOT_ROOT / record["file"]  # 或 Path(record["absolute_file"])
```

等待当前回合的音频：

```python
async def wait_for_turn(turn_id: str, timeout: float = 30.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        data = json.loads((INDEX / "latest.json").read_text("utf-8"))
        if data["turn_id"] == turn_id:
            return data
        await asyncio.sleep(0.25)
    return None
```

QQ 发送端通常把 `BOT_ROOT / record["file"]` 或 `record["absolute_file"]` 转成 OneBot `record` 段；L2DViewerEX 端通常读取本地路径或通过本地 HTTP 暴露 `audio/`。**本插件不包含发送代码**。QQ 若只接受 mp3/silk，发送端还需自行转码；插件保留 GSV 原始 WAV，便于无损转码。

## 9. 日志与排查

| 现象 | 排查 |
|---|---|
| 没有 `latest.json` | 插件是否启用、`enabled` 是否为真、白名单/频道是否匹配；看 `gptsovits_voice.log`。 |
| `未启动 GSV：请填写 gsv_path` | 填写 GSV 软件根目录（相对 Bandoribot 根目录）。 |
| `找不到 Python 运行时` | 检查 `gsv_path` 下的 `runtime/python.exe`，或修改 `gsv_python`。 |
| `找不到 tts_xcbot.yaml / tts_infer.yaml` | 指定 `gsv_config_path`，或确认 GSV 自带 `GPT_SoVITS/configs/tts_infer.yaml`。 |
| `Connection refused` | 看 `gsv_service.log`；端口是否与 `api_url` 一致；GSV 首次加载是否超时。 |
| `HTTP 404` | 内置服务未启动，或请求了不支持 `/xcbot/tts` 的外部 API。 |
| `HTTP 400 invalid-path` | 模型路径不在 GSV 根目录允许范围，或扩展名不是 `.ckpt` / `.pth`。 |
| `HTTP 503 / load-failed` | 权重不配套、显存不足或模型正在加载；看 GSV 服务日志。 |
| `不是有效的非空 WAV` | API 返回 JSON/错误页；检查 API 地址、模型和模板音频。 |
| 翻译总是回退 | 检查主 provider 的 Key、`translate_api_base` / `translate_model`。 |
| 模板音频被拒绝 | `ref_audio_path` 解析后的绝对路径必须能被 GSV 进程读取。 |

日志只记录会话号、回合号、语种、时长和异常类型，不记录完整聊天正文或 API Key。音频与 JSON 记录包含正文，属于本地数据。

## 10. 测试

在 Bandoribot 项目根目录：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:GSV_TEST_ROOT = "G:\Repository\chatbot\plugins\.test-tmp\gptsovits_voice"
.\.venv\Scripts\python.exe -m pytest plugins/gptsovits_voice/tests -q -p no:cacheprovider
```

测试覆盖：

- 语种检测、文本清理、`/tts` ↔ `/xcbot/tts` 地址归一化；
- 白名单、私聊、频道过滤；
- 模型选择、单模型路径拒绝；
- 翻译成功 / 失败回退 / 已是目标语言跳过；
- WAV 校验、`latest.json`、`latest-relative.txt`、`conversations.json`、`index.jsonl` 落盘；
- 相对 `gsv_path`、相对模板音频、内置 `gsv_server.py` 命令与配置复制；
- 插件 manifest 与 Hook 注册一致性。

## 11. 边界

- 插件是同进程可信 Python 代码，导入边界检查不是安全沙箱。
- 不修改 Bandoribot 核心、SQLite 或 S10 事务。
- 不实现 QQ / L2DViewerEX 发送，只提供音频和记录。
- 主动发言（proactive）回合不会经过 S0 `ingress`，当前版本不会为主动发言生成语音。
- 插件停用后已经拉起的 GSV 进程不会自动停止；使用 PID/进程管理或 GSV 自带停止方式。
- 内置 `gsv_server.py` 依赖 GSV `api_v2.py` 的公开对象；如果 GSV 大版本改动，需要更新插件的包装器，但仍不需要修改 GSV 源码。
