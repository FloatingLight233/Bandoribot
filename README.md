# Bandoribot

基于 `chatbot_core_design_20261205` 的 M1 + M2 聊天核心、四层记忆 v3 与中文 WebUI。Python 3.12+，默认本地 SQLite；前端无需 Node 构建。当前集成 GPT-SoVITS 语音、Live2DViewerEX/LuvPet 角色联动、NapCatQQ WebSocket 与主动回复扩展；插件通过通用宿主接口加载，可替换主动调度等核心服务。不可信插件沙箱尚未实现。

## 启动

在 PowerShell 中运行：

```powershell
cd G:\Repository\chatbot\Bandoribot
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m core.http
```

Windows 下也可以直接双击 `start.bat`，或在 PowerShell 中运行 `.\start.bat`。参数会原样传给 `core.http`，例如 `.\start.bat --port 8766`。

打开 <http://127.0.0.1:8765>。本次实现已创建 `.venv` 并安装依赖，当前机器可直接运行最后一行。仅支持本机访问；不附带远程访问认证系统。

未配置模型时显示 **演示模式**，回复由 Fake Provider 生成，用于检查流程。CLI 与 WebUI 共用内核：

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

提供商的 id 自行命名，模型名填写实际模型，Base URL 填写 API 根地址（常见为 `https://api.openai.com/v1`）。程序追加 `/chat/completions`，使用非流式 Chat Completions 协议。配置真实提供商后失败会明确报错，不回退演示回复。

配置通过 schema 校验后保存，新回合生效；在途回合保留原快照。未创建配置文件时使用内置默认值，可参考 `config.example.yaml`。

## 控制台运行日志

启动后默认输出带时间与级别的 INFO 日志：启动状态、消息接收、聊天回复、回合编号、模型/提供商、调用次数、耗时与 usage。警告包含预算调整、重试、插件故障和中断；错误包含调用与提交失败。聊天文本单项最多显示 4000 字符，多行会转义；密钥自动脱敏，完整 Prompt 不输出。日志只输出控制台，不自动写入日志文件。

```powershell
# 查看每个阶段的执行耗时
.\.venv\Scripts\python.exe -m core.http --log-level DEBUG
# 只看警告与错误
.\.venv\Scripts\python.exe -m core.http --log-level WARNING
```

CLI 同样支持 `--log-level`。日志现在包含聊天正文，这是本次按用户要求增加的控制台行为；持久 trace 仍只保存摘要与 hash。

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

按完整 ConversationKey（tenant/channel/type/id/thread）隔离。群聊排队，私聊默认打断；重复投递不会打断原回合，旧代次即使忽略取消也不能发送迟到回复。身份模式保留 separate（默认）、hybrid、same 用于旧身份与关系。四层记忆使用独立的角色/稳定用户/会话可见性；原话与摘要始终隔离。

人格使用 `personas/<id>/persona.yaml`；`A_*.md` 按文件名排序后与 `soul.md` 按原字节解码拼接，随后加入可裁剪的 `user.md`。`/persona list`、`/persona 真白`、`/persona reset` 和 WebUI 会话选择均可用。触发名字来自当前选中人格的 `trigger_names`，切换人格后随之变化；默认人格、触发名字和 A/soul/user 正文可在「人格」页选择、展开并编辑。别名冲突启动/重载失败，切换不改写历史。内置仓田真白，并导入高松灯、千早爱音、长崎素世用于测试。

默认预算为 14000，预留输出 1000；历史最多 60 轮、3000 估算 token，尽量保留 6 轮。token 使用确定性的字符估算而非特定模型 tokenizer，trace 记录所有裁剪原因；A/soul 不裁改，当前消息与锁定内容超总预算时明确失败。模型上下文限制应在配置中留出余量。

SafetyGate 是不可绕过的本地规则门：检测配置中的 `blocked_terms`、阻止进程密钥回显、清理控制字符与分析标签；它不提供完整语义内容审核。生产场景可通过可信审核插件扩展策略，但默认门仍会再次执行。

## WebUI 与数据

界面参考 XcBot 的侧栏、卡片和聊天室交互，独立实现，不依赖 XcBot。除了原有页面，M2 加入记忆、身份共享、关系情绪、主动开口、工具/MCP、摘要冷历史和后台任务管理。聊天室在发送时立即显示用户气泡，模型回合结束后以持久化消息替换；会话支持重命名与删除，删除会清理该会话的消息、回合、摘要、主动状态和会话级记忆。

插件页采用纵向可展开卡片：根据插件 `config_schema` 渲染文本框、选项框、开关和数字框，保存或切换开关后立即应用并重建 registry。新增「运行流程」页显示 S0–S10、输入/输出通道、启用插件的挂载点与当前活动阶段；概览新增总 token、分会话 token 和最近单次调用，运行追踪改为左侧易读摘要、右侧阶段/插件/用量明细与原始 JSON。

- `data/chatbot.sqlite3`：对话正文、已确认本地发送的助手分段、回合与回执、绑定、审计。
- trace：阶段、插件、耗时、usage、hash、裁剪原因；不保存完整 Prompt、用户正文或提供商错误原文。
- Web/CLI 的 delivered 表示本地通道接受，不能解释为远端用户阅读。failed/unknown 分段保留在回执中，不进入已确认助手历史。
- 若发送后提交失败，返回 `commit_failed`；概览提供「仅重试提交」，不会重新调用模型或发送。恢复上下文保留在当前进程内，重启后不支持恢复该未提交回合。
- 插件为同进程受信代码，导入边界检查不等于安全沙箱。

M2 的配置、迁移及工具使用见 [M2_GUIDE.md](M2_GUIDE.md)，验收见 [M2_REPORT.md](M2_REPORT.md)。API 及插件契约见 [DEVELOPMENT.md](DEVELOPMENT.md)，插件编写、配置 Schema、能力与调试见 [PLUGIN_GUIDE.md](PLUGIN_GUIDE.md)，历史 M1 报告保留在 [IMPLEMENTATION_REPORT.md](IMPLEMENTATION_REPORT.md)。人格来源见 [personas/SOURCE.md](personas/SOURCE.md)。四层记忆已按 [MEMORY_REWRITE_GUIDE.md](MEMORY_REWRITE_GUIDE.md) 实现；当前使用、接口变化、旧数据分配与回滚步骤见 [MEMORY_V3_GUIDE.md](MEMORY_V3_GUIDE.md)，验收见 [MEMORY_V3_REPORT.md](MEMORY_V3_REPORT.md)。

## M2 默认行为

记忆默认启用，每 5 个成功的用户回合后台抽取一次；辅助模型默认复用主提供商，可以在「后台任务 → 辅助模型路由」独立指定。Fake 演示模式不会编造或抽取长期事实，摘要可本地回退。

judge 默认关闭，主动开口默认全局关闭且需逐会话启用，MCP 服务列表默认空。只读内置工具可自动调用；插件/MCP 默认逐次确认，交互 CLI 可输入 y 后回车批准，非交互 CLI 拒绝 admin 工具。

首次升级自动备份旧数据库与旧配置，保留聊天和密钥；四层记忆数据库版本为 3，升级前再生成 pre-memory-v3 备份，旧 memories 进入 memories_legacy 待分配区，不静默注入。配置在内存补齐默认值，保存后标记 config_version=2。启动新版本前先停止旧服务，避免两个版本同时使用同一数据库。安装命令会补齐 Windows 时区依赖 tzdata。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\lint-imports.exe
node --check core/web/app.js
node --check core/web/m2.js
node --check core/web/memory.js
```

自动测试使用 Fake/测试 Provider 与临时数据库，不访问真实 LLM。HTTP 测试只使用本机套接字。在 Codex Windows 受限沙箱中，asyncio 创建 socketpair 会被限制，测试需允许本地套接字；普通 PowerShell 无需特殊配置。
