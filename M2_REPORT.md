# M2 实现与验收报告

日期：2026-12-06。版本：0.2.0。

依据：`NEW_CORE_FINAL_DECISIONS.md`、`IMPLEMENTATION_HANDOFF.md` 的 M2 工作包及本次确认的完整 M2 + WebUI 方案。保留 WebUI 直接密钥输入和控制台日志；不引入 QQ、Live2D、语音或不可信插件沙箱。

## 完成内容

| 工作包 | 实现 |
|---|---|
| 存储与迁移 | 数据库版本 2、升级前 SQLite 一致性备份、旧配置备份、config_version=2、持久任务/outbox/幂等 ledger、恢复 running 任务 |
| 记忆 B | SQLite MemoryStore、5 回合后台抽取、证据/类型/置信度校验、去重/替代、top 8、置顶/容量、管理 CRUD/预览/审计/导入导出 |
| 记忆 C | Provider 能力注册、独立 SQLite 示例、下一轮切换、迁移预览 token/hash、远程幂等 outbox、无静默回退 |
| 身份 | separate/hybrid/same、会话/人物覆盖、人工确认账号绑定、保留旧 separate 键、shareable 事实提升预览、租户与群可见性过滤 |
| Judge | off/shadow/on、不确定策略才调用、明确触发保护、失败降级、用量与 trace |
| 主动 | 内置调度器、全局 + 会话启用、空闲/未回复/定时/线索、rules/planner、静默/冷却/日上限/退避、NO_SPEAK、S4–S10、状态恢复 |
| 工具/Agent/MCP | tool_calls 协议、统一注册表、静态/插件/MCP、逐次审批、并行只读工具、超时/大小/轮次/预算、取消代次、防提权、stdio 连接/重连/清理 |
| 关系情绪 | 三维 0–100、规则及可选辅助增量、generic/lover/floors、共享关系事务增量合并、会话 mood、13 情绪、无信号不输出 |
| 压缩 | 40 轮/80% 窗口、保留 20 轮、间隔 180 秒、来源区间、受保护摘要、本地回退、原文及完整工具组冷存 |
| WebUI | 记忆、身份、关系情绪、主动、工具/MCP、摘要冷历史、任务页面，聊天室审批及主动/情绪展示，手机长键换行 |

辅助模型按任务配置提供商 id，默认复用主路由；记忆、摘要、judge、planner、主动生成、关系任务分别记录调用。rules 主动生成不广告工具、不进入 Agent 工具循环。

S10 仍不可替换。`commit.memory` transform 修改真实后台计划，`commit.relation` transform 修改受限增量，服务端继续执行类型、边界和 floors 校验；不是仅记录 hash 的空钩子。后台抽取完成与远程 outbox 创建保持同一事务。

## 接口与文件

- `core/contracts`：新增工具、关系、情绪、压缩、主动和任务载荷；MemoryItem 增加来源会话、证据、置顶；Message 增加工具组字段；RawInput 增加来源类型，TrustedInvocation 由适配器创建。
- `core/services`：迁移/任务提交、身份、记忆、辅助模型、关系、后台 worker、Agent/工具/审批、MCP、主动调度及管理员操作。
- `core/m2_http.py` 和 `core/web/m2.js`：新增管理 API 与页面；旧入口与原页面继续使用同一 Kernel。
- `plugins/example_memory`：可运行的独立存储示例；`examples/mcp_echo.py`：UTF-8 本地 stdio MCP 示例。
- 配置/schema/SDK/CI 已更新；新增运行依赖仅 `tzdata`，用于 Windows IANA 时区，不增加 Agent/前端重型框架。

详细 API 见 DEVELOPMENT，启动、默认值和配置示例见 M2_GUIDE。

## 自动验收

环境：Windows，Python 3.14.7，Node 24.21.0。

```powershell
.\.venv\Scripts\python.exe -m pytest -q --basetemp=.test-tmp-m2-clean-delivery --tb=short -W error::pytest.PytestUnraisableExceptionWarning
```

结果：**98 passed，20.94 秒，无警告**。包含原有 46 项与新增 52 项参数化用例。未关闭异步资源警告按失败处理；修复了 Windows Proactor 子进程管道回收问题。

最后收紧私聊的 scope 集合（不包含 group）后，定向执行身份/记忆与管理 API 验收：**28 passed，4.91 秒**；依赖边界与前端语法检查再次通过。

| 验收类别 | 已覆盖 |
|---|---|
| 兼容 | M1 全部回归、现有数据备份与保留、密钥读写遮蔽、原 CLI/HTTP |
| 身份/记忆 | 三模式、跨会话/跨群/跨租户、非当前发言者证据拒绝、低置信度/无证据过滤、提升与 Provider 迁移 |
| 后台 | 5 回合阈值、来源窗口不读取未来消息、去重/替代、ledger 幂等、外部 outbox 原子回滚、失败重试与启动恢复 |
| Agent | tool-call 往返、完整历史组、权限伪造拒绝、批准/拒绝/超时/取消、HTTP 审批只作用一次、轮次/结果上限、计算器拒绝 Python 执行 |
| MCP | 本地子进程初始化/发现/调用、中文 UTF-8、断开/重连、循环分页拒绝、进程与管道关闭 |
| 主动/judge | 三模式、明确触发、全局/会话启用、日限额/静默/冷却、NO_SPEAK、planner wait、单次无工具生成、停止调度不挂起 |
| 关系/压缩 | floors、情绪无信号、共享人物并发增量、压缩回退、摘要来源与原文保留、真实 S10 transform 生效 |
| 防旧输出 | 模型吞掉取消信号后，旧回合仍不可发送迟到回复 |
| 管理 API | CRUD/预览/导入/审计、模式/账号确认、关系与主动设置、工具/任务/MCP/摘要接口 |

其他检查：`lint-imports` **5 条约束通过，0 违反**；两个 JavaScript 文件语法检查通过；core/examples 编译通过。CI 配置已更新，远程 GitHub Actions 未运行。

## 浏览器与运行验收

使用 `.test-tmp-m2-ui` 隔离数据，在 8766 端口验收，没有启动或替换用户的 8765 服务。

- 实际保存手动记忆并通过当前上下文检索预览。
- 实际将会话从 separate 切换到 hybrid，PersonKey 显示随之变化。
- 实际保存关系数值，检查主动规则、工具/MCP 和辅助模型页面。
- 从摘要页提交任务，后台页显示 pending → done。
- 实际聊天室发送并显示 Fake 回复、delivered 回执；日志输出接收、模型调用、回复与后台完成。
- 检查 390px 手机与 1366px 桌面宽度；修复长归属键的横向溢出，最终页面宽度未超过视口。
- 浏览器 error 日志为空。临时测试页与 8766 服务均已关闭。

## 边界和具体实现选择

- 自动测试与浏览器验收不联网调用真实 LLM、云记忆或第三方 MCP；真实提供商需配置后手工验收。Fake 模式不生成虚假长期事实。
- MCP 实现 stdio 工具所需的 JSON-RPC 子集，不提供 prompts/resources/sampling、HTTP/SSE 传输或自动安装。正式外部服务的兼容性未逐个验证。
- 账号归属由本机管理员确认，不接短信、OAuth 或 QQ 验证。M2 本机管理端仍没有公网认证/多管理员隔离。
- 记忆检索采用确定性文本重叠，token 仍为字符估算，关系与情绪是规则基线；不是向量语义检索、精确 tokenizer 或完整语义审核。
- 后台为单 worker；模型及远程调用不持有 SQLite 写事务。远程副作用不可能与本地 SQLite 原子回滚，使用幂等 id、outbox、完成 ledger 和显式失败状态处理。
- admin 逐次审批不自动重试副作用。远端取消通知不能撤销已经发生的写入；可信插件需协作取消。MCP 主子进程会关闭，服务自行派生的其他进程不在本期管理范围。
- 摘要保留完整来源区间与原文；动态预算不足时先裁可选内容，摘要与锁定内容无法容纳时明确失败。
- S10 的最终聊天提交失败恢复仍为当前进程内存；持久后台任务恢复独立实现，不把两者混为一谈。
- 不实现本次排除的 QQ、Live2D、语音、不可信插件沙箱、商店/签名及 M3 采样回放。

## 启动

```powershell
cd G:\Repository\chatbot\bandoribot
.\.venv\Scripts\python.exe -m core.http
```

先在原终端 Ctrl+C 停止旧服务，再启动并刷新网页。当前虚拟环境已安装新增 tzdata；其他环境使用 README 的安装命令。更多操作见 M2_GUIDE。

## 2026-12-06 后续小修与 WebUI 增强

- 记忆抽取改为按 `source_turn` 截断 evidence 候选消息，新增未来证据拒绝的回归测试。
- 人格 `PersonaText` 增加 `aliases/trigger_names`；群聊触发名字随当前绑定人格走，配置页的全局触发名字输入移至人格页。
- 人格页新增默认人格选择；每个人格可展开读取并编辑 `A_*.md`、`soul.md`、`user.md`，保存前校验 12000/2000 字符上限。
- 人格页增加默认人格标记、触发名字输入；从 MashiroPet 导入高松灯、千早爱音、长崎素世（仓田真白原有）。
- 聊天室发送后立即显示本地用户气泡，回合结束用已提交消息替换；失败/未提交气泡显式标记。
- 会话列表支持重命名与删除；删除清理消息、回合、摘要、主动状态、会话级记忆和关联后台任务记录。
- 默认 `budget.persona` 从 6000 调整为 12000，与人格加载硬上限一致，避免默认人格每轮告警。
- 本轮自动验收：**103 passed**；5 条 import-linter 约束通过；两个 JS 文件语法检查通过；浏览器实际验收立即显示、人格编辑、默认人格和会话重命名/删除，页面 error 日志为空。

## 2026-12-06 插件界面、运行流程与用量

- 插件页改为纵向可展开卡片；根据 `config_schema` 渲染开关、文本框、选项框、数字框和 JSON 字段；保存配置或启停后通过 `/plugins` 立即重建 registry，下一回合生效。
- 新增「运行流程」页：S0–S10、输入/输出通道、插件挂载点、插件连接关系；每 2 秒刷新并用当前活动阶段高亮。`/flow` 和 `/status.active_stages` 提供数据。
- 概览新增 token 总消耗、分会话消耗、最近单次调用；`/usage` 从持久 trace 汇总，Agent 轮次与最终 `llm.invoke` 不重复计数。
- 运行追踪改为左侧易读回合摘要，右侧展示阶段耗时、插件事件、调用用量和可展开的原始 JSON。
- 示例 Prompt/LLM 插件增加 `config.schema.json` 和可编辑默认值；`/plugins` 返回 `config_schema`、当前配置和 attach 挂载点。
- 自动验收：**127 passed**；`lint-imports` 5 条通过；三个前端脚本语法检查通过；浏览器实际验收插件表单保存、流程页、Token 概览和 trace 左右布局，页面无 JS error。
