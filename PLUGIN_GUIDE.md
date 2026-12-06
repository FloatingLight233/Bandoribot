# Bandoribot 插件编写指南

> 适用版本：M2 + 四层记忆 v3（`api_version: 1`）。
> 读者：在本机编写、调试、安装可信插件的开发者。
> 读完本文应能独立写出一个带配置界面、可被 WebUI 立即应用、能在运行流程图中看到挂载点的插件。

## 0. 先理解边界

- 插件是**同进程可信 Python 代码**，不是沙箱。
- 插件只能导入 `core.sdk` 与 `core.contracts`；不能导入 `core.kernel`、`core.stages`、`core.services`、`core.bootstrap`、`core.http`、`core.cli` 等实现模块。
- 插件不得直接写聊天数据库、配置、S10 事务或伪造消息；持久化只通过能力接口与服务端提交。
- 插件错误按 manifest 的 `error_policy` 处理；契约违规总是中断回合。
- 插件在加载时校验声明、依赖、导入边界、异步签名、配置 Schema；启用后才执行真实载荷。
- 运行中可热重载；在途回合继续使用旧 Hook，新回合使用新 generation。

## 1. 目录与最小插件

```text
plugins/
  my_plugin/
    manifest.yaml
    plugin.py
    config.schema.json      # 可选
```

`plugins/<目录>/manifest.yaml` 和 `plugin.py` 是最小要求。目录名建议与 `id` 一致，但以 manifest 的 `id` 为准。

```yaml
id: my.style
name: 我的风格插件
version: 1.0.0
api_version: 1
runtime: in_process
entry: plugin.py:register
description: 在 Prompt 编译后追加一条风格说明。
error_policy: abort
timeout: 5
requires:
  contracts: ">=1.0,<2.0"
  plugins: []
permissions:
  - read:context
  - write:prompt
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
    async def style(packet, frame):
        addition = '\n请保持温和、简洁的语气。'
        system = packet.system + addition
        messages = (dict(packet.messages[0], content=system), *packet.messages[1:])
        sections = tuple(
            replace(section, text=section.text + addition) if section.id == 'style' else section
            for section in packet.sections
        )
        return replace(packet, system=system, messages=messages, sections=sections)
```

启动后插件默认可能是禁用状态；在 WebUI「插件」页启用或点「重载全部插件」。

## 2. manifest 字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 全局唯一，建议反向域名风格，如 `my.style` |
| `name` | 是 | WebUI 显示名 |
| `version` | 是 | 插件版本，字符串 |
| `api_version` | 是 | 当前固定为 `1` |
| `runtime` | 是 | 当前固定为 `in_process` |
| `entry` | 是 | `文件:函数`，默认示例 `plugin.py:register` |
| `description` | 否 | WebUI 插件卡片说明 |
| `error_policy` | 否 | `skip` / `abort` / `fallback`，默认 `skip` |
| `timeout` | 否 | 单 Hook 超时秒数，默认 5，必须 `>0` 且 `<=120` |
| `requires.contracts` | 是 | 当前必须写 `">=1.0,<2.0"` |
| `requires.plugins` | 否 | 依赖的插件 id 列表；依赖必须已启用，不能成环 |
| `permissions` | 否 | 声明式权限，见下文；不是操作系统沙箱 |
| `attach` | 否 | Hook 声明列表；必须与 `ctx.hook(...)` 注册完全一致 |
| `config_schema` | 否 | 插件目录内 JSON Schema 文件名，如 `config.schema.json` |

允许的 `permissions`：

```text
read:context
read:config
write:prompt
write:output
register:capability
send:channel
```

权限是声明约束，加载器只校验取值；不要把它当成安全隔离。

## 3. 五个 Hook 类型

### 3.1 observe

```python
@ctx.hook('context', 'observe', phase='post', priority=100)
async def inspect(payload, frame):
    # 只读；不要修改 payload；返回 None
    return None
```

- 用于日志、指标、旁路记录。
- 异常被隔离，不会中断回合。
- 不能改变主链。

### 3.2 transform

```python
@ctx.hook('prompt.compile', 'transform', phase='post')
async def modify(packet, frame):
    return replace(packet, template_id='my-style-v1')
```

- 必须返回**同类型的新载荷**，不能原地修改 frozen dataclass。
- `phase: pre` 在默认阶段前执行，`post` 在默认阶段后执行。
- 每一步都会重新校验输入/输出类型与边界 Schema。
- 返回错类型属于契约违规，即使 manifest 写 `skip` 也会中断。

### 3.3 replace

```python
@ctx.hook('llm.invoke', 'replace')
async def replace_llm(packet, frame):
    return LLMResponse('固定回复', model='my-model')
```

- 每个阶段最多一个 replace；同一阶段冲突会导致加载失败。
- replace 替代阶段默认实现，但**不能绕过**内核硬约束：SafetyGate、锁定人格、身份、预算、发送边界等仍会执行。
- S10 `commit` 禁止 replace；只能使用 `commit.memory / commit.relation / commit.audit` 子步骤的 observe/transform。

### 3.4 around

```python
@ctx.hook('send', 'around', priority=100)
async def around_send(plan, call_next, frame):
    # 进入
    result = await call_next(plan)
    # 退出
    return result
```

- 升序进入、逆序退出，形成洋葱模型。
- 必须调用 `call_next`；内核会阻止调用两次。
- 可显式短路，但不要在下游已执行后重复发送。
- 适合计时、限流、包裹发送等横切逻辑。

### 3.5 provide / capability

`provide` 不是普通数据 Hook，常用方式是在 `register` 中直接注册能力：

```python
def register(ctx):
    ctx.provide('tool:echo', lambda: (spec, echo))
```

能力类别：

```text
tool / retriever / channel / memory / llm / expression
```

当前有消费者的是 `tool`、`memory`、`channel`；其余类别保留扩展接口。

## 4. 阶段、载荷与挂载点

| 阶段 | ID | 输入 → 输出 | 典型用途 |
|---|---|---|---|
| `ingress` | S0 | `RawInput → RawInput` | 输入观察、来源标记、入口过滤 |
| `normalize` | S1 | `RawInput → Message` | 文本/附件归一化、补元数据 |
| `session` | S2 | `Message → Message` | 会话/身份相关旁路处理 |
| `trigger` | S3 | `Message → TurnDecision` | 触发判断观察、策略扩展 |
| `context` | S4 | `TurnDecision → ContextSnapshot` | 上下文/记忆观察或注入 |
| `prompt.compile` | S5 | `ContextSnapshot → PromptPacket` | 改 Prompt、风格、工具说明 |
| `llm.invoke` | S6 | `PromptPacket → LLMResponse` | 替换/包裹模型调用 |
| `validate` | S7 | `LLMResponse → AcceptedOutput` | 输出清理、审核、格式处理 |
| `delivery` | S8 | `AcceptedOutput → DeliveryPlan` | 分段、引用、通道选择 |
| `send` | S9 | `DeliveryPlan → tuple[Receipt, ...]` | 发送包裹、外部输出 |
| `commit` | S10 | `AcceptedOutput \| None → CommittedTurn` | 只能观察/转换子步骤 |

S10 子步骤：

```text
commit.memory    后台任务计划（kind/enabled）
commit.relation  受限关系增量
commit.audit     审计摘要
```

规则：

- `commit` 整个阶段不能注册 Hook；`commit.*` 只允许 `observe` / `transform`。
- 子步骤载荷是冻结映射；返回新对象，保持 `turn_id/outcome` 不变。
- `commit.memory` 的 `items` 是后台计划，不是直接写数据库；不能注入未知任务类型。
- `commit.relation` 只能修改受限增量，服务端仍执行范围/floors 校验。
- 插件不能绕过 S10、SafetyGate、权限或预算。

## 5. 排序、冲突与生命周期

同一阶段排序键：

```text
phase: pre(0) / core(1000) / post(2000)
priority: 升序
plugin_id: 字典序
```

- `pre` transform 在默认阶段前，`post` 在其后。
- `around` 按排序升序进入、逆序退出。
- 同阶段多个 `replace` 直接拒绝。
- `requires.plugins` 必须已启用且无环；缺失/禁用/循环拒绝加载。
- 所有 Hook 必须是 `async`，并用声明中的 `phase/priority` 注册；多一个少一个都会导致 manifest 校验失败。
- 连续三次 Hook 失败触发该插件 generation 内熔断；重载后重置。
- 热重载先生成候选 registry，验证通过后切换；在途回合仍持有旧 Hook。

## 6. 错误策略

```yaml
error_policy: skip      # 观察/转换失败尽量跳过；replace 失败回退默认
error_policy: abort     # 失败中断当前回合
error_policy: fallback  # 转换失败回退到默认阶段
```

- 契约违规（错类型、缺字段、Schema 不符）总是中断，不受 `skip` 影响。
- observer 异常总是隔离。
- 下游已执行后的 around 异常不能再次执行发送。
- 超时按 Hook 的 manifest `timeout` 控制；同进程阻塞代码无法可靠强制终止，插件应主动配合取消。

## 7. 配置 Schema 与 WebUI

在 manifest 中声明：

```yaml
config_schema: config.schema.json
```

`config.schema.json` 使用 JSON Schema Draft 2020-12：

```json
{
  "type": "object",
  "title": "我的插件设置",
  "properties": {
    "enabled": {
      "type": "boolean",
      "title": "启用附加说明",
      "default": true
    },
    "tone": {
      "type": "string",
      "title": "语气",
      "enum": ["soft", "neutral"],
      "default": "soft"
    },
    "addition": {
      "type": "string",
      "title": "附加 Prompt",
      "default": "\n请使用温和语气。",
      "maxLength": 1000
    }
  },
  "required": ["enabled", "tone", "addition"],
  "additionalProperties": false
}
```

插件中读取：

```python
def register(ctx):
    enabled = ctx.get_plugin_config('enabled', True)
    tone = ctx.get_plugin_config('tone', 'soft')
    addition = ctx.get_plugin_config('addition', '')
```

取值顺序：

```text
用户保存值 → schema default → get_plugin_config(key, 代码默认)
```

`False`、`0`、空字符串都是有效值，不会被当成缺省。

WebUI「插件」页会按 Schema 渲染：

| JSON Schema | 控件 |
|---|---|
| `boolean` | 开关 |
| `string` + `enum` | 选项框 |
| `string` | 文本框；长文本/`maxLength` 较大时文本域 |
| `integer` / `number` | 数字框 |
| `array` / `object` | JSON 文本域 |

保存或启停后立即重建 registry，下一回合生效；配置错误会在保存时返回 400。插件卡片是纵向可展开布局；运行流程页会显示该插件的挂载点。

建议为所有字段提供 `title` 和 `default`，否则 WebUI 只能显示字段名或空值。

## 8. 能力：工具

```python
from core.contracts import ToolSpec


def register(ctx):
    spec = ToolSpec(
        name='echo_demo',
        description='回显输入文本',
        parameters={
            'type': 'object',
            'properties': {'text': {'type': 'string', 'maxLength': 4000}},
            'required': ['text'],
            'additionalProperties': False,
        },
    )

    async def echo(args):
        return args['text']

    ctx.provide('tool:echo_demo', lambda: (spec, echo))
```

要求：

- capability 名必须是 `tool:<id>`；
- factory 无参，返回 `(ToolSpec, async callable)`；
- `ToolSpec.name` 只能使用 `[A-Za-z0-9_-]`，长度 1–64；
- callable 必须是 `async`；
- `parameters` 必须是合法 JSON Schema；
- `timeout` 默认 60 秒，最大 60；`result_limit` 最大 8000；
- 插件声明的工具等级不会自动获得 user 权限；未在 `tools.user_allowlist` 中核实的能力按 admin 处理；
- 工具结果会作为不可信数据回灌给模型，最终文本仍经 SafetyGate。

WebUI「工具与 MCP」页可查看工具和审批调用。

## 9. 能力：记忆后端

实现 `MemoryStore` 协议对象：

```python
from core.contracts import MemoryItem, MemoryHit


class MyMemory:
    async def query(self, q):
        # q: MemoryQuery，包含 tenant_id/layer/persona_id/person_id/conversation_key/actor_id/text/kinds/limit
        ...

    async def upsert(self, item: MemoryItem):
        ...

    async def delete(self, item_id: str):
        ...

    async def export(self) -> bytes:
        ...

    async def import_(self, data: bytes):
        ...


def register(ctx):
    ctx.provide('memory:my_backend', MyMemory)
```

记忆 v3 的 `MemoryItem` 有四层：

```text
world / persona / persona_person / persona_session
```

后端必须保留 `tenant_id/layer/persona_id/person_id/conversation_key/actor_id/audience` 等归属字段，并按 `MemoryQuery` 返回匹配项；不要自行扩大可见范围。完整模型见 [MEMORY_V3_GUIDE.md](MEMORY_V3_GUIDE.md)。

## 10. 能力：输出通道

```python
from time import time
from core.contracts import Receipt


def register(ctx):
    async def send(part, turn_ctx, index):
        # part: DeliveryPart；turn_ctx: TurnContext；index: 分段序号
        await external_send(part.text)
        return Receipt(part.channel, f'external:{index}', 'delivered', time())

    ctx.provide('channel:l2d', lambda: send)
```

说明：

- capability 名必须是 `channel:<name>`；
- factory 返回 `async (part, ctx, index) -> Receipt`；
- 默认 S9 会优先使用内置 `web/cli` sender；只有 DeliveryPart 的 `channel` 没有内置 sender 时才使用插件能力；
- 如果要把回复导向外部通道，通常需要同时用 S8 transform/replace 把 `DeliveryPart.channel` 改成目标通道名，或替换 S9；
- `Receipt.status` 只能是 `delivered/failed/unknown`；`unknown` 不会被当作成功重发；
- 发送是外部副作用；不要在事务内调用，且要配合取消。

输入侧（如 QQ）通常由外部通道适配器在调用 `Kernel.handle` 前完成；插件可挂 `ingress` 做观察/过滤，或后续实现独立适配器。当前插件能力只覆盖发送通道，不提供输入适配器注册。

## 11. 插件示例

### 11.1 Prompt 风格（transform）

见 [plugins/example_prompt](plugins/example_prompt/)：

- manifest：`prompt.compile` / `transform` / `post`；
- schema：`tone`、`enabled`、`addition`；
- WebUI 可切换开关、选择语气、编辑附加 Prompt；
- 保存后下一回合生效。

### 11.2 替换模型（replace）

见 [plugins/example_llm](plugins/example_llm/)：

- manifest：`llm.invoke` / `replace`；
- schema：`model`、`reply`；
- 不访问网络，直接返回固定文本，适合验收与流程演示。

### 11.3 独立记忆后端（provide）

见 [plugins/example_memory](plugins/example_memory/)：

- manifest：`attach: []`、`permissions: [register:capability]`；
- `ctx.provide('memory:example', IndependentMemory)`；
- 数据保存在插件目录自己的 SQLite 中，不直接写核心数据库。

## 12. 本地开发与测试

推荐先用临时目录和 `PluginManager` 验证 manifest：

```python
from pathlib import Path
from core.plugins import PluginManager

manager = PluginManager(Path('plugins'))
manager.reload({'my.style': {'enabled': True, 'config': {}}})
print(manager.items)
print(manager.capabilities)
```

端到端：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\lint-imports.exe
node --check core/web/app.js
```

调试入口：

- WebUI「插件」：状态、错误、配置、挂载点、失败次数。
- WebUI「运行流程」：插件挂载点和当前活动阶段。
- WebUI「运行追踪」：阶段耗时、插件事件、调用用量、原始 trace。
- 控制台：插件错误、熔断、配置校验失败。
- `/api/v1/plugins`：JSON 形式的状态、schema、config、attach。
- `/api/v1/flow`：当前阶段与插件挂载。

## 13. 常见错误

| 现象 | 原因 | 处理 |
|---|---|---|
| `Hook not declared in manifest` | manifest 与 `ctx.hook` 的 stage/op/phase/priority 不一致 | 两边完全一致 |
| `Manifest hook registration mismatch` | 声明数量与实际注册数量不同 | 删除多余 attach 或补注册 |
| `Hooks must be async` | 使用了同步函数 | 改为 `async def` |
| `S10 allows only observe/transform substeps` | 在 commit 阶段用了 replace/around | 改用子步骤 observe/transform |
| `Plugin imports implementation` | 导入了 `core.stages/services/kernel` 等 | 只导入 `core.sdk`、`core.contracts` |
| 配置保存 400 | Schema 校验失败 | 检查 required/type/enum |
| 配置值被默认值覆盖 | 使用 `value or default` 判断 | 用 `ctx.get_plugin_config`，它保留 false/0/空串 |
| 插件修改后不生效 | 未启用/未重载，或在途回合使用旧 Hook | 启用并等待下一回合或重载 |
| 阶段结果类型错误 | transform 返回错类型 | 用 `dataclasses.replace` 创建同类型新对象 |
| 重复发送 | around 在下游异常后再次调用发送 | 下游执行后不要重试发送 |

## 14. 安全清单

- 只安装可信插件；同进程代码可以访问文件、网络和进程内对象。
- 不记录 API Key、用户隐私、完整 Prompt。
- 不直接读写核心 SQLite、不修改 config.yaml、不伪造 S10 结果。
- 外部网络/工具调用设置超时、限制结果大小、检查返回值。
- 处理取消：`asyncio.CancelledError` 必须继续抛出。
- 插件状态不要依赖进程内全局变量实现持久化；需要持久化时使用 capability/独立存储。
- 插件 UI 的配置 schema 是可信输入约束，不是安全边界；服务端仍会校验。

## 15. 提交前检查清单

- [ ] `manifest.yaml` 的 stage/op/phase/priority 与 `ctx.hook` 完全一致
- [ ] 所有 Hook 都是 `async`
- [ ] 没有导入 core 实现模块或使用相对导入
- [ ] transform 返回同类型新对象，未修改 frozen 数据
- [ ] replace 阶段唯一，且不尝试替换 S10
- [ ] 配置有 schema、默认值和 title；false/0/空串行为正确
- [ ] 能力名以 `tool:` / `memory:` / `channel:` 开头
- [ ] 工具/通道/记忆实现有超时、限制和失败返回
- [ ] 没有把密钥或完整用户正文写日志/trace
- [ ] 在 WebUI 启用、保存、重载、禁用均正常
- [ ] 运行流程页能看到挂载点，运行追踪能看到插件事件
- [ ] `pytest`、`lint-imports`、`node --check` 通过
