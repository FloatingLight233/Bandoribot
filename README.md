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
