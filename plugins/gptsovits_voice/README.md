# GPT-SoVITS 语音生成插件（Bandoribot）

## 通过 IP 跨机生成语音

机器人机器只需要能访问 GSV 的 HTTP 服务，无需安装 GSV 或保存模型。插件设置的“GSV 服务地址（IP 与端口）”填写例如 `http://192.168.1.100:9880/tts`，其中 IP 为运行 GSV 的机器地址，不能填 `0.0.0.0`。

- 非回环地址自动使用远程模式，不会在机器人机器上启动 GSV；`gsv_path`、`gsv_python`、`gsv_config_path` 不用于远程启动，`auto_start_gsv` 自动失效。
- 每条语音配置的模型与模板音频必须位于 **GSV 机器**。模型路径推荐相对 GSV 根目录，例如 `GPT_weights/a.ckpt`、`SoVITS_weights/a.pth`；模板音频可填 `/srv/gsv/reference/a.wav`、`D:/GSV/reference/a.wav` 或相对 GSV 工作目录的 `reference/a.wav`。这些路径原样发送，不会拼上机器人本机目录，也不会自动上传文件。
- 模板文字、语种照常填写。返回音频通过 HTTP 下载到机器人本机 `output_dir/audio`，生成本机索引；QQ 等消费插件继续使用本机记录。
- 两个模型路径都留空时调用标准 `/tts`，使用服务当前模型。填写模型路径时使用 `/xcbot/tts`，需要在 GSV 机器运行本插件的 `gsv_server.py`，原版 `api_v2.py` 不提供该路由。

GSV 机器启动示例（Windows PowerShell）：先复制本插件 `gsv_server.py` 到服务机器；切换到 GSV 安装根目录，准备一份独立推理配置 `tts_remote.yaml`（从现有有效推理配置复制），然后执行：

```powershell
.\runtime\python.exe D:/plugins/gptsovits_voice/gsv_server.py -a 0.0.0.0 -p 9880 -c tts_remote.yaml
```

Linux 则使用 GSV 环境的 Python，保持 GSV 根目录为工作目录。`0.0.0.0` 用于服务端监听；机器人配置填写服务机器的实际 IP。放行两台机器之间的 TCP 9880 访问，只对可信内网或 VPN 开放该服务。插件的 GSV 请求直接连接目标地址，不读取系统 HTTP 代理。

远程不可达时，`wait_audio()` 延续 `service_not_started` / “GSV 服务未启动”的异常约定；TCP 连通不保证模型和模板有效，推理错误查看 GSV 机器控制台。本机 `127.0.0.1` 模式保留原来的自动启动与本地模板路径解析规则。


## NapCatQQ 异步音频交接（2.1.0）

启用 NapCatQQ 的“发送 GSV 插件生成的音频”后，QQ 文本先发，GSV 完成后由 NapCatQQ 补发音频。GSV 的 `channels` 必须包含 `napcatqq`，并允许目标群/私聊；仅开启 QQ 发送开关不会绕过生成策略。

插件提供 `expression:gsv_audio` 能力，工厂返回当前注册实例，支持 `await wait_audio(turn_id, timeout=600)`、`discard_audio(turn_id)` 和 `release_audio(record)`。按回合等待已排队任务，服务可连接但跳过/未生成返回 None；服务未监听时抛出带 `code="service_not_started"` 的异常，消息为“GSV 服务未启动”；等待超时不取消合成本身；discard 会清理晚到结果。记录新增标准 JSON 格式的 `core_conversation_key` 与 `tenant_id`，保留旧版 `conversation_key` 格式供既有消费者使用。

NapCatQQ 校验回合、会话、用户与原文后发送 base64 音频，再通过上述能力清理 WAV、sidecar 和仍匹配该文件的 latest/会话索引，不影响较新结果。`index.jsonl` 仍是历史生成审计，并非实时文件队列；已消费文件可能不再存在。其他消费者需要保留 QQ 同一条音频时应另行复制。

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
6. Windows 打开独立可见控制台显示 stdout/stderr；非 Windows 分离运行并写入 `gsv_service.log`；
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
  "plugin_version": "V1.0",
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


## 2.1 更新：控制台与语音存档

Windows 自动启动的 GSV 使用独立可见控制台，推理进度和错误直接显示在窗口中。已有端口/进程会复用；升级后需关闭旧后台 GSV 再重启 Bandoribot，才能看到新窗口。非 Windows 继续写 gsv_service.log。
服务启动已移到 host_entry 生命周期，配置校验不会启动服务；退出或重载会取消旧合成任务，GSV 控制台保留并供下次复用。

在插件配置中编辑 `voice_profiles`（JSON 对象），以存档名作为键，每份存档填写以下五项：

```json
{
  "角色A": {
    "gpt_weights_path": "GPT_weights_v2ProPlus/a.ckpt",
    "sovits_weights_path": "SoVITS_weights_v2ProPlus/a.pth",
    "ref_audio_path": "../XcBot_GPTsovits/reference.wav",
    "prompt_text": "模板音频中实际说出的文字",
    "prompt_lang": "all_ja"
  }
}
```

把 `active_profile` 设置为 `角色A` 并保存即可切换。可以增加任意多个命名存档。路径解析规则沿用旧字段；存档不存在或缺少字段会拒绝加载，避免误用其他角色。当前存档名写入生成记录的 `voice_profile`。留空则继续使用旧版独立配置。

没有语音时先看 `data/gptsovits_voice/gptsovits_voice.log`：会记录排队、频道/白名单跳过原因、合成失败和成功。群聊白名单为空代表所有群聊跳过；WebUI 测试需在 channels 中加入 web，并允许对应私聊。服务启动成功不代表会话通过了语音过滤。

QQ 适配器实际频道名是 `napcatqq`，允许频道必须包含它；新版默认值已包含 `qq,napcatqq,l2dviewerex`。

### 可视化语音配置
插件设置提供“语音配置”列表，可新增、编辑、删除配置。每条包含名称、GPT/SoVITS 模型路径、模板音频、文字与语种；用“当前使用的配置”下拉框选择，点击“保存设置并应用”后下一轮生效。名称不能为空或重复，至少保留一条配置。旧版独立字段会自动显示为默认配置。


## 其他插件调用与服务未启动

插件启用和 GSV 服务运行是两个独立状态。通过 SDK 获取当前实例：

```python
provider = ctx.capability("expression:gsv_audio")()
try:
    record = await provider.wait_audio(turn_id, timeout=600)
except Exception as exc:
    if getattr(exc, "code", None) == "service_not_started":
        # 将此状态交给调用插件处理，例如记录日志或继续发送文字。
        result = {"ok": False, "code": exc.code, "message": str(exc)}
    else:
        raise
```

`wait_audio` 的返回约定：

| 情况 | 结果 |
|---|---|
| API 端口未监听（包括关闭、启动加载中或连接失败） | 立即抛出 `ServiceNotStartedError`，`code=service_not_started`，消息为 `GSV 服务未启动` |
| 服务可连接，当前回合已生成 | 返回音频记录 dict |
| 服务可连接，回合未排队或被过滤 | 返回 `None` |
| 等待任务超时 | 抛出 `TimeoutError`，不取消合成任务 |

检查基于配置的 API 主机和端口能否建立 TCP 连接，不代表模型已可推理；HTTP 错误仍按合成失败处理。调用 `wait_audio` 不负责启动 GSV，也不会因返回未启动而取消已有任务。自动启动仍由宿主生命周期和生成流程负责；首次启动加载期间调用方可稍后重试，或使用 `discard_audio(turn_id)` 放弃并清理晚到结果。

插件整体停用时，registry 不提供该能力；调用插件应区分“能力不存在”和“插件启用但 GSV 未启动”。消费者需要声明对 `gptsovits_voice` 的依赖以确保加载顺序。


## 自动清理未使用音频

插件设置新增“自动清理过期未使用音频”开关（默认关闭），以及“未使用音频保留时长（分钟）”（默认 60，范围 1–43200）。保存并应用后生效；开启时宿主启动后扫描一次，此后每分钟扫描，因此实际删除可能比设定时间晚约一分钟。

未使用时长从生成时间计算；调用 `wait_audio()` 成功取得记录或 `touch_audio(record)` 会把最近使用时间写入 sidecar，重启后仍保留。消费者取音频后另有 10 分钟保护期，长时间使用时可再次调用 `touch_audio(record)` 续期。直接读取 WAV 或 latest.json 的消费者需要主动调用 touch_audio，否则无法获知其使用情况，不依赖文件系统访问时间。

清理仅针对机器人本机 output_dir/audio 内可验证为本插件生成的 WAV 和配套 JSON；跳过没有有效记录的文件及符号链接，不操作 GSV 服务器的模型、模板音频或其他目录。删除后同步移除仍指向该音频的 latest 与会话索引，不影响较新结果；index.jsonl 保留历史审计。生成任务未完成时不清理。关闭开关后停止定时清理，NapCatQQ 消费成功后的 release_audio 清理仍独立生效。


## 主回复同时生成语音译文（2026-12-08）

启用“语音翻译”后，通过核心 `prompt.compile` Hook 为允许生成语音的回合追加输出协议，主回复模型在同一次请求中返回 `reply` 原文与 `voice_translation` 译文。`llm.invoke` 返回时拆分：只有原文继续进入安全校验、投递、Web 聊天、QQ 文字和聊天历史；译文按 turn_id 暂存在插件内，由当前回合合成任务读取，不进入正文。无需修改 Web 聊天展示逻辑。

不再在主回复结束后额外调用翻译模型。目标语言仍由“翻译目标语言”选择；旧 translate_api_base、translate_model、translate_api_key、translate_timeout 字段仅兼容保存，不再生效。模型须遵守 JSON 输出协议；这会增加一次主回复的输出 token，实际提速取决于模型和网络，但省去了独立翻译请求的往返与排队。

缺少译文或译文超出合成上限时使用原文；核心校验或其他插件改变正文后，不使用与最终正文不一致的译文。模型忽略协议返回普通文本时保留原回复并使用原文合成；JSON 损坏时尝试恢复完整 reply 字符串。只有无法恢复原文的结构输出才显示“回复生成失败，请重试。”，并跳过该回合音频，防止错误提示被朗读。关闭翻译或会话不允许生成语音时不改变模型输出格式。

此节替代旧版独立翻译 API 的用法说明。保存设置并重载插件后生效。


### JSON 输出约束与多段音频完整性修复

主回复翻译开启时，通过 PromptPacket.generation_params 将 response_format={"type":"json_object"} 传递到模型 API，而非仅依赖提示词。模型服务必须支持 JSON 输出模式；不支持时会返回接口错误，不静默移除约束。原文和译文拆分后才进入正文校验和发送。

多段文字按换行逐段请求非流式 WAV（batch_size=1、split_bucket=false），按顺序合并 PCM 并重新写入单一 WAV 头。日志记录各段时长；最终语音文件时长应为各段之和。任意一段失败时不发布半成品文件，不更新 latest。重启核心服务以加载新的 PromptPacket 与模型请求参数。


### 协议位置与诊断

核心先完成原始 system、历史和动态上下文预算处理，再运行 prompt.compile 后置 Hook。GSV 在 system 末尾追加翻译协议，并在最后一条 user 消息的动态上下文之后追加格式提醒；此后的预算检查超限会报错，不会静默裁切协议。人设的 persona.locked_exceeds_cap 仅是建议预算提示。

输出协议不自动改写用户的字数限制。WebUI 的 user.md 编辑处会提示：如需设置回复字数限制，请注明“仅限制原文”，以免影响附加输出。JSON 字符串输出会解包引号并回退原文，而不是直接展示 JSON 引号。诊断日志包含“核心翻译协议已拼接”的位置、长度、目标语种，以及提供商发送前的“模型结构化请求”参数和消息长度，不记录完整人设和回复内容。实际译文成功时记录“核心译文已提取”；未生成译文仍按回退策略处理，不应将 JSON 模式等同于译文必定生成。


### JSON 模式兼容性

“翻译强制 JSON 模式”默认关闭。翻译仍通过提示词要求 reply/voice_translation JSON 并正常提取，但不额外发送 response_format=json_object，以减少某些提供商 JSON 模式空正文问题。需要 API 强制结构时可手动开启；不影响其他插件主动设置的 response_format。核心新增空响应诊断只记录字段类型、长度、finish_reason 与是否拒绝，不记录正文或推理内容。此兼容选项不能保证解决所有服务端空响应。
