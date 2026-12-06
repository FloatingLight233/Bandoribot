# M2 使用与开发指南

> 当前版本已加入四层记忆 v3。下文记录 M2 历史基线；记忆、身份共享对记忆的影响、迁移 API、Prompt 预算及数据库版本以 [MEMORY_V3_GUIDE.md](MEMORY_V3_GUIDE.md) 为准。当前数据库版本为 3，旧记忆进入待分配区，不静默注入。

## 升级和运行

先停止旧服务，再在项目根目录运行：

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m core.http
```

数据库升级到 `PRAGMA user_version=2`，旧数据不删除。升级前生成 `data/chatbot.sqlite3.pre-m2-<时间戳>.bak`，旧配置保留为 `config.yaml.pre-m2.bak`。配置读取时补齐 M2 默认值，保存后写入 `config_version: 2`；原有 API Key 与环境变量配置保留。

回退时先停止所有使用此数据库的进程，保留当前数据库和配置作为副本，再将备份复制回原路径，并使用旧版代码。不要在服务运行时直接覆盖 SQLite 文件。

M2 仍为本机单用户管理服务。没有配置真实提供商时使用 Fake：正常聊天返回演示回复，抽取返回空事实，摘要使用本地回退，judge/planner 返回等待。不会以演示回复伪装真实模型结果。

## 页面与默认行为

| 页面 | 操作 |
|---|---|
| 聊天室 | 即时显示用户消息、停止回合、会话重命名/删除、人格绑定 |
| 人格 | 选择默认人格、展开编辑 A/soul/user 正文、编辑该人格的触发名字 |
| 插件 | 纵向卡片展开；按 config_schema 渲染开关、文本框、选项框、数字框；保存/启停立即应用 |
| 运行流程 | S0–S10 流程图、输入/输出通道、插件挂载点和当前活动阶段 |
| 运行追踪 | 左侧易读回合摘要；右侧阶段耗时、插件、调用用量与原始 JSON |
| 概览 | Token 总量、分会话用量和最近单次调用 |
| 记忆 | 新增、编辑、删除、置顶、注入预览、抽取、导入导出、后端迁移、审计 |
| 身份共享 | 当前 Actor/Person/模式、会话或人物覆盖、账号绑定、shareable 事实提升预览 |
| 关系与情绪 | 三维关系、当前心情、预设、下限、辅助抽取开关 |
| 主动开口 | 全局策略、会话启用、空闲/未回复/定时/感知线索、冷却与用量状态 |
| 工具与 MCP | 工具规格、待审批调用、批准/拒绝、MCP 状态、重连和配置 |
| 摘要与冷历史 | 摘要、来源回合范围、原始消息、完整工具调用组、后台重建 |
| 后台任务 | pending/running/done/failed/error、尝试次数、脱敏追踪、失败任务重试、辅助模型路由 |

默认人格在「人格」页选择，未单独绑定人格的会话使用它；人格页可展开编辑 A/soul/user 正文和该人格的触发名字，保存后下一轮生效。管理页顶部的会话与发言者决定预览和身份上下文。Web 聊天发言者 ID 默认为 `local`，CLI 为 `local`；接入其他通道时填写实际平台用户 ID。管理列表由本机管理员查看，聊天注入仍严格过滤。

概览页展示最近 trace 汇总出的总 token、分会话 token 和单次调用；运行追踪左侧是易读摘要，右侧展开阶段、插件、用量和原始 JSON。插件页与运行流程页均从当前插件 generation 读取，保存设置后立即生效。

默认开启内置记忆、每 5 个成功用户回合抽取、top 8、每归属最多 300 条、最低注入置信度 0.6。默认 identity=separate、judge=off、主动全局关闭、MCP 列表为空。

辅助模型默认复用主模型，因此真实聊天达到抽取阈值、压缩阈值或开启模型判断后，会产生辅助调用。「后台任务 → 辅助模型路由」可以把 extract/summary/judge/planner/proactive/relation 指向已经配置的提供商 id，空字符串表示复用主路由。

## 记忆、身份和摘要

`separate` 保持会话人物独立；`hybrid` 共享人物档案中 audience=shareable 的事实；`same` 共享符合 audience 的人物事实。原始对话、摘要、队列、锁和 mood 始终按完整 ConversationKey 隔离。

conversation scope 同时绑定会话和发言者；group scope 绑定当前群；person scope 包含租户与人物 id；tenant scope 绑定租户。group audience 必须绑定来源群，不能仅凭共享 person_id 跨群展示。群中只注入当前发言者的人物事实。

账号绑定由本机管理员显式核实，不自动验证第三方账号，也不自动合并旧事实。模式变更下一轮生效，原有 separate 归属键保持不变。提升旧事实需使用预览流程，只允许提升当前发言者标为 shareable 的会话事实。

抽取只使用任务来源回合之前、当前发言者的用户消息；证据必须引用这些消息的 id。模型不能自行指定 scope_key。自动抽取不创建 group/tenant 级事实，不接纳无证据、未知类型或包含已知密钥的内容；低置信度事实可留存但不注入。手动管理员记忆使用 `admin.manual` 证据。

同归属同内容去重，冲突用 supersedes 保留旧记录；被替代事实不参与检索。置顶优先；超过容量优先淘汰未置顶的最旧事实，置顶已占满时明确拒绝新增。

切换后端不会搬迁旧数据。启用「独立 SQLite 记忆后端」示例插件后，可把 memory 改为：

```json
{"backend":"provider","enabled":true,"provider":"example","extract_after_turns":5,"max_items":300,"top_k":8,"min_confidence":0.6}
```

示例数据库位于对应插件目录下 `data/memory.sqlite3`，不依赖内置 memories 表。导入、后端迁移和人物提升均先预览，确认 token/hash 后执行；预览 10 分钟有效，配置变更会使预览失效。

后台任务由 S10 在同一事务中写入 outbox，调用模型时不持有 SQLite 事务。抽取任务完成与外部 outbox 创建保持原子。外部存储通过稳定 item id 执行幂等 upsert/delete，远程确认后才提交本地完成标记；失败重试不会主动切回其他后端。

压缩默认达到 40 轮或输入达到配置模型窗口的 80% 时触发，保留最近 20 轮、至少压缩 3 轮、两次间隔 180 秒。后台完成后下一轮注入摘要；原文和工具调用组完整保留。失败回退为带来源范围的本地摘要。摘要预算受保护，极端配置导致锁定内容与摘要无法放入总预算时明确失败。

## 工具、审批与 MCP

内置只读工具：`calculate`（不使用 eval，只允许有界四则运算）、`memory_search`（仅查询当前身份可见记忆）。

插件通过 `ctx.provide('tool:<id>', factory)` 注册，factory 返回 `(ToolSpec, async_callable)`。声明不会自行授予 user 权限，未分类插件/MCP 工具一律 admin。管理员可在 tools.user_allowlist 将已核实为只读的能力分类为 user；插件 key 为 `tool:<id>`，MCP key 为 `mcp:<server_id>:<原始工具名>`。

```python
from core.contracts import ToolSpec

def register(ctx):
    async def echo(args):
        return args['text']
    spec = ToolSpec('echo_demo', '回显文本', {
        'type': 'object', 'properties': {'text': {'type': 'string'}},
        'required': ['text'], 'additionalProperties': False})
    ctx.provide('tool:echo_demo', lambda: (spec, echo))
```

admin 工具每个 call 独立批准：WebUI 聊天室或工具页显示待审批项，交互 CLI 输入 y 后回车批准。非交互 CLI 默认拒绝。默认等待上限 120 秒；拒绝、超时、取消或进程重启后失效，不能复用旧审批。

Agent 最多 30 轮。工具默认超时 60 秒、结果最多 8000 字，描述受 tools 预算限制；只读工具可以并行，有副作用的工具不自动重试。工具结果用不可信数据边界回灌，最终文本仍经过 SafetyGate。工具组整体保留/裁剪；无法容纳当前组时明确返回预算错误。

使用 Agent 的提供商必须支持 Chat Completions tools/tool_calls 协议；文本模型不支持工具时，可先设置 tools.enabled=false。

MCP 仅实现工具使用所需的 stdio JSON-RPC：initialize、tools/list（含分页）、tools/call、初始化和取消通知。客户端不提供 sampling 等服务，也不自动安装或发现外部程序。配置示例（从项目根目录启动）：

```json
{"servers":[{"id":"local-echo","enabled":true,"command":".venv/Scripts/python.exe","args":["examples/mcp_echo.py"],"env_names":[]}]}
```

Linux 下 command 改为 `.venv/bin/python`。可使用绝对路径；相对路径基于启动目录。示例仅回显数据、不联网。服务子进程只继承必要的路径/临时目录变量与 env_names 明确列出的变量，Python stdio 强制 UTF-8。保存配置或点击「连接 / 重连」后发现工具；默认仍需逐次确认。

MCP 断线或超时明确记录错误，重连不会自动重放旧调用。取消通知只是请求远端停止，不能保证撤销已经发生的外部副作用。同进程可信插件也必须协作取消，不能把它当作沙箱。

## 主动、关系和后台生命周期

主动需同时全局启用和逐会话启用。规则支持空闲秒数、未获得成功回复的用户消息、每天 HH:MM 定时和感知线索。默认每日 8 次、冷却 30 分钟、静默 00:30–08:00、Asia/Shanghai，使用 tzdata 保证 Windows 可用。

rules 命中后进行一次无工具的主动生成；planner 模式先判断 observe/wait/send。NO_SPEAK 不写用户消息、不发送、不消耗发送冷却与次数；判断仍有默认 300 秒退避。新用户消息会使过期主动计划失效。主动消息通过 Kernel 的 S4–S10 保存，并在聊天室标为「主动」。

generic 关系从 0 开始：好感/信任按正负信号最多 ±5/±3，熟悉度默认每个成功用户回合 +1；辅助抽取可提供受限增量。范围 0–100，可设置 floors；lover + enforce_floor 保持 100。共享人物的并发更新在提交事务中按增量合并，mood 仍按会话维护。

13 情绪：happy/excited/soft/concerned/sad/hurt/annoyed/angry/shy/thoughtful/surprised/tired/calm。没有动作或文本信号时不输出情绪；目前只提供元数据，不连接桌宠。

HTTP 服务自动启动 worker 和 scheduler，交互 CLI 也启动。退出时取消在途任务并保留 pending 工作，启动恢复 running 任务；失败最多自动尝试 3 次，再由管理员重试。planner 的观察结果作为独立辅助记录保存，不伪造聊天回合。

嵌入式调用需显式 `await app.start()`、`await app.stop()`，最后 `app.close()`；只调用 Kernel 不启动后台线程/任务。后台默认单 worker，同一队列串行处理；MCP 主子进程在关闭时终止，服务自行派生的其他进程不在本期管理范围内。

S10 失败的未提交聊天恢复仍仅保留在当前进程；后台任务恢复使用持久 outbox，两者不同。所有测试使用临时数据库、模拟提供商和本地模拟 MCP，真实外部模型与外部记忆服务需自行配置后手工验收。
