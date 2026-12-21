# 开发接口

V2 的计划任务、通用 `/` 命令和插件扩展说明见 [任务设计与交付记录](./SCHEDULED_TASKS_PLAN.md) 及 [插件指南](./PLUGIN_GUIDE.md#计划任务动作与斜杠指令扩展)。公开通道载荷 `DeliveryPart` 新增默认空的 `attachments`；工具增加 `read_only`，默认按可变更操作串行执行，不再把 user 权限当作只读标记。可信 `scheduled` 来源使用独立执行标识，可与普通回合并行。

独立工具任务 API 为 `GET/POST /api/v1/tasks`、`GET/POST /api/v1/tasks/{id}` 和 `GET/PUT /api/v1/task-settings`。它们与旧的内部记忆/摘要后台 jobs 队列分开：工具任务默认不重试、启动跳过过期计划点，未知外部结果不自动重放；新任务、动作和操作回执均可追踪到持久记录。

## 内核与目录

`core.bootstrap.Application` 是组合入口。`core.kernel.Kernel` 只持有注入的 StageSpec、配置、人设、插件及 CommitPort；不导入具体阶段。契约在 `core.contracts`，插件 SDK 在 `core.sdk`。默认阶段集中在 `core.stages.DefaultStages`，服务分别实现 SQLite、人设和模型。

```python
from core.bootstrap import Application
from core.contracts import RawInput

app = Application(project_root)
await app.start()
result = await app.kernel.handle(RawInput(
    channel='cli', message_id='unique-id', conversation_type='private',
    conversation_id='room', user_id='alice', text='你好'))
await app.stop()
app.close()
```

所有公开载荷 dataclass 包含 `schema_version=1`；`TrustedInvocation` 为适配器创建的可信运行时对象，不从用户 JSON 反序列化。映射递归转换为只读 MappingProxyType，序列转换为 tuple。使用 `dataclasses.replace` 创建新载荷，使用 `core.contracts.plain` 转换为 JSON。阶段输入和输出都进行类型及 JSON Schema 校验；静态 schema 导出在 `core/contracts/schemas`。

Kernel 在取得会话锁后捕获配置、人设和插件 generation。配置变更与管理绑定通过管理接口审计；回合业务写入只在 S10。S10 SQLite 事务不包含网络请求。

## HTTP API

前缀 `/api/v1`，写请求必须使用 JSON。浏览器写请求检查 Origin 与 Sec-Fetch-Site，Host 限制为本机。未提供跨域许可。服务仅监听 127.0.0.1。

| 方法与路径 | 输入 / 输出 |
|---|---|
| GET `/status` | 计数、演示状态、活动回合、失败提交、`active_stages` |
| GET `/flow` | S0–S10 阶段、输入/输出通道、插件挂载点、当前活动阶段 |
| GET `/usage` | 总 token、按会话、最近单次调用 |
| GET `/config` | `{values, schema}`；provider 不返回 api_key，使用 api_key_configured 标记 |
| PUT `/config` | 完整 values 对象；provider 可写 api_key；省略/空值保留，clear_api_key=true 清除；返回新 generation |
| POST `/providers/test` | `{provider, timeout?}`；用未保存的表单值测试单个提供商，流式生成一次（最多 256 token）；不保存配置、不切换其他提供商；返回可用性、首字延迟、总耗时、服务端输出 token 与 token/s（无 usage 时为空，不按字符估算） |
| GET `/personas` | id/name/version/aliases/trigger_names/persona_mode/unit_count 列表 |
| GET `/personas/default` | `{default}` 当前默认人设 |
| PUT `/personas/default` | `{persona}`；保存后新会话使用，写入 config |
| GET `/personas/{id}` | 人设详情：A/soul 文件、`persona_mode`、`units`、渲染预览 `preview`、字数与超限标志、单元预算 |
| PUT `/personas/{id}` | `{files?, trigger_names?, persona_mode?, units?, unit_budget?}`；`units` 为 `PersonaUnit` 数组，至少一个 baseline；`user.md` 不属于人设，会被拒绝 |
| POST `/personas/{id}/preview` | `{units?, scene?, unit_budget?, now?}`；按 scope/known_by/时效/替代过滤并返回渲染文本、选用/过滤单元、字数与超限标志（不裁剪），不保存 |
| GET `/subjects` | 已知聊天对象（按会话消息枚举）：平台、会话类型、主体 ID、是否有档案、档案版本、subject_hash；不返回正文 |
| POST `/subjects` | `{subject_id, text}`；新建空档案，`subject_id` 必须以 `person:` 或 `group:` 开头 |
| GET/PUT/DELETE `/subjects/{subject_id}` | 读取（含版本）/保存/软删除该对象档案；档案按 subject 独立存储 |
| POST `/subjects/merge` | `{source, target}`；合并/改绑，目标正文优先，冲突通过返回 `conflict` 提示；源档案保留审计并解析到目标 |
| POST `/subjects/restore` | `{subject_id}`；撤销软删除或合并，恢复该 subject 自己的正文 |
| GET `/relationships/migration` | v4 关系迁移报告：隔离表数量、备份/迁移详情；不返回旧关系正文 |
| PUT `/personas/binding` | `{conversation_key, persona}`；空 persona 重置 |
| GET `/plugins` | 插件状态、失败次数、`config`、`config_schema`、`attach` 挂载点 |
| PUT `/plugins` | `{id, enabled, config}`；配置经 Schema 校验后立即重建 registry |
| POST `/plugins/reload` | `{}`；重建 registry，新回合生效 |
| GET/POST `/conversations` | 列表；创建用 `{title?, type?: private/group}` |
| PUT `/conversations/{key}` | `{title}`；重命名 |
| DELETE `/conversations/{key}` | `{}`；删除消息、回合、会话级记忆、摘要、主动状态等；活动回合返回 409 |
| GET `/messages?conversation_key=...` | 会话消息；key 必须 URL 编码 |
| POST `/turns` | `{conversation_key, text, message_id?}` → 202 `{turn_id}` |
| GET `/turns/{id}` | `running` 或 TurnResult |
| POST `/turns/{id}/cancel` | `{}`，取消排队或在途回合 |
| POST `/turns/{id}/retry-commit` | `{}`，仅重试失败事务 |
| GET `/traces` | 最近 200 个回合的易读概览：会话、用户文本、outcome、token、阶段、插件 |
| GET `/traces/{id}` | 已提交或内存中失败提交的脱敏原始 trace |

回合结果轮询缓存保留最近 500 个完成回合，持久 trace 与消息不受缓存淘汰影响。重启不恢复活动任务和结果轮询缓存，仍可查询已提交历史。HTTP 会话仅开放单租户 web 通道；其他通道通过适配器调用 Kernel。

`/flow` 和 `/plugins` 的挂载点使用阶段名；WebUI 映射为 S0–S10。插件 `config_schema` 是可选的 JSON Schema，WebUI 根据 `boolean/string/enum/number/object` 渲染开关、文本框、选项框和数字框；保存后立即应用。`/usage` 从持久 trace 汇总，Agent 轮次只计一次模型调用，不重复计算最终 `llm.invoke`。

触发名字由当前会话选中人设的 `trigger_names` 决定。旧的全局 `trigger.names` 已从默认配置和模板移除，加载或保存旧配置时会自动丢弃，不参与匹配。WebUI 聊天室对用户消息做本地即时显示，回合结束后以 SQLite 提交结果为准；失败或未提交的本地气泡会标为「未提交」。

多提供商路由：`llm.primary` 指定核心模型（聊天回复与工具调用），空值表示使用提供商列表第一个；首选失败时仍按 `llm.attempts` 切换到其他提供商。记忆页可分别选择自动抽取模型（`aux.extract`）与「自然语言生成草稿」模型（`aux.compose`），留空表示跟随核心模型；辅助任务只调用所选提供商，不参与故障转移。三者均可在 WebUI 保存，核心配置页与记忆页互不影响。

### 模型历史消息元数据

- 本地 SQLite 的 `message_metadata`、消息历史契约、HTTP/命令/插件 JSON 载荷继续保存和读取完整对象；只在 S5 `prompt.compile` 组装发给模型的历史 `messages[].content` 时压缩外层元数据。附件对象及正文不压缩、不删改，当前轮输入的元数据也不改。
- 历史元数据首行在 Prompt 中表示为紧凑 JSON 数组，字段顺序固定为 `message_id, speaker_id, speaker_name, time, types, reply_to, channel, role, attachments`；缺失值用 `null`，未知扩展字段（如有）原样保留在末尾对象中。后续换行是正文。系统提示词会声明该结构及“不可信数据”边界。
- Web 与 NapCatQQ 统一使用同一序列化格式；提供商消息角色、OpenAI JSON 消息结构、工具调用及回复 JSON 协议保持不变。插件在 `prompt.compile` 后置 hook 中读取 `PromptPacket.messages` 时看到的是发送给模型的精简文本，而不是可用于持久化的原始 metadata；插件不得据此回写或重建本地消息元数据。
- 该转换为纯渲染，不修改 `Message`、`ContextSnapshot` 或数据库；精简后仍按实际模型文本计入历史预算。

## 人设、聊天对象档案、关系与记忆 v4

### 人设模式与单元化

- `persona.yaml` 的 `persona_mode` 取 `legacy`（默认）或 `unitized`。legacy 只拼接排序后的 `A_*.md` 与 `soul.md`；unitized 读取 `persona_units.json`，不再依赖 A/soul，也不再要求角色目录存在 `user.md`。
- 单元契约见 `core.contracts.PersonaUnit`：稳定 `id`、`type`（baseline/resident/trait/speech/value/boundary/state/event）、`text`、`scope`（`global` 或 `scene:<name>`）、`known_by`（`model/user/owner/others`）、`status`（active/revoked/superseded）、`priority`、`source`、`evidence`、`valid_from/valid_to`（epoch 秒，0 表示无界）、`supersedes`、`version`。
- 渲染先过滤（superseded → status → scope → known_by → 时效），再按类型顺序/优先级/ID 稳定排序。**单元化人设不做单元级预算裁切**：所有生效单元全部拼接，`truncated` 恒为空；`PersonaRender` 仍含选用/过滤原因/hash，字数超限通过 `details`/preview 的 `over_legacy_cap`、`over_unit_cap`、`over_all_caps` 和 trace 的 `persona.legacy_exceeds_cap`/`persona.unitized_exceeds_cap`/`persona.all_exceeds_cap` 提示。
- `PersonaUnit.label` 是管理端助记标签，支持数字字母开头、`. _ : -` 组成的 ID（如 `5-age`、`18.weight`）；标签不渲染进 Prompt。Web 人设页把已保存单元按摘要收起（ID · 标签 · 类型 · 范围 · 知悉边界 · 状态 · 优先级 · 字数），点击展开编辑；新增单元单独一栏。
- Kernel 在回合开始时构造 `PersonaRender` 与 `SubjectSnapshot`，写入 `ctx.state` 与 trace；S5 只消费该快照，不重新读取注册表。UI 保存、通道人设变化、插件 hook 都不能改变在途回合。
- Web 人设页通过 `/personas/{id}` 的 `units`/`preview` 编辑与预览；保存走 bulk PUT，没有单条单元 CRUD 路由（避免游离的中间状态）。

### 聊天对象档案

- `core.services.subject_profiles.SubjectProfiles` 以规范化 subject id 为键，文件名为其 sha256，正文存 `data/subject_profiles/<sha256>.json`，含 `version/updated_at/deleted/merged_into`。
- subject id 组成：`person:<tenant>:<channel>:<stable person>`；群聊默认 `group:<tenant>:<channel>:<conversation id>:<platform user id>`，由 `subjects.group_isolation` 控制。机器人自身与空平台 ID 返回空。
- S5 只加载当前发言者档案；无法解析时加载空内容并记录诊断，不回退角色目录或昵称匹配。`source=proactive` 的回合没有唯一当前发言人，Kernel 不解析也不注入个人档案，`turn.start` 记录 `subject_suppressed=proactive`。档案块是独立的锁定 section `user_profile`，但作为不可信动态区放在当前输入之后，按段落裁剪、在动态预算不足时整块丢弃，并计入 `subjects.profile_budget`。
- 合并/改绑后源 subject 的 `merged_into` 会沿链解析到目标档案（带环/深度保护）；`POST /subjects/restore` 可撤销软删除或合并，恢复源自己的正文与版本。
- 自动流程不写档案；只有管理员 API/UI 能保存、合并或软删除，操作写 audit（仅 subject hash 与长度，不写正文）。

### 关系与记忆

- 关系 key 为 `digest([tenant_id, person_id, persona_id])`；会话心情仍按会话 key。旧关系（仅 tenant+person 摘要）在 v4 迁移中隔离到 `relationships_legacy_v3*`，迁移前备份并写入 `migrations` 表，重复执行不重复隔离。
- 记忆检索先执行所有权/租户/audience/证据/置信度/替代/过期过滤，再算分：`relevance × confidence × importance × decay`。`importance` 0–1；`importance_source` 记录 admin/extractor/migration/default；`decay = 2 ** (-age / half_life)`，半衰期默认 180 天并可按 kind 覆盖；pinned 只把 decay 下限提到 `pinned_decay_floor`（默认 1.0），不免除任何过滤。`MemoryHit.components` 保存四个分项，供 trace 与管理页解释排序。
- 抽取模型只能建议 importance，`MemoryService.parse_facts` 依据 kind 基线、置信度、证据质量合成最终值；管理员编辑写 `importance_source=admin`。
- `migrate_memory_v4` 为旧行补 `importance/importance_source/recalled_at/recall_count/decay_class`，缺失创建时间时用迁移时间并置 `migration_defaulted=true`，迁移前写 `.pre-memory-v4-*.bak`。升级前可用 `python -m core.cli --migration-report` 只读查看版本、旧关系行数与隔离表（不执行迁移）；确认后备份数据库，再启动服务完成迁移。回滚时停止服务并恢复 `.pre-memory-v4-*.bak`。

## 可信插件

完整编写指南、配置 Schema、能力接口、调试与常见错误见 [PLUGIN_GUIDE.md](PLUGIN_GUIDE.md)。

插件置于 `plugins/<directory>`，包括 `manifest.yaml` 和 `plugin.py`。三个现成示例默认禁用，可直接在 WebUI 启用。

```yaml
id: my.style
name: 风格插件
version: V1.0
api_version: 1
runtime: in_process
entry: plugin.py:register
error_policy: abort
timeout: 5
requires:
  contracts: ">=1.0,<2.0"
  plugins: []
permissions: [read:context, write:prompt]
attach:
  - stage: prompt.compile
    op: transform
    phase: post
    priority: 100
```

```python
from dataclasses import replace

def register(ctx):
    @ctx.hook('prompt.compile', 'transform', phase='post', priority=100)
    async def transform(packet, frame):
        # 完整可运行的修改方式参见 example_prompt/plugin.py。
        return replace(packet, template_id='my-style-v1')
```

阶段名：`ingress / normalize / session / trigger / context / prompt.compile / llm.invoke / validate / delivery / send / commit`。

- observe：`async (payload, frame) -> None`，只读、异常隔离。
- transform：`async (payload, frame) -> 同类型新载荷`。pre 校验输入类型，post 校验输出类型。
- replace：`async (input, frame) -> 阶段输出类型`，同阶段只能一个；无论替换与否，内核都执行硬约束。
- around：`async (payload, call_next, frame) -> 输出`；升序进入、逆序退出，可显式短路。下游已执行后的插件错误不得重复执行发送。
- provide：`async (registry, frame) -> None`，操作回合本地能力注册表。更常用的方式是在 register 中调用 `ctx.provide('channel:name', factory)`；factory 为无参工厂，返回 `async sender(part, ctx, index) -> Receipt`。能力类别保留 tool/retriever/channel/memory/llm/expression，其中 channel 支持默认发送阶段消费，tool/memory 在 M2 分别由 ToolRegistry 和 MemoryService 消费；retriever/llm/expression 保留扩展接口。

先按 phase，再按 priority、plugin_id 排序；依赖需显式声明，缺失、禁用或循环均拒绝。S10 整体不能注册钩子，只能在 `commit.memory / commit.relation / commit.audit` 使用 observe/transform。子步骤接收冻结映射，可用 `core.contracts.freeze({...})` 返回新对象；不得修改 turn_id/outcome。M2 的 commit.memory.items 是后台任务计划（kind/enabled），commit.relation.items 是受限关系增量；transform 的结果会由 CommitPort 在真实事务中执行。commit.audit 仍以摘要入审计。插件不能绕过 floors 或注入其他任务类型。

错误策略 skip/fallback 允许跳过故障 transform、回退 replace 到默认阶段；abort 中断回合。契约违规总是中断。连续三次失败触发 generation 内熔断，重载重置。Hook 必须是 async，受超时控制；不合作的阻塞代码无法在同进程可靠终止。

可声明 `config_schema` 指向插件目录内 JSON Schema。配置回退为用户值 → schema default → `ctx.get_plugin_config(key, default)`；保留 false、0 和空字符串。插件不得自行导入 core 实现或写持久化状态。权限字段是可信插件的声明约束，不提供操作系统级隔离。

重载先构建候选 registry 并验证版本、依赖、声明、签名与配置，再切换指针。插件首次执行时校验真实载荷契约。在途回合继续持有旧 Hook 对象，重载不保证回收插件自行创建的线程或连接。

## 密钥与控制台日志更新

provider 的 `key_env` 改为可选，新增可选 `api_key`（仅写）；直接密钥优先于环境变量。API 只回传 `api_key_configured` 布尔状态，提交时移除此元数据。以 provider id 匹配原密钥，改变 id 需重新填写密钥。清除不禁用环境变量回退。配置快照包含当前密钥，以保证在途回合继续使用旧凭据。

入口调用 `core.observability.configure_logging`，支持 INFO/DEBUG/WARNING/ERROR。应用事件在 LogRecord 创建前脱敏，控制台 formatter 再次脱敏；已轮换密钥保留在进程脱敏集合至退出。模型日志不包含请求 messages、Authorization 或服务端错误正文。按用户要求，控制台记录聊天接收/已发送回复正文；持久 trace 规则保持不变。

## M2 管理 API 与兼容

M2 的关系、主动、工具、摘要和任务 API 保留。记忆 API 已重写为四层模型，完整契约、导入文档、迁移和错误语义见本章「四层记忆 v3」。旧 `scope/scope_key` 不再是 MemoryItem/MemoryQuery 主路径，旧 `/migrations/*` 接口由 `/memory/import/preview`、`/memory/import`、`/memory/legacy/preview` 和显式 promote 取代；后端搬迁采用导出/切换/导入。

四层查询最多 5 次，所有查询带 tenant，并再次执行角色/用户/会话/可见性过滤。稳定用户在 S2 写入 memory_person_id，不复用 separate 模式的 PersonKey。四层 ContextBlock.source 分别为 world/persona/persona_person/persona_session，动态上下文按层保留完整块，世界观优先，静态人设/role/safety 保持 locked。

公开契约包括 MemoryItem、MemoryQuery、MemoryDraft、MemoryImportItem、MemoryImportDocument、MemoryView；静态 JSON Schema 在 core/contracts/schemas。所有写入经 commit_job/CommitPort，抽取通过 S10 outbox。自动抽取只写 persona_session/private，固定来源角色/稳定用户/发言人/会话和来源回合。

HTTP 固定管理 default 租户；归属字段不可编辑。导入和生成共用正文校验，拒绝类型强制转换、未知字段和客户端 owner_key/tenant_id/id/source。所有正文上限 500 字符，导入文件上限 1 MB/500 条，预览 token 单次使用、10 分钟有效，generation 变化返回 409。审计记忆 id/hash/层，不保存正文。Provider 写入通过 durable external_memory/external_delete 后台任务；远程调用不在 SQLite 事务内。

`RawInput.source` 必须与可信 `TrustedInvocation` 一致。默认 invocation 拒绝 admin 工具；Web/交互 CLI 才启用审批。S6 Agent 按完整工具组恢复；替换不得跳过权限、SafetyGate 或提交边界。

## 运行、升级与页面

项目要求 Python 3.12+。WebUI 默认监听 `127.0.0.1:8765`，由 `start-默认.bat` 或各核心的 `start-<名称>.bat` 经 `core.launch` 启动或复用同一管理服务；管理服务通过 `WorkspaceLock` 保证同一工作区只有一个写入者。核心业务数据保存在 `data/chatbot.sqlite3`（默认核心）和 `data/cores/<核心ID>.sqlite3`（新增核心），共享记忆等保存在 `data/shared.sqlite3`；`WorkspaceConfig` 负责共享/独立配置投影。首次安装：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m core.http
```

配置通过 `config.yaml` 持久化，密钥字段仅在本地保存，API 读取时不回显；配置保存后下一回合生效，在途回合保留旧快照。没有真实提供商时使用 Fake：聊天返回演示回复，抽取返回空事实，摘要使用本地回退，judge/planner 返回等待。

数据库当前为 `PRAGMA user_version=3`。升级前生成 `data/chatbot.sqlite3.pre-memory-v3-<时间戳>.bak`；旧 `memories` 表保留为 `memories_legacy`，不会静默注入。回滚时先停止服务、保存当前数据库，再用升级前备份恢复并运行旧代码；不要覆盖仍在运行的 WAL 数据库。

页面与主要入口：

| 页面 | 操作 |
|---|---|
| 聊天室 | 即时显示用户消息、停止回合、重命名/删除会话、人设绑定 |
| 人设 | 默认人设、展开编辑 A/soul/user、触发名字 |
| 核心配置 | 核心模型选择、每个模型提供商的可用性测试、首字延迟与输出 token 速度；密钥仅写入 |
| 插件 | `config_schema` 驱动的开关/文本框/选项框/数字框；保存或启停立即应用 |
| 运行流程 | S0–S10、输入/输出通道、插件挂载点、当前活动阶段 |
| 运行追踪 | 左侧易读回合摘要；右侧阶段、插件、调用用量和原始 JSON |
| 概览 | Token 总量、分会话用量、最近单次调用 |
| 记忆 | 四层记忆、预览、抽取、导入导出、旧数据分配、Provider 迁移；抽取模型与草稿模型可分别选择 |
| 身份共享 | Actor/Person、会话/人物覆盖、账号绑定 |
| 关系与情绪 | 三维关系、mood、floors、辅助抽取 |
| 主动开口 | 全局/会话开关、规则/planner、冷却、静默时段 |
| 工具与 MCP | 工具规格、审批、MCP 状态与重连 |
| 摘要与冷历史 | 摘要、来源回合、原文、工具组、后台重建 |
| 后台任务 | pending/running/done/failed、重试、辅助模型路由 |

管理页顶部的会话与发言者决定预览、身份和记忆上下文。Web/CLI 的默认发言者为 `local`；其他通道应传真实平台用户 ID。管理列表仅本机管理员可见，聊天注入仍执行可见性过滤。

## 四层记忆 v3

记忆是独立于聊天记录的结构化事实库，静态 `soul.md`/`A_*.md` 不会被记忆自动改写；聊天对象档案也只由管理员 API/UI 保存，自动抽取不会写入。

| 层 | owner | 可见性 |
|---|---|---|
| `world` | 当前租户 | 所有角色、所有会话 |
| `persona` | 当前角色 | 该角色跨聊天使用，不应包含具体用户隐私 |
| `persona_person` | 角色 + 稳定 `person_id` | `private` 仅该用户私聊；`shareable` 可用于该用户发言的群聊 |
| `persona_session` | 角色 + 完整会话 + 可选发言人 | `private` 仅当前发言人；`group` 仅该群共享 |

核心字段包括 `tenant_id/layer/persona_id/person_id/conversation_key/actor_id/audience/kind/content/source/confidence/evidence/supersedes/pinned/origin_conversation`。`owner_key` 由服务端计算，不能由客户端提交；内容 hash 使用规范化正文的 SHA-256，同一 owner/内容去重。`supersedes` 只允许同一 owner，旧记录保留用于审计但检索时排除。

`memory_person_id` 在 S2 由账号绑定解析，没有绑定时使用 `channel:user_id`；不要复用会在 `separate` 下随会话变化的旧 PersonKey。旧 identity 的 `separate/hybrid/same` 继续服务旧身份和关系功能，但不再决定四层记忆可见性。`memory.persona_person_enabled` 可关闭第三层查询。未实现的 `memory.auto_persona_person` 已移除；自动抽取仅写入 persona_session。旧 `memory.top_k` 在加载或保存时迁移到 `memory.total_top_k`（新字段优先），旧字段不再出现在有效配置中。

自动抽取只写当前角色、当前会话、当前发言人的 `persona_session/private`，使用来源回合之前的当前发言人用户消息作为证据，不写群共享、角色自身或世界观。`world/persona/persona_person` 由管理员、自然语言生成确认或文件导入写入。自动抽取和手动导入都经 S10 outbox；外部 Provider 写入使用 durable `external_memory/external_delete` 后台任务，远程调用不在 SQLite 事务内。

检索每回合最多按层查询 5 次：world、persona、persona_person、群共享 session、当前发言人 session。默认层配额为 4/4/4/6、总 top_k=12、最低置信度 0.6；先逐层检索，再按 `world → persona → persona_person → persona_session` 去重合并，世界观优先。Prompt 以独立 `ContextBlock.source` 保留完整块，不放进 system；预算不足按完整块裁剪并记录层数量、id/hash、裁剪原因及用户/会话哈希，不记录正文。

记忆 API（前缀 `/api/v1`）：

| 方法 | 路径 | 行为 |
|---|---|---|
| GET/POST | `/memory` | 分层过滤/分页列表；新增 |
| PUT/DELETE | `/memory/{id}` | 改正文、kind、audience、confidence、pinned / 删除；不可改 owner |
| GET | `/memory/summary` | 各层/角色计数、旧数据数量、生成可用状态 |
| POST | `/memory/preview` | 指定会话、发言人、角色、可选层的真实检索 |
| POST | `/memory/compose` | world/persona 自然语言草稿；不写库 |
| POST | `/memory/import/preview` | 校验统一文档或 `{document, source}` |
| POST | `/memory/import` | `{token, hash, on_conflict: skip/replace/supersede}` |
| GET | `/memory/export` | 统一文档；`/memory-export` 为别名 |
| GET | `/memory/legacy` | 当前租户可证明的旧记录 |
| POST | `/memory/legacy/preview` | 旧记录分配预览 |
| POST | `/memory/{id}/promote` | `{target_layer, confirm:true}`，显式向上提升 |
| POST | `/memory-extract` | 手动入抽取队列，固定来源回合边界 |

统一导入文档：

```json
{
  "schema_version": 1,
  "items": [
    {"layer": "world", "kind": "note", "content": "世界观设定", "audience": "shareable"},
    {"layer": "persona", "persona_id": "shizuku", "content": "角色自身设定"},
    {"layer": "persona_person", "persona_id": "shizuku", "person_id": "web:alice", "content": "用户偏好", "audience": "private"},
    {"layer": "persona_session", "persona_id": "shizuku", "conversation_key": "[\"default\",\"web\",\"private\",\"private:existing-id\",null]", "actor_id": "alice", "content": "本次对话事实", "audience": "private"}
  ]
}
```

会话 key 必须是现有完整 key；非 world 层必须填规范角色 id；session 的 person 由发言人解析，客户端不匹配会被拒绝；群共享要求 group 会话、空 actor/person。归属矛盾、未知字段、客户端 id/source/tenant_id、错误类型、已知密钥、空正文或超过 500 字符会被拒绝。文件最大 1 MB、500 条。预览 token/hash 单次使用、10 分钟有效，generation 变化返回 409。

升级/回滚：停止旧服务后启动新版自动升到 v3 并备份；旧记录进入待分配区，需在记忆页逐条指定目标层/角色/用户/会话/发言人，先预览再确认。旧表保留，重复分配默认 skip；无法证明租户的旧记录不显示、不注入，需离线核对。Provider 迁移采用显式导出 → 切换配置 → 预览导入，不提供旧 scope 的静默迁移。

## 工具、审批与 MCP

内置只读工具：`calculate`（有界四则运算，不使用 eval）和 `memory_search`（仅查询当前身份可见记忆）。

插件通过 `ctx.provide('tool:<id>', factory)` 注册，factory 返回 `(ToolSpec, async_callable)`。声明不自动授予 user 权限；未在 `tools.user_allowlist` 中核实的能力按 admin 处理，key 为 `tool:<id>`；MCP key 为 `mcp:<server_id>:<原始工具名>`。

admin 工具每次 call 独立审批：WebUI 聊天室/工具页显示待审批项，交互 CLI 输入 `y` 确认；非交互 CLI 默认拒绝。默认等待 120 秒；拒绝、超时、取消或进程重启后失效。Agent 最多 30 轮，工具默认超时 60 秒、结果最多 8000 字；只读工具可并行，有副作用的工具不自动重试。工具结果按不可信数据边界回灌，最终文本仍经过 SafetyGate。模型不支持 tools/tool_calls 时可关闭 `tools.enabled`。

MCP 只实现工具所需 stdio JSON-RPC：initialize、tools/list（分页）、tools/call、初始化和取消通知；不提供 sampling/resources/prompts、HTTP/SSE 或自动安装。配置示例：

```json
{"servers":[{"id":"local-echo","enabled":true,"command":".venv/Scripts/python.exe","args":["examples/mcp_echo.py"],"env_names":[]}]}
```

子进程只继承必要路径/临时目录和 `env_names` 明确列出的变量；断线/超时记录错误，重连不自动重放旧调用，取消通知不能撤销已发生的外部副作用。

## 主动、关系、摘要与后台生命周期

主动需要全局启用和逐会话启用同时满足。规则支持空闲秒数、未回复用户消息、每天 HH:MM 定时和感知线索；默认每日 8 次、冷却 30 分钟、静默 00:30–08:00、`Asia/Shanghai`。`rules` 命中后进行一次无工具主动生成；`planner` 先判断 observe/wait/send。NO_SPEAK 不写用户消息、不发送、不消耗冷却与次数；新用户消息使过期主动计划失效。主动消息仍通过 Kernel 的 S4–S10 保存并标注「主动」。

插件可用 `host_entry` 接管后台生命周期；声明 `replaces_services: [proactive]` 后核心主动调度器让出执行权，停用/卸载并重载后恢复。所有权只代表调度接管，不授予额外发送权限；替代宿主仍须调用可信 `Kernel.handle(..., invocation=TrustedInvocation('proactive', ...))` 并遵守总开关、会话许可、静默、冷却和日上限。当前可替换服务只有 `proactive`。

关系从 0 开始（lover 预设可不同）：好感/信任按正负信号最多 ±5/±3，熟悉度每成功用户回合 +1 或由辅助任务给受限增量；范围 0–100，支持 floors，共享人物更新在提交事务中按增量合并，mood 按会话维护。13 情绪为 happy/excited/soft/concerned/sad/hurt/annoyed/angry/shy/thoughtful/surprised/tired/calm；无动作或文本信号不输出情绪。

压缩默认达到 40 轮或输入达到配置模型窗口 80% 时触发，保留最近 20 轮、至少压缩 3 轮、间隔 180 秒。后台完成后下一轮注入摘要；原文和工具调用组完整保留；失败回退为带来源范围的本地摘要。摘要预算受保护，锁定内容与摘要无法放入总预算时明确失败。

后台任务由 S10 同事务写入 outbox，调用模型时不持有 SQLite 事务；完成后下一轮注入。HTTP/交互 CLI 自动启动 worker 和 scheduler，退出时取消在途任务并保留 pending，启动恢复 running；失败最多自动尝试 3 次，再由管理员重试。后台默认单 worker，同一队列串行；MCP 主子进程在关闭时终止。

## 测试与边界

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\lint-imports.exe
node --check core/web/app.js
node --check core/web/memory.js
node --check core/web/memory.js
```

自动测试使用 Fake/测试 Provider、临时 SQLite 和本地模拟 MCP，不访问真实 LLM、云记忆或第三方 MCP。HTTP 测试只用本机套接字；Windows 受限沙箱若禁止 socketpair 需改用普通 PowerShell。

系统是本机单用户管理服务，没有公网认证/多管理员隔离。插件为同进程可信代码，导入边界检查不是安全沙箱；不可信插件隔离、QQ/Live2D/语音核心适配仍由外部插件或后续工作包负责。S10 最终聊天提交失败恢复只在当前进程；后台任务使用持久 outbox，两者不要混为一谈。


## 提示词与 Agent 预算处理

`core/services/prompt_budget.py` 为最终 Prompt 校验和 Agent 提供统一的消息 JSON 字符计量、工具定义计量及完整历史回合裁剪。它是保守字符预算，不是模型实际 tokenizer。初始编译仍执行上下文筛选，最终在所有插件 post Hook 完成后补做准确到本地计量口径的检查。

最终校验先验证锁定人设、section 来源、system 一致性与消息角色，再保留 system 和当前 user，按最旧历史 turn ID 移除完整回合（包含工具调用/结果）；插件替换消息布局时按 user 边界分组。开启工具的普通回合预留 budget.tools，Agent 按相同口径计入实际工具定义。proactive 使用独立无工具路由。裁剪后重算 hash，trace 记录 prompt.budget 与 history.final_prompt_budget。

若只有固定内容仍超限，或 Agent 运行中的当前工具组增长超限，抛出 PromptBudgetExceeded；kernel 记录 prompt.budget_exceeded 及「提示词预算不足」，仅包含阶段、actual、limit、tool_cost，不泄露提示词。不会自动放宽预算或截断人设/当前工具组。

回归验证：`python -m pytest tests/test_prompt_budget.py tests/test_core.py tests/test_m2_runtime.py tests/test_proactive_voice.py`。覆盖插件追加协议后长群聊/私聊历史裁剪并进入模型、完整工具组裁剪、固定内容超限诊断以及既有 guard 行为。

## 主回复回归

运行 `python -m pytest tests plugins -q` 和 `node --test tests/test_workspace_ui.cjs`。核心与插件测试分属不同目录。用独立临时工作区检查旧模式加载、转写后取消与保存、来源冲突、记忆重放、同名群成员、表情抽样和工具多轮。

以同一模型、同一批输入比较 message_tokens 与 tool_tokens，真实费用以供应商 usage 为准。向量测试可设置 BANDORIBOT_VECTOR_CACHE 指向独立缓存目录。内置模型锁定版本，切换模型时按指纹隔离缓存。测试不要传入真实会话或密钥。记忆 last_confirmed_at 缺失时回退 created_at，不对存量做批量改写。
