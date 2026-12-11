# Bandoribot

Python 3.12+，中文 WebUI，默认本地 SQLite，前端无需 Node 构建。当前集成 GPT-SoVITS 语音、Live2DViewerEX/LuvPet 角色联动、NapCatQQ WebSocket 与主动回复扩展。插件通过通用宿主接口加载，可替换主动调度等核心服务。

## 启动

第一次启动需在 PowerShell 中运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m core.http
```

之后启动可在PowerShell 中运行：
```powershell
.\.venv\Scripts\python.exe -m core.http
```

Windows 下也可以直接双击 `start.bat`，或在 PowerShell 中运行 `.\start.bat`。

打开 <http://127.0.0.1:8765>。不附带远程访问认证系统。

未配置模型时显示，回复由 Fake Provider 生成，用于检查流程。CLI 与 WebUI 共用内核：

```powershell
.\.venv\Scripts\python.exe -m core.cli --message "你好"
.\.venv\Scripts\python.exe -m core.cli
# 可选参数：--config 自定义.yaml；--conversation 会话名
.\.venv\Scripts\python.exe -m core.http --port 8766
```

## 配置真实模型

在「核心配置 → 模型提供商」中直接填写 **API Key**，点击「校验并保存」即可，下一回合生效，无需重启。保存后输入框为空并显示「已保存，留空保留原密钥」；填写新值可替换，勾选「清除已保存的 API Key」后保存可移除。

直接填写的密钥保存在本机 `config.yaml`，GET 配置接口与高级配置编辑器不会返回密钥正文；该文件已在 `.gitignore` 中排除。密钥以本地明文形式保存，请妥善保管配置文件。使用 WebUI 密钥时，无需设置环境变量。

也保留环境变量方式：在启动服务的同一 PowerShell 中设置 `$env:OPENAI_API_KEY = "你的密钥"`，在「密钥环境变量名（可选）」填写 `OPENAI_API_KEY`。直接填写的 API Key 优先于环境变量；只修改环境变量时需重启服务。

提供商的 id 自行命名，模型名填写实际模型，Base URL 填写 API 根地址。程序追加 `/chat/completions`，使用非流式 Chat Completions 协议。配置真实提供商后失败会明确报错，不回退演示回复。

配置通过 schema 校验后保存，新回合生效；在途回合保留原快照。未创建配置文件时使用内置默认值，可参考 `config.example.yaml`。

## 控制台运行日志

启动后默认输出带时间与级别的 INFO 日志：启动状态、消息接收、聊天回复、回合编号、模型/提供商、调用次数、耗时与 usage。警告包含预算调整、重试、插件故障和中断；错误包含调用与提交失败。聊天文本单项最多显示 4000 字符，多行会转义；密钥自动脱敏，完整 Prompt 不输出。日志只输出控制台，不自动写入日志文件。

```powershell
# 查看每个阶段的执行耗时
.\.venv\Scripts\python.exe -m core.http --log-level DEBUG
# 只看警告与错误
.\.venv\Scripts\python.exe -m core.http --log-level WARNING
```

CLI 同样支持 `--log-level`。日志现包含聊天正文，持久 trace 只保存摘要与 hash。

## 已实现的核心

| 阶段 | 行为 |
|---|---|
| S0–S2 | 去重、自身消息过滤、归一化、身份与人格解析 |
| S3 | 策略链 + 可选 judge off/shadow/on；wait / silent 直接提交审计 |
| S4–S5 | 会话历史、记忆/关系/摘要、九段 Prompt、预算裁剪与原因 |
| S6 | Fake / OpenAI-compatible、路由、Agent、插件/MCP 工具、审批与 usage |
| S7 | schema、SafetyGate、固定清理顺序、空输出与长度报告、一次重新生成 |
| S8–S9 | 分段、引用、延迟、回执；明确失败重试一次，unknown 不重发 |
| S10 | 原子幂等提交、消息/回执/关系/情绪/outbox/trace/审计与失败恢复 |

按完整 ConversationKey（tenant/channel/type/id/thread）隔离。群聊排队，私聊默认打断；重复投递不会打断原回合，旧代次即使忽略取消也不能发送迟到回复。四层记忆使用独立的角色/稳定用户/会话可见性；原话与摘要始终隔离。身份模式保留 separate（默认）、hybrid、same 用于旧身份与关系（下次更新会删除）。

人格使用 `personas/<id>/persona.yaml`。`persona_mode: legacy` 时把 `A_*.md` 按文件名排序后与 `soul.md` 按原字节解码拼接；`persona_mode: unitized` 时从 `persona_units.json` 读取结构化单元，按 scope、known_by、状态、时效与替代关系过滤后确定性渲染，标签不进入 Prompt。触发名字来自当前选中人格的 `trigger_names`，切换人格后随之变化。启动时加载人格，别名冲突会失败；每回合开始时冻结人格快照，UI 保存和插件改动都从下一回合生效。

聊天对象档案（原 `user.md`）按规范化 subject 绑定：Web 私聊、QQ 私聊各自独立，QQ 群聊默认按“群 + 发言人”隔离。档案带版本、可合并/软删除，合并后源 subject 会解析到目标档案，且可恢复。档案只在当前发言人身份可解析时加载。档案作为不可信动态上下文单独计预算、按完整段落裁剪（动态预算不足时整块丢弃），不会进入锁定 system 区。人格/聊天对象依赖 `config.yaml` 的 `subjects.profile_max_chars` 与 `subjects.profile_budget`，超出时给出可读裁剪原因。

默认预算为 32000，预留输出 1000；历史最多 60 轮、3000 估算 token，尽量保留 6 轮。token 使用字符估算，trace 记录所有裁剪原因；A/soul 与全部人格单元都不裁改，当前消息与锁定内容超总预算时明确失败。内置四宫宁月人格约 1.3 万字符，若使用更小的模型上下文，请在「核心配置」中下调预算并精简人设。模型上下文限制应在配置中留出余量。

SafetyGate 是不可绕过的本地规则门：检测配置中的 `blocked_terms`、阻止进程密钥回显、清理控制字符与分析标签，不提供完整语义内容审核。

关系 key 使用 `tenant_id + persona_id + person_id` 的规范化摘要，同一用户与不同角色互不影响；会话心情仍按会话保存。

（未完成）记忆排序在通过租户、角色/用户/会话、audience、证据、置信度、替代/过期过滤之后才计算：`relevance × confidence × importance × decay`。`importance` 为 0–1，默认 0.5，来源分为 admin/extractor/migration/default；衰减半衰期默认 180 天，可按 kind 覆盖，pinned 只提供可配置的衰减下限，不能绕过可见性/过期/替代/数量上限。管理页显示重要度、创建时间、衰减预览与来源。

## WebUI 与数据

界面参考 XcBot 的侧栏、卡片和聊天室交互，加入记忆、身份共享、关系情绪、主动开口、工具/MCP、摘要冷历史和后台任务管理。聊天室在发送时立即显示用户气泡，模型回合结束后以持久化消息替换；会话支持重命名与删除，删除会清理该会话的消息、回合、摘要、主动状态和会话级记忆。

插件页采用纵向可展开卡片：根据插件 `config_schema` 渲染文本框、选项框、开关和数字框，保存或切换开关后立即应用并重建 registry。新增「运行流程」页显示 S0–S10、输入/输出通道、启用插件的挂载点与当前活动阶段；概览新增总 token、分会话 token 和最近单次调用，运行追踪改为左侧易读摘要、右侧阶段/插件/用量明细与原始 JSON。

- `data/subject_profiles/`：按 subject ID 的 sha256 命名的聊天对象档案 JSON（正文、版本、更新时间、合并/删除状态），不按角色目录存放。
- trace：阶段、插件、耗时、usage、hash、裁剪原因；不保存完整 Prompt、用户正文或提供商错误原文。
- Web/CLI 的 delivered 表示本地通道接受，不能解释为远端用户阅读。failed/unknown 分段保留在回执中，不进入已确认助手历史。
- 若发送后提交失败，返回 `commit_failed`；概览提供「仅重试提交」，不会重新调用模型或发送。恢复上下文保留在当前进程内，重启后不支持恢复该未提交回合。
- 插件为同进程受信代码。

API 及插件契约见 [DEVELOPMENT.md](DEVELOPMENT.md)，插件编写、配置 Schema、能力与调试见 [PLUGIN_GUIDE.md](PLUGIN_GUIDE.md)


## 插件使用方法


### NapCatQQ：QQ 消息接入

1. 启动 NapCat 并登录 QQ，开启WebSocket 服务端，地址应同时支持事件和 API，例如 `ws://127.0.0.1:3001`。
2. 在插件页填写 WebSocket 地址和访问 Token。
3. 按需配置群聊、私聊放行范围及唤醒规则，保存并启用。
4. 需要识图时选择支持图片输入的视觉提供商；需要解析用户语音时，先准备并启用 ASR，再开启 QQ 插件的语音识别选项。
5. 需要回复语音时，同时启用 GPT-SoVITS 和本插件的「发送 GSV 插件生成的音频」。

详细配置、媒体上下文与排障见 [NapCatQQ 使用说明](plugins/napcatqq/README.md)。

### GPT-SoVITS：回复语音生成

1. 准备可用的 GPT-SoVITS 推理环境、模型、参考音频及对应参考文字，在插件页填写服务地址，例如 `http://127.0.0.1:9880/tts`。
2. 设置允许生成语音的频道和群聊／私聊范围，保存并启用。
3. 跨机器使用时填写 GSV 主机的实际 IP；模型和参考音频路径均以GSV主机为准。
4. 在 NapCatQQ、LuvPet 或 Live2DViewerEX 插件中打开对应音频发送选项。GSV 本身只合成和提供音频，不直接向聊天通道发送消息。

启动命令、远程部署及音频消费接口见 [GPT-SoVITS 使用说明](plugins/gptsovits_voice/README.md)。

### LuvPet：桌宠气泡、动作与语音

1. 在 LuvPet「设置 → ExAPI 本机控制」启用控制，将显示的地址填入插件。
2. 新增配置方案，导入本机 LPK、WPK 或模型 JSON，点击「解析并分类」，按服装编辑动作、表情、心情映射及资源含义。
3. 选择当前配置、服装和模型槽位；在 LuvPet 中手动加载匹配的模型与服装。设置镜像频道，例如 Web 聊天使用 `web`，QQ 使用 `napcatqq`。
4. 保存并启用，先测试气泡连接，再发送聊天消息验证联动。需要说话时启用 GSV，并打开「发送对应 GSV 语音」。
5. 配合语音输入或持续监听时可开启「使用 ASR」协调选项。

资源导入、服装配置和播放协调见 [LuvPet 使用说明](plugins/luvpet/README.md)。

### Live2DViewerEX：角色联动

1. 在 Live2DViewerEX 中加载目标模型，插件填写同一模型的路径与槽位。
2. 默认连接 `ws://127.0.0.1:10086/api`。若 EX 使用动态端口，可从 EX 托盘运行插件目录中的 `connect.cmd`，并改用中继地址 `ws://127.0.0.1:10087/api`；中继进程需持续运行。
3. 选择配置方案并读取模型资源，设置动作和表情映射，或使用 LLM 选择模式；保存并启用。镜像频道需包含实际消息来源。
4. 需要语音时先启用并配置 GSV，再打开 `send_audio`。传输完成不代表 EX 确认播放成功。

Live2DViewerEX 和 QQ 等消费端可能清理同一份 GSV 音频，避免同时消费同一回合文件。连接、资源导出和配置示例见 [Live2DViewerEX 使用说明](plugins/live2dviewerex/README.md)。

### ASR：语音转写

1. 展开 ASR 插件，点击「一键安装依赖」，选择模型并下载，或指定兼容 faster-whisper 的本地模型目录。
2. 配置目标通道、会话与用户 ID，启用插件。
3. 在插件页先做录音／持续监听转文字测试，确认设备和模型可用。
4. 在聊天室选择麦克风和目标会话，使用手动录音或持续监听。「跟随聊天室」会投递到当前浏览会话。
5. QQ 音频转写无需主机麦克风，但仍需 ASR 依赖、模型与插件就绪，并在 NapCatQQ 中启用用户语音解析。

模型准备、持续监听和监听暂停规则见 [ASR 使用说明](plugins/asr/README.md)。

### 主动回复：冷场、观察与群聊接话

本插件接管了核心「主动开口」功能，无需另外开启核心「主动开口」总开关或会话许可。

1. 在插件页选择 planner 判断提供商,留空跟随核心模型。
2. 分别配置「冷场主动回复」「发言后观察」「群聊接话」的开关和名单。三者名单独立，空白名单默认不放行；需要不限对象时显式开启对应的「允许所有会话」。黑名单始终优先。
3. QQ 群填群号，QQ 私聊填对方 QQ 号；Web 填完整的 `private:…` 或 `group:…` 会话 ID。目标会话需先有消息记录。
4. 设置概率、空闲阈值、间隔，以及插件内的静默时段、时区和每日上限，保存并启用。
5. 启用后插件接管主动调度，核心调度器让出，停用插件后核心恢复自身调度。

观察续聊、去重、视觉判断与排障见 [主动回复使用说明](plugins/proactive_reply/README.md)。

### 开发示例插件

以下示例用于本地开发验证，按需启用，日常聊天可保持关闭：

| 插件 | 使用方法 |
|---|---|
| `example.prompt` | 在插件页配置语气提示并启用，演示 S5 Prompt transform。 |
| `example.llm` | 配置固定回复并启用，替换 S6 模型调用；测试结束后关闭，以恢复真实模型聊天。 |
| `example.memory` | 启用后注册独立 SQLite 记忆后端，再在记忆管理中选择对应 Provider。切换不自动搬迁旧数据，迁移应先预览并确认。 |

开发接口和生命周期约束见 [插件开发说明](PLUGIN_GUIDE.md)。

## 致谢

感谢以下项目及其作者、维护者提供的创作、探索与参考：

- **Bandori Sekai**
- [LuvPet](https://github.com/jiangyunxi222/LuvPet-Windows)
- [MashiroPet](https://github.com/mashirok015-eng/MashiroPet)
- [BandoriPet](https://github.com/HELPMEEADICE/BANDORI-PET-REV)

同时感谢 XcBot、GPT-SoVITS、NapCatQQ、Live2DViewerEX 及相关开源依赖的作者与维护者。各项目及相关资源的使用请遵循其各自的许可证和授权要求。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\lint-imports.exe
node --check core/web/app.js
node --check core/web/memory.js
# 只读查看数据库版本、旧关系隔离与 v4 迁移报告（不执行迁移）
.\.venv\Scripts\python.exe -m core.cli --migration-report
```

自动测试使用 Fake/测试 Provider 与临时数据库，不访问真实 LLM。HTTP 测试只使用本机套接字。在 Codex Windows 受限沙箱中，asyncio 创建 socketpair 会被限制，测试需允许本地套接字；普通 PowerShell 无需特殊配置。
