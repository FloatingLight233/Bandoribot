# Bandoribot 插件编写指南

## 通用 WebUI 扩展

插件前端代码放在自己的目录中，不需要修改核心 WebUI 文件：

```yaml
web_ui:
  entry: web/ui.js
  slots: [chat, settings]
  settings_when_disabled: true
  assets: [web/style.css]
```

`entry` 为现有的插件内 ES 模块；`slots` 支持聊天室 `chat`、对应插件卡片内 `settings`。默认仅启用时挂载；`settings_when_disabled: true` 允许停用时显示设置和安装入口。`assets` 是额外资源白名单，支持 js/css/png/svg/jpg/webp，禁止越界路径，不要包含模型、密钥或配置。声明的文件通过同源 `/api/v1/plugins/{id}/assets/{路径}` 提供，内容摘要用于版本更新。

```javascript
export function mount(ctx) {
  ctx.host.append(ctx.node('p', '插件界面'));
  const timer = setInterval(() => { /* 更新状态 */ }, 2000);
  ctx.onCleanup(() => clearInterval(timer));
  // 也可返回清理函数，或异步返回清理函数。
}
```

上下文包括专属容器 `host`、`slot`、插件元数据 `plugin`、卸载中止信号 `signal`、`onCleanup(fn)`、`assetURL(path)`，以及 `api`、`editor`、`node`、`card`、`button`、`notice`、共享界面 `state`。api 路径相对 /api/v1；editor(operation,data) 自动调用当前插件编辑器。state.conversation 为当前会话完整键。不要替换核心视图或声明冲突的全局变量。

页面重建、离开页面、停用或注册表配置/资源变化时清理挂载并重新计算扩展；核心每两秒检查注册表变化。清理函数必须释放计时器、监听器和订阅，异步操作应检查 signal.aborted。模块可能被缓存，不要依赖顶层代码重复执行。后台录音仍需宿主管理租约，不依赖浏览器必定通知卸载。

配置 Schema 的动态选项支持 `x-options-source: conversations`。插件提供的选项使用 `x-options-source: plugin`，另声明 `x-options-plugin`、`x-options-operation`、`x-options-items`（默认 items），编辑器返回该数组字段，元素为 `{id,name}`。显示 name、保存 id，integer 字段转换为数字；编辑器须支持停用时读取。失败保留原值并提示。ASR 的设备列表通过此通用机制实现，核心没有 ASR 特判。

前端模块与可信 Python 插件一样不是沙箱，可调用同源接口、读取共享状态；只安装可信插件。资源白名单和 CSP 不构成插件权限隔离。扩展加载错误被隔离，不阻断核心页面。示例见 plugins/asr/web/ui.js。

> 适用版本：M2 + 四层记忆 v3（`api_version: 1`）。
> 读者：在本机编写、调试、安装可信插件的开发者。
> 读完本文应能独立写出一个带配置界面、可被 WebUI 立即应用、能在运行流程图中看到挂载点的插件。

## 0. 先理解边界

- 插件是**同进程可信 Python 代码**，不是沙箱。
- 普通插件 `entry` 只能导入 `core.sdk` 与 `core.contracts`；不能导入 `core.kernel`、`core.stages`、`core.services`、`core.bootstrap`、`core.http`、`core.cli` 等实现模块。需要长连接或后台服务时，使用独立的 `host_entry` 可信宿主入口；其权限边界与生命周期见第 10.1 节。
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
    host.py                 # 可选；host_entry 声明的宿主
```

`plugins/<目录>/manifest.yaml` 和 `plugin.py` 是最小要求。目录名建议与 `id` 一致，但以 manifest 的 `id` 为准。

```yaml
id: my.style
name: 我的风格插件
version: V1.0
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
| `replaces_services` | 否 | 替换内置后台服务，例如 `[proactive]`；必须同时声明 `host_entry`，见第 10.2 节 |
| `host_entry` | 否 | `文件:工厂`，如 `host.py:create_host`；启用后由核心自动管理宿主生命周期，见第 10.1 节 |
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

## 6.1 通用模型生成参数与结构化回复

`PromptPacket.generation_params` 是供所有插件使用的通用字段，不绑定 GPT-SoVITS 或任何插件 ID。默认值为空映射，因此未使用它的插件维持原行为。适用于同次生成译文、情绪标签、动作建议、结构化摘要等辅助数据，也可设置提供商支持的采样参数。

参数传递链路：

```text
prompt.compile / transform / post
  → PromptPacket.generation_params
  → ModelRouter
  → LLMRequest.params
  → OpenAICompatibleProvider 的 HTTP JSON 请求体
```

例如 `{"response_format": {"type": "json_object"}, "temperature": 0.3}`。这是请求级参数，保存插件配置不会自动改变参数，插件需在对应回合显式写入。公共 contracts 会冻结映射；始终通过 `dataclasses.replace()` 创建新载荷，不原地修改。

### 声明与示例

下例要求主模型同次返回原文和辅助字段，并在正文进入校验与发送前只留下 `reply`。示例采用严格失败策略：格式错误时中止该回合，避免解析失败后把原始 JSON 当正文发送。生产插件也可自行实现“普通文本保留、损坏结构恢复”等明确兜底策略。

```yaml
id: example.structured_reply
name: 结构化回复示例
version: 1.0.0
api_version: 1
runtime: in_process
entry: plugin.py:register
error_policy: abort
timeout: 5
requires:
  contracts: ">=1.0,<2.0"
  plugins: []
permissions:
  - read:context
  - write:prompt
  - write:output
attach:
  - stage: prompt.compile
    op: transform
    phase: post
    priority: 9000
  - stage: llm.invoke
    op: transform
    phase: post
    priority: 1
```

```python
import json
from dataclasses import replace
from core.contracts import digest


def register(ctx):
    @ctx.hook('prompt.compile', 'transform', phase='post', priority=9000)
    async def request_structure(packet, frame):
        instruction = (
            '\n请将最终回复输出为单个 JSON 对象，不加代码围栏：'
            '{"reply":"正常回复原文","auxiliary":{"emotion":"情绪标签"}}。'
            '保留原有安全与人格要求。工具调用照常进行，只有最终回复使用该结构。'
        )
        system = packet.system + instruction
        messages = (dict(packet.messages[0], content=system), *packet.messages[1:])
        params = dict(packet.generation_params)
        params['response_format'] = {'type': 'json_object'}
        return replace(packet, system=system, messages=messages,
                       hash=digest(messages), generation_params=params)

    @ctx.hook('llm.invoke', 'transform', phase='post', priority=1)
    async def extract_reply(response, frame):
        if response.model == 'command':
            return response
        data = json.loads(response.text)
        if not isinstance(data, dict) or not isinstance(data.get('reply'), str) or not data['reply'].strip():
            raise ValueError('Structured reply is missing reply')
        # auxiliary 如需传给自己的其他 Hook，应按 frame.turn_id 隔离保存，
        # 并在回合结束/过期时清理；不要把它拼接到 reply。
        return replace(response, text=data['reply'])
```

`prompt.compile` 的锁定人格、安全内容、消息角色和预算检查仍生效；增加协议文本也会占用 Prompt 预算。修改 system 时应同步 messages[0].content，不能覆盖原 system。`llm.invoke` 的后置 transform 在后续 validate、delivery、send、commit 之前执行，后续消费者拿到的是拆分后的正文，不需要自行解析协议。直接调用提供商或在拆分 Hook 之前读取响应的插件仍可能拿到原始结构。

### 参数与兼容边界

- `json_object` 约束 JSON 语法，不保证存在 `reply`、译文或业务要求的字段；仍须提示词说明并逐项校验。JSON Schema 结构化输出可通过提供商支持的 `response_format` 格式传入，支持情况由实际模型 API 决定。
- 核心不自动重试为普通文本模式，也不自动修复结构。提供商不支持参数时按模型请求失败处理；正常的路由重试/故障转移会保留本次参数，因此备选提供商也需支持它。
- 保留已有参数：先复制 `dict(packet.generation_params)` 再修改自己的字段。多个 Hook 使用同一参数时，后执行的值覆盖前者；嵌套对象不会自动合并。多个插件也不能各自要求不兼容的顶层 JSON 格式，应约定统一结构与一个拆分负责人。
- 不要在 generation_params 设置 `model`、`messages`、`tools`、`stream` 等由核心管理的字段。当前内置提供商将 params 合并进请求体，属于可信插件接口，不是经过白名单过滤的隔离边界。
- 内置 Agent 在构造工具回合时保留 generation_params。自行实现 `llm.invoke / replace`、自定义提供商或直接创建 LLMRequest 的插件，应主动传递 params；绕过 ModelRouter 时不会自动继承。演示 FakeProvider 不保证遵守远端结构化输出协议。
- 对私有辅助信息使用按回合隔离的 capability 或内部状态，配套生命周期清理；不要写入正文、聊天历史或完整响应日志。正文通过安全校验不意味着辅助字段也已校验，消费辅助字段前需自行验证格式、长度及业务权限。
- 升级到包含 generation_params 的核心后需重启服务；仅重载插件不能更新已导入的核心 contracts。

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

后端必须保留 `tenant_id/layer/persona_id/person_id/conversation_key/actor_id/audience` 等归属字段，并按 `MemoryQuery` 返回匹配项；不要自行扩大可见范围。四层分别是 `world`（租户共享）、`persona`（角色自身）、`persona_person`（角色 + 稳定用户）、`persona_session`（角色 + 会话 + 可选发言人）；自动抽取只写当前发言人 private session。核心字段、可见性、导入文档和预算细节见 DEVELOPMENT.md 的「四层记忆 v3」。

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

输入侧（如 QQ）由通道适配器在调用 `Kernel.handle` 前完成。需要长连接、监听服务或后台宿主的插件可以使用下面的 `host_entry` 生命周期接口，随正常核心入口自动启动。

### 10.1 通用宿主生命周期（host_entry）

适用于 QQ/其他 IM 输入适配器、WebSocket 长连接、监听服务及需要后台任务的插件。安装插件目录并启用后，沿用 `python -m core.http` 启动即可，不需要手动运行宿主脚本或为每个插件增加核心分支。首次升级到支持该接口的核心时，需要重启旧进程。

manifest 增加可选字段：

```yaml
host_entry: host.py:create_host
```

`host.py` 是可信的应用组合入口，与普通 SDK Hook 入口分开加载。工厂为同步 `create_host(application)`，返回实现 `core.sdk.PluginHost` 协议的对象：

```python
import asyncio

class Host:
    def __init__(self, application):
        self.application = application
        self.task = None

    async def start(self):
        self.task = asyncio.create_task(self.listen())

    async def listen(self):
        # 在这里建立连接并接收事件；适配为 RawInput 后调用
        # await self.application.kernel.handle(raw, invocation=TrustedInvocation('user', 'deny'))
        # 为你的通道安装 sender，回复经过核心发送与提交。
        await asyncio.Event().wait()

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

def create_host(application):
    return Host(application)
```

- 普通 `entry` 仍须遵守仅导入 SDK/contracts 的边界；`host_entry` 是明确的例外，可使用传入的完整应用对象进行通道、模型和人格集成。它拥有同进程可信代码权限，不能作为不可信插件沙箱。
- 核心不包含插件 ID 或连接协议的专用逻辑。宿主文件必须位于插件目录内，入口格式及路径在启用/保存配置时校验。
- `Application.start()`（包括 `python -m core.http` 和 CLI）按插件依赖顺序启动已启用宿主；`start()` 只负责创建后台任务并及时返回，不要直接等待长连接循环。启动超时 15 秒。
- 每次 registry generation 更新（保存设置、启停、重载）先按反向顺序停止旧宿主，再按依赖顺序创建新实例。当前实现重建全部已启用宿主，即使只修改了其他插件；宿主需支持安全取消在途任务。
- 核心退出时先停止宿主，再停止其他服务。`stop()` 必须清理连接、后台任务及安装到应用对象的包装器或 sender，允许部分启动失败后的清理，超时 10 秒。旧实例不保证跨重载复用。
- 一个宿主启动失败不会阻止其他宿主和 WebUI 运行。日志记录插件 ID 与错误类型；`GET /api/v1/plugins` 的 `host` 字段显示 `running/stopped/failed`。启动失败修复后可点击“重载全部插件”重试。
- 网络断线重连、队列上限、消息去重和任务异常监控由宿主实现。`running` 表示生命周期启动成功，不表示远端连接一定已建立。输入应携带真实会话/用户 ID；不能绕过安全检查或自动授予远端用户管理员权限。
- 参考 `plugins/napcatqq/host.py` 的 `RuntimeAdapter` 和 manifest。后续插件只需添加自己的 `host_entry`，不需要改核心或另外启动进程。

#### 宿主接入应用的常用位置

| 接口 | 用途与约束 |
|---|---|
| `application.config.values['plugins'][plugin_id]` | 读取当前启停状态与用户配置；不要直接写核心配置文件 |
| `application.kernel.handle(raw, invocation=TrustedInvocation('user', 'deny'))` | 将真实外部事件适配为 `RawInput` 后交给完整处理流程；`RawInput`、`TrustedInvocation` 从 `core.contracts` 导入 |
| `application.defaults.senders[channel]` | 注册 `async (part, turn_ctx, index) -> Receipt` 输出函数；停止时恢复旧值或移除自己注册的项 |
| `application.personas` | 读取人格列表与解析已选人格；不要修改全局默认来影响其他通道 |
| `application.kernel.stages` | 可信宿主确需包装阶段时使用；必须保留核心约束，停止时撤销自己的包装 |

不要在 `plugin.py:register` 或宿主模块的顶层执行网络连接、创建监听端口或启动任务：配置校验和重载会加载代码，应把这些副作用放在宿主 `start()` 中，把清理放在 `stop()` 中。宿主接入使用的是完整应用对象，属于可信组合接口；普通插件应继续优先通过 SDK Hook 与 capability 扩展。

### 10.2 外部通道会话与标题元数据（通用接口）

外部通道不需要自行写数据库或注册 WebUI 路由。向核心提交真实 `RawInput` 时，通过 `raw_meta['conversation_title']` 提供可选的显示标题：

```python
from core.contracts import RawInput, TrustedInvocation

raw = RawInput(
    channel='my_im', message_id=platform_message_id,
    conversation_type='group', conversation_id=platform_group_id,
    user_id=platform_user_id, text=text,
    raw_meta={'conversation_title': f'MyIM · 群聊 {group_name}（{platform_group_id}）'},
)
await application.kernel.handle(raw, invocation=TrustedInvocation('user', 'deny'))
```

- 会话键由 `tenant_id + channel + conversation_type + conversation_id + thread_id` 确定。群聊应始终用群号作为 `conversation_id`，私聊用稳定的对端用户 ID；`message_id` 每条消息变化，不能当作会话 ID。仅当平台确实存在独立话题时设置 `thread_id`。
- `conversation_title` 只影响显示，不改变会话键、人格归属或记忆范围。核心在提交阶段自动创建会话，规范化标题空白并最多保留 100 字；无标题时回退为“通道 · 群聊/私聊 ID”。
- 兼容旧会话的“新会话”标题，列表和记忆来源会显示可辨识的通道与平台 ID；收到带标题的新事件后可升级自动名称。用户手动改过的标题会保留。
- `GET /api/v1/conversations` 列出当前本地租户的全部通道会话，包含 `channel`、`conversation_type`、`can_send`；`GET /api/v1/messages?conversation_key=...` 可查看外部通道历史。会话列表、记忆所属会话和来源会话共用同一标题。
- 外部通道在聊天室中仅供查看。当前 `can_send` 仅对 `web` 通道为 true，核心拒绝把浏览器输入伪装成外部用户事件；应在原通道发言。这样后续 IM 插件可直接显示历史，而无需修改核心。
- 回合 ID、消息 ID 和记忆 evidence 是单次交互的来源记录，不代表创建了新的会话。不同群或私聊对象分别隔离，同一会话的多次回合共用一个稳定会话键。

人格预算 `budget.persona` 现在可在 WebUI“核心配置”的常用参数中调整。它是固定的提示阈值，不会自动增大或截断人格；`budget.total` 与输出预留仍决定整个回合的可用预算。增加人格预算不会自动增加总预算。

### 10.3 通用消息来源标注与多模态时间线

`Message` 新增可选 `metadata` 映射，默认空对象；原有字段和位置参数不变，旧消息及插件仍可加载。宿主通过 `RawInput.raw_meta['message_context']` 提供平台侧信息：

```python
raw_meta={'message_context': {
    'message_id': '平台消息ID',
    'speaker_id': '平台用户ID', 'speaker_name': '昵称或群名片',
    'time': 1796899297.0, 'time_basis': 'platform',
    'types': ['image', 'text'], 'reply_to': '被引用的平台消息ID或null',
}}
```

- 时间使用 Unix 秒。平台无时间时用接收时间并标记 `time_basis='received'`；未知旧媒体时间留空，不得伪造为当前时间。`types` 按平台消息中媒体段顺序记录。
- 核心提交时在独立 `message_metadata` 表保存这些信息，并以真实 RawInput 的消息 ID、发送者、通道、时间和引用关系覆盖对应归属字段。原有 `messages` 表及其内部消息 ID 不变，记忆 evidence、工具历史和其他插件无需更换 ID。读取 `store.history()` 时通过 `Message.metadata['message_id']` 获取平台消息 ID。
- 用户与 assistant 历史消息在 Prompt 中附带来源标签；当前消息有 `message_context` 时也添加标签。标签是来源数据，不是系统指令。历史保持核心提交顺序及完整工具调用分组；同秒消息维持原顺序，不按平台消息 ID 数值排序。源时间用于判断平台原始先后，不能把解析完成时间当作发言时间。
- 输出 sender 可在 `turn_ctx.state['delivery_metadata'][index]` 提供 `speaker_id/speaker_name/time/types/reply_to`，核心只读取这些显示字段。消息 ID仍来自成功的 Receipt；不要把触发回复的用户误标为 assistant 的发送者。
- NapCatQQ 图片描述和语音转写使用平台消息 ID 关联历史消息，附在原消息文本之后，不单独插到最新发言的位置；不会移动或拆开工具调用组。原消息已被历史预算/压缩裁掉、或属于当前消息时，媒体补充上下文明确包含原消息 ID、发送者、时间、类型及引用，并标记位置，避免把补充描述当作新发言。
- 旧数据库可自动建立独立元数据表；没有元数据的旧记录保持兼容，但不能还原原先未保存的平台消息 ID、昵称或媒体时间。自动标注不会恢复已丢失的原始附件，完整进程退出后的缓存限制仍适用。
- 来源标签与媒体描述占用正常的历史/动态/总预算。`Message.metadata` 是可选扩展；已有 ASR、GSV、桌宠和主动插件不必提供该字段，仍可使用原有契约。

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

### 11.4 NapCatQQ（通用宿主与输入适配器）

见 [plugins/napcatqq/README.md](plugins/napcatqq/README.md)：

- `entry: plugin.py:register` 注册唤醒 Hook，`host_entry: host.py:create_adapter` 注册通用生命周期宿主。
- 正常启动核心后自动管理 WebSocket 连接、消息接入和回复发送；无需单独启动 `host.py`。
- 支持触发词、@、戳一戳唤醒；群号、QQ 号和额外唤醒词每行一项；QQ 人格通过下拉框选择，默认跟随核心默认人格。
- 所选多模态模型解析图片，默认从最近唤醒位置起取 1 张；回复支持引用、@及戳一戳，并预留音频、图片和表情图片发送接口。
- Token 可直接填写或从环境变量读取；控制台打印收发消息、连接关闭与鉴权错误。使用前请核对 NapCat 的正向 WebSocket 地址和 Token。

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


### 配置编辑器入口 editor_entry

manifest 可声明 `editor_entry: host.py:create_editor`。这是与 host_entry 同等级的可信入口，工厂 `create_editor(application)` 返回 `async (operation, data) -> JSON value`，由本机 `/api/v1/plugins/{pid}/editor` 调用。插件停用时也可用于读取资源、生成配置；不得在工厂启动宿主或修改启停状态。路径必须位于插件目录，注册时验证。可信编辑器可抛出带固定 `public_message` 的 ValueError，接口返回 400 和该提示；不要将密钥或未经清理的提供商响应放入提示。


## 10.2 替换内置后台服务（replaces_services）

仅需后台任务时使用 `host_entry`；需要独占替换核心后台服务时，额外声明：

```yaml
id: my_scheduler
entry: plugin.py:register
host_entry: host.py:create_host
replaces_services: [proactive]
attach: []
```

普通入口仍可只写 `def register(ctx): pass`。宿主按第 10.1 节实现 `start()` / `stop()`，拥有自己的调度任务。当前可替换服务名只有 `proactive`（内置主动回复调度器）；其他核心服务尚未开放替换。此声明不替换普通消息响应、LLM、发送或 S10。

- 加载器验证字段为不重复的服务名数组，拒绝未知服务名；必须同时声明 `host_entry`。
- 启用的声明写入 `application.plugins.service_owners`，形式为 `{'proactive': 'my_scheduler'}`；核心按服务名让出调度，不依赖具体插件 ID。
- 同一服务只能有一个启用的所有者，冲突拒绝整个候选配置，现有 registry 保持不变。禁用插件不占用服务。
- 注册表切换后核心立即停止发起该服务工作；宿主按现有生命周期启动。停用或卸载并重载后所有权释放，核心在下一次轮询恢复。
- 宿主启动失败时仍保留所有权，不自动恢复核心，以免两套策略意外同时运行。检查宿主状态/日志，修复或停用插件即可恢复。
- 自定义宿主应记录创建时的 `application.plugins.generation`，每次检查以及模型判断后、发送前验证 generation 未改变，并确认仍为服务所有者；旧宿主不得在重载期间继续发起新发送。已经进入核心发送链的在途回合遵循原有回合生命周期。
- 所有权仅代表调度接管，不授予额外发送权限。主动回合通过可信宿主调用 `kernel.handle(raw, invocation=TrustedInvocation('proactive', 'deny', expected_activity))`，保留核心校验、发送和 S10 事务。`expected_activity` 应取自核心主动状态的 `last_input`，避免判断期间用户活动变化后仍发言。调度开关、允许对象、静默时段、每日上限等规则由替代宿主落实，可使用插件自身配置，无需强制继承被替代核心服务的总开关或会话许可；核心发送安全和 S10 事务仍必须保留。

参考 `plugins/proactive_reply`。后续替代主动调度插件只需增加插件目录，无需修改核心服务判断。

### 配置界面的通用模型选择器

字符串字段可声明 `x-options-source: models`，插件页自动读取核心 LLM 提供商，显示 ID 与模型名称：

```json
{"type":"string","title":"判断模型 ID","default":"","x-options-source":"models"}
```

保存值是 provider 的 `id`，不是远端模型名称，不包含 API Key。空值、模型用途和失效 ID 的处理语义由插件定义；界面会保留已失效的选项以便用户修正。空选项显示当前 planner 提供商 ID；planner 为空时显示“跟随核心默认模型路由”。列表读取 `/config` 返回的 `values.llm.providers`，包含全部已配置提供商。其他用途请在字段说明中明确空值语义。数组字段配合 `x-line-separated: true` 则按每行一项读取并保存为数组。


### 当前用户消息引用

`delivery` 插件可将 DeliveryPart.quote 设为当前真实用户输入的 message_id。当前输入尚未在 S10 落库时也允许引用；其他引用仍必须是当前会话中已记录的消息。合成的 proactive 输入不会获得此豁免。


## 插件控制台日志（通用方式，无需修改核心）

普通插件和可信宿主都可通过 Python 标准 `logging` 输出日志。核心正常启动时已经配置 root logger、控制台 handler、时间/等级格式及密钥脱敏 formatter；插件使用命名 logger 并保持默认传播即可复用。无需按插件名称在核心添加分支、额外 handler 或控制台 `print()`。`color == 'red'`只是修改日志颜色的示范。

```python
import json
import logging

LOG = logging.getLogger('bandoribot.plugins.my_plugin')


def log_event(name, *, color=None, level=logging.INFO, **fields):
    # JSON 转义换行/控制字符，避免业务数据打乱控制台日志。
    detail = json.dumps(fields, ensure_ascii=False, default=str)
    message = name + ' ' + detail
    if color == 'red':
        message = '\033[31m' + message + '\033[0m'
    LOG.log(level, '%s', message)


# Hook 内可使用 frame.turn_id 关联核心回合。
# log_event('触发回复', color='red', plugin='my_plugin',
#           turn=frame.turn_id, source='群聊概率接话')
```

使用固定事件名，字段按需携带 `plugin`、`turn`、`source`、`channel`、`conversation`、`provider`。模型判断分别记录开始、结构化结果（action/reason/wait_seconds）和失败/超时/取消，发送后的实际结果单独记录；不要把决定 send 记成发送成功。不要记录模型内部推理链、密钥、完整请求、图片 URL/base64 或完整聊天正文。模型返回的简短 reason 也应限长。

- 等级：常规过程用 INFO，异常用 WARNING/ERROR；核心日志级别高于 INFO 时，不显示过程日志。
- 红色：可按示例使用 ANSI 红色并在末尾复位。终端需支持 ANSI；重定向到文本文件可能保留颜色转义符。
- 不要调用 `logging.basicConfig(force=True)`、更改 root 等级、添加重复 handler、关闭 propagate 或自行重配核心日志系统。
- 普通 `plugin.py` 可导入标准库 `logging/json`，仍不可导入 `core.observability` 等核心实现模块。核心自带控制台的 `SecretFormatter` 会在输出时脱敏，但额外的自定义 handler 不一定有该保证，所以插件应从源头避免记录敏感数据。
- 可信 `host_entry` 可复用现有 `core.observability.event(name, level=..., **fields)` 记录普通结构化事件；该函数在创建 LogRecord 前脱敏并限制每字段长度。需要自定义颜色时，可像 `plugins/proactive_reply/host.py` 一样先调用 `redact()` 处理序列化字段，再使用命名 logger 输出。`redact/event` 是可信宿主可用的现有实现接口，不是普通 SDK 插件的导入入口。

主动回复插件的红色日志由 `host.py` 的 `redlog()` 与 `plugin.py` 的 `report()` 实现，均复用上述日志链路；核心没有为本插件添加专用日志逻辑。此前核心的服务接管、引用校验、设置渲染等修改属于其他功能，与控制台日志输出无关。


主动回复插件当前使用自身功能开关、名单及 schedule 调度限制，不依赖核心 proactive.enabled 或会话 proactive.enabled。schedule 包含 quiet_start/quiet_end/timezone/daily_cap；每日后台主动计数按插件时区查询已成功提交的 proactive 回合，不直接改写核心计数或权限。


### 主动回合的 ingress 元数据观察

可信 `source=proactive` 回合仍跳过普通 ingress 默认实现、transform/around/replace 以及 normalize/session/trigger，避免重新执行用户命令或唤醒策略。但现在会按 registry 顺序执行 ingress 的 observe Hook（pre/post 均执行），让 GSV 等消费者通过同一接口取得回合会话元数据。观察器收到的 RawInput.source 仍为 proactive，不代表真实用户消息，不应据此记录用户活动、重置冷场计时或把合成 message_id 用作平台引用目标。

GSV 的现有 ingress observe / delivery observe 因而同时支持普通和主动回合，不需要对具体主动回复插件 ID 添加判断。NO_SPEAK 不会进入语音排队；GSV 自身频道、名单、服务与音频长度限制继续生效。

## 16. 人设、聊天对象档案与记忆 v4 的插件契约

本节是 v4 的强制约束。插件不得再假设角色目录存在 `user.md`，也不得自行拼接 persona、读取 `persona.user` 或按昵称推断用户身份。

### 16.1 Prompt 快照与可写范围

- 每回合开始时核心冻结 `PersonaRender`（人设）与 `SubjectSnapshot`（当前聊天对象档案）。`prompt.compile` 的 `post` Hook 收到的是不可变 `PromptPacket`；`pre` Hook 收到的是 `ContextSnapshot`，不要把它当 Prompt。
- 锁定 section：`persona`、`role`、`safety`、`user_profile`。任何 Hook 都不得改写这些 section 的文本，也不得让 `packet.system` 不再以核心 system 开头；核心 guard 会直接判定回合失败。
- 插件新增 section 必须满足：`id` 以 `plugin:` 开头，`source` 等于该插件在 `manifest.yaml` 中的 `id`。未注册来源的 section 会被 guard 拒绝。新增文本仍计入总 Prompt 预算。全部 post Hook 完成并通过结构校验后，核心会按最终消息大小移除最旧的完整历史回合；人格、当前输入、插件输出协议不会被截断。固定内容本身超限时仍明确失败。
- 插件可以修改 `style`/`time`/`context` 等非锁定 section；不要新增会覆盖 `user_profile` 或把档案/聊天内容提升为 system 指令的逻辑。
- 主动回复、语音格式等“必要提示”应作为 plugin section 加入，而不是直接改写 `packet.messages` 的 system/user 内容。历史做法（例如 GSV 的格式约束、主动回复的 `NO_SPEAK` 约束）已改为注册 section；新插件请沿用。

### 16.2 身份与档案

- 输入适配器只提供事实身份（平台、主体 ID、群 ID、发言人）；不要直接读/写 `user.md`，也不要自行把显示名当 person id。核心用 `subjects.group_isolation` 决定群档案隔离。
- `PersonaText` 不再有 `user` 字段。需要用户信息时只能依赖核心注入的 `user_profile` 区；插件贡献的用户相关上下文必须带来源/证据、明确的 audience 与 untrusted 语义。
- 人格切换：通道插件通过 `app.personas.set_channel_resolver(channel, resolver)` 注册解析器（`plugins/napcatqq` 已迁移）。resolver 在每回合开始时求值，因此只影响下一回合；不要 monkey-patch `Personas.select`，不要在一轮中途改人格。
- 需要给模型增加语音/输出格式时，声明 `output_format`/格式 section 并接受预算与 guard 校验，不能改 persona snapshot。

### 16.3 记忆与关系

- `MemoryItem` 新增 `importance`（0–1）、`importance_source`、`created_at/recalled_at/recall_count`、`decay_class`、`migration_defaulted`；`MemoryHit` 新增 `components`。记忆后端插件只负责存储与取回，核心负责可见性、证据、替代/过期与排序；不得自行绕过过滤或把 importance 当作权限。
- 抽取类插件只能建议 importance，不能决定最终落库值；不得直接写聊天对象档案，也不得把 ASR 转写、旁听消息或群成员私人内容写进共享记忆。
- ASR 等输入插件通过 `RawInput.raw_meta.modality=audio_transcription` 标记转写；它仍是当前发言人的输入，不得覆盖发言者身份，也不构成用户档案事实。
- 关系 key 只由核心 `RelationshipService` 计算（含 persona）；插件不得自行构造或迁移旧关系 key。

### 16.4 兼容与禁用

- 仍使用旧 `persona.user`、旧 PromptSection 顺序或旧关系 key 的插件不属于 v4 兼容范围；核心不会提供隐式回退。请按本节迁移，或在配置中明确禁用。
- 核心配置 `compat.plugin_api_version` 与 manifest 的 `api_version` 必须一致（当前为 1）；不匹配的插件在 registry 重建时直接拒绝加载，并给出启动错误。`requires.contracts` 仍使用现有范围校验。
- 现有示例插件 `example.prompt/example.memory/example.llm` 默认禁用，仅用于演示；生产不要启用会向 system 追加任意文本的示例。


### 最终提示词预算

- 核心在全部 `prompt.compile/post` Hook 之后执行最终历史裁剪。历史按原始 turn ID 整组移除，工具调用与结果一并保留或移除；替换消息布局时按 user 边界分组。不要依赖每条旧历史必定保留。
- `core.services.prompt_budget` 统一计算消息 JSON 序列化字符数（`ensure_ascii=False`）与工具定义开销；这是确定性的保守估算，不是提供商 tokenizer 的精确 token 数。
- 普通工具回合额外预留 `budget.tools`，Agent 实际工具定义使用相同计量口径，定义总量不超过该预留。后台 proactive 路由不携带工具，不预留该项。
- 上限为 `budget.total - budget.reserved_output`。最终裁剪会重新计算 Prompt hash，并记录 `prompt.budget` 和 `history.final_prompt_budget`。
- 固定内容已超限或当前工具调用过程中新增消息超限时，不拆分当前工具组、不截断核心约束；记录 `prompt.budget_exceeded` 的阶段、actual、limit、tool_cost。日志不包含提示词正文。插件应限制自身追加长度。
