# 开发接口

## 内核与目录

`core.bootstrap.Application` 是组合入口。`core.kernel.Kernel` 只持有注入的 StageSpec、配置、人格、插件及 CommitPort；不导入具体阶段。契约在 `core.contracts`，插件 SDK 在 `core.sdk`。默认阶段集中在 `core.stages.DefaultStages`，服务分别实现 SQLite、人格和模型。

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

Kernel 在取得会话锁后捕获配置、人格和插件 generation。配置变更与管理绑定通过管理接口审计；回合业务写入只在 S10。S10 SQLite 事务不包含网络请求。

## HTTP API

前缀 `/api/v1`，写请求必须使用 JSON。浏览器写请求检查 Origin 与 Sec-Fetch-Site，Host 限制为本机。未提供跨域许可。服务仅监听 127.0.0.1。

| 方法与路径 | 输入 / 输出 |
|---|---|
| GET `/status` | 计数、演示状态、活动回合、失败提交、`active_stages` |
| GET `/flow` | S0–S10 阶段、输入/输出通道、插件挂载点、当前活动阶段 |
| GET `/usage` | 总 token、按会话、最近单次调用 |
| GET `/config` | `{values, schema}`；provider 不返回 api_key，使用 api_key_configured 标记 |
| PUT `/config` | 完整 values 对象；provider 可写 api_key；省略/空值保留，clear_api_key=true 清除；返回新 generation |
| GET `/personas` | id/name/version/aliases/trigger_names 列表 |
| GET `/personas/default` | `{default}` 当前默认人格 |
| PUT `/personas/default` | `{persona}`；保存后新会话使用，写入 config |
| GET `/personas/{id}` | 人格详情与各文件正文（A/soul/user） |
| PUT `/personas/{id}` | `{files?: {文件名: 正文}, trigger_names?: [...]}`；校验路径、A+soul 12000 字符、user.md 2000 字符 |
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

触发名字现在由当前会话选中人格的 `trigger_names` 决定，`trigger.names` 仅保留为旧配置兼容字段，不参与匹配。WebUI 聊天室对用户消息做本地即时显示，回合结束后以 SQLite 提交结果为准；失败或未提交的本地气泡会标为「未提交」。

## 可信插件

完整编写指南、配置 Schema、能力接口、调试与常见错误见 [PLUGIN_GUIDE.md](PLUGIN_GUIDE.md)。

插件置于 `plugins/<directory>`，包括 `manifest.yaml` 和 `plugin.py`。三个现成示例默认禁用，可直接在 WebUI 启用。

```yaml
id: my.style
name: 风格插件
version: 1.0.0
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

## M2 管理 API 与四层记忆 v3

M2 的关系、主动、工具、摘要和任务 API 保留。记忆 API 已重写，完整路径、导入文档、迁移和错误语义见 [MEMORY_V3_GUIDE.md](MEMORY_V3_GUIDE.md)。旧 `scope/scope_key` 不再是 MemoryItem/MemoryQuery 主路径，旧 `/migrations/*` 接口由 `/memory/import/preview`、`/memory/import`、`/memory/legacy/preview` 和显式 promote 取代；后端搬迁采用导出/切换/导入。

四层查询最多 5 次，所有查询带 tenant，并再次执行角色/用户/会话/可见性过滤。稳定用户在 S2 写入 memory_person_id，不复用 separate 模式的 PersonKey。四层 ContextBlock.source 分别为 world/persona/persona_person/persona_session，动态上下文按层保留完整块，世界观优先，静态人格/role/safety 保持 locked。

公开契约包括 MemoryItem、MemoryQuery、MemoryDraft、MemoryImportItem、MemoryImportDocument、MemoryView；静态 JSON Schema 在 core/contracts/schemas。所有写入经 commit_job/CommitPort，抽取通过 S10 outbox。自动抽取只写 persona_session/private，固定来源角色/稳定用户/发言人/会话和来源回合。

HTTP 固定管理 default 租户；归属字段不可编辑。导入和生成共用正文校验，拒绝类型强制转换、未知字段和客户端 owner_key/tenant_id/id/source。所有正文上限 500 字符，导入文件上限 1 MB/500 条，预览 token 单次使用、10 分钟有效，generation 变化返回 409。审计记忆 id/hash/层，不保存正文。Provider 写入通过 durable external_memory/external_delete 后台任务；远程调用不在 SQLite 事务内。

`RawInput.source` 必须与可信 `TrustedInvocation` 一致。默认 invocation 拒绝 admin 工具；Web/交互 CLI 才启用审批。S6 Agent 按完整工具组恢复；替换不得跳过权限、SafetyGate 或提交边界。
