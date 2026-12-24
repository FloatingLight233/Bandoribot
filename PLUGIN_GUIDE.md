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
| `config_scope` | 否 | 多核心配置作用域声明；未声明时整个插件配置仅当前核心使用 |

`config_scope` 使用相对 `plugins.<id>` 的 JSON Pointer，将资源存档与使用选择分开：

```yaml
config_scope:
  default: core                 # 默认所有字段仅当前核心独立
  shared: [/config/voice_profiles]
```

或全部字段共享（例如 ASR）：

```yaml
config_scope:
  default: shared
```

也可以 `default: shared` 配合 `core: [/config/active_profile]`。声明的映射覆盖其全部子项；不能声明数组下标或父子重叠路径。共享配置保存后会刷新到所有核心，核心独立字段不会互相覆盖。插件运行时仍通过 `ctx.get_plugin_config` 读取合并后的完整配置。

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

### Hook 共用的只读 `Frame`

内核调用 Hook 时，最后一个参数 `frame` 是冻结的 `core.contracts.Frame`。`trace_id`、`turn_id` 用于关联日志和回合，`stage`、`plugin_id` 标识当前阶段和插件。`contract_version` 默认为 `1`，`deadline_ms` 默认为 `None`。

- `frame.persona_id` 是本轮实际人设的规范 ID，适合关联持久数据。
- `frame.persona_name` 是该人设的显示名称，适合匹配同名配置。会话选择“跟随默认人设”且没有其他绑定时，这里直接得到默认人设的名称。

内核在 `ingress` 前按频道解析器、会话绑定、私聊个人绑定、租户绑定、全局默认人设的顺序选定人设。同一回合的各阶段使用同一份人设快照。插件需要跨阶段或排队处理时，按 `frame.turn_id` 保存选择结果。两个新字段追加在 `deadline_ms` 后，手动构造 `Frame` 时均默认为空字符串，原有位置参数顺序不变。

例如，GSV 开启人设跟随后，在 `ingress` 中用 `frame.persona_name` 精确匹配 `voice_profiles` 的键。名称为空或未命中时跳过本轮语音翻译和合成，文字回复照常投递。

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
- replace 替代阶段默认实现，但**不能绕过**内核硬约束：SafetyGate、锁定人设、身份、预算、发送边界等仍会执行。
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

S5 `prompt.compile` 的 `PromptPacket.messages` 是模型侧 Prompt：历史消息正文开头的元数据已转换为紧凑 JSON 数组，字段顺序为 `message_id, speaker_id, speaker_name, time, types, reply_to, channel, role, attachments`，缺失值为 `null`，未知扩展字段放在末尾对象中；附件对象保持原样。Web 与 NapCatQQ 格式相同。该转换只影响发给模型的 Prompt，不影响 `RawInput`、`Message.metadata`、插件 context、HTTP/JSON 输入输出或本地持久化。后置 Prompt 插件应把 `messages` 当作最终提示词文本，不要将其当作可回写的原始消息/元数据。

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
            '保留原有安全与人设要求。工具调用照常进行，只有最终回复使用该结构。'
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

`prompt.compile` 的锁定人设、安全内容、消息角色和预算检查仍生效；增加协议文本也会占用 Prompt 预算。修改 system 时应同步 messages[0].content，不能覆盖原 system。`llm.invoke` 的后置 transform 在后续 validate、delivery、send、commit 之前执行，后续消费者拿到的是拆分后的正文，不需要自行解析协议。直接调用提供商或在拆分 Hook 之前读取响应的插件仍可能拿到原始结构。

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

- capability 名可用 `tool:<id>`，新插件建议 `tool:<插件ID>:<名称>`；
- factory 无参，返回 `(ToolSpec, async callable)`；
- `ToolSpec.name` 只能使用 `[A-Za-z0-9_-]`，长度 1–64；
- callable 必须是 `async`；原有单参数兼容，双参数 `(arguments, tasks)` 可使用回合绑定的任务端口；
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

- 普通 `entry` 仍须遵守仅导入 SDK/contracts 的边界；`host_entry` 是明确的例外，可使用传入的完整应用对象进行通道、模型和人设集成。它拥有同进程可信代码权限，不能作为不可信插件沙箱。
- 核心不包含插件 ID 或连接协议的专用逻辑。宿主文件必须位于插件目录内，入口格式及路径在启用/保存配置时校验。
- `Application.start()`（包括 `python -m core.http` 和 CLI）按插件依赖顺序启动已启用宿主；`start()` 只负责创建后台任务并及时返回，不要直接等待长连接循环。启动超时 15 秒。
- 每次 registry generation 更新（保存设置、启停、重载）先按反向顺序停止旧宿主，再按依赖顺序创建新实例。当前实现重建全部已启用宿主，即使只修改了其他插件；宿主需支持安全取消在途任务。
- 核心退出时先停止通用工具任务调度及在途执行，再停止插件宿主及其他服务。`stop()` 必须清理连接、后台任务及安装到应用对象的包装器或 sender，允许部分启动失败后的清理，超时 10 秒。旧实例不保证跨重载复用。
- 一个宿主启动失败不会阻止其他宿主和 WebUI 运行。日志记录插件 ID 与错误类型；`GET /api/v1/plugins` 的 `host` 字段显示 `running/stopped/failed`。启动失败修复后可点击“重载全部插件”重试。
- 网络断线重连、队列上限、消息去重和任务异常监控由宿主实现。`running` 表示生命周期启动成功，不表示远端连接一定已建立。输入应携带真实会话/用户 ID；不能绕过安全检查或自动授予远端用户管理员权限。
- 参考 `plugins/napcatqq/host.py` 的 `RuntimeAdapter` 和 manifest。后续插件只需添加自己的 `host_entry`，不需要改核心或另外启动进程。

#### 宿主接入应用的常用位置

| 接口 | 用途与约束 |
|---|---|
| `application.config.values['plugins'][plugin_id]` | 读取当前启停状态与用户配置；不要直接写核心配置文件 |
| `application.kernel.handle(raw, invocation=TrustedInvocation('user', 'deny'))` | 将真实外部事件适配为 `RawInput` 后交给完整处理流程；`RawInput`、`TrustedInvocation` 从 `core.contracts` 导入 |
| `application.defaults.senders[channel]` | 注册 `async (part, turn_ctx, index) -> Receipt` 输出函数；停止时恢复旧值或移除自己注册的项 |
| `application.personas` | 读取人设列表与解析已选人设；不要修改全局默认来影响其他通道 |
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
- `conversation_title` 只影响显示，不改变会话键、人设归属或记忆范围。核心在提交阶段自动创建会话，规范化标题空白并最多保留 100 字；无标题时回退为“通道 · 群聊/私聊 ID”。
- 兼容旧会话的“新会话”标题，列表和记忆来源会显示可辨识的通道与平台 ID；收到带标题的新事件后可升级自动名称。用户手动改过的标题会保留。
- `GET /api/v1/conversations` 列出当前本地租户的全部通道会话，包含 `channel`、`conversation_type`、`can_send`；`GET /api/v1/messages?conversation_key=...` 可查看外部通道历史。会话列表、记忆所属会话和来源会话共用同一标题。
- 外部通道在聊天室中仅供查看。当前 `can_send` 仅对 `web` 通道为 true，核心拒绝把浏览器输入伪装成外部用户事件；应在原通道发言。这样后续 IM 插件可直接显示历史，而无需修改核心。
- 回合 ID、消息 ID 和记忆 evidence 是单次交互的来源记录，不代表创建了新的会话。不同群或私聊对象分别隔离，同一会话的多次回合共用一个稳定会话键。

人设预算 `budget.persona` 现在可在 WebUI“核心配置”的常用参数中调整。它是固定的提示阈值，不会自动增大或截断人设；`budget.total` 与输出预留仍决定整个回合的可用预算。增加人设预算不会自动增加总预算。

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
- 支持触发词、@、戳一戳唤醒；群号和私聊 QQ 号分开填写，支持 `*` 和 `!号码`，额外唤醒词每行一项；QQ 人设通过下拉框选择，默认跟随核心默认人设。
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

字符串字段可声明 `x-options-source: models`，V2 插件页统一选择主回复或辅助模型池：

```json
{"type":"string","title":"判断模型类型","default":"auxiliary","x-options-source":"models"}
```

保存值为 `main` 或 `auxiliary`，插件不选择具体 provider 或模型名称；需要多模态时另设布尔字段并传入 `requires_multimodal`。核心按用户排序、角色及多模态能力选择模型，沿用超时拉黑和故障转移。数组字段配合 `x-line-separated: true` 则按每行一项读取并保存为数组。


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
- 插件新增 section 必须满足：`id` 以 `plugin:` 开头，`source` 等于该插件在 `manifest.yaml` 中的 `id`。未注册来源的 section 会被 guard 拒绝。新增文本仍计入总 Prompt 预算。全部 post Hook 完成并通过结构校验后，核心会按最终消息大小移除最旧的完整历史回合；人设、当前输入、插件输出协议不会被截断。固定内容本身超限时仍明确失败。
- 插件可以修改 `style`/`time`/`context` 等非锁定 section；不要新增会覆盖 `user_profile` 或把档案/聊天内容提升为 system 指令的逻辑。
- 主动回复、语音格式等“必要提示”应作为 plugin section 加入，而不是直接改写 `packet.messages` 的 system/user 内容。历史做法（例如 GSV 的格式约束、主动回复的 `NO_SPEAK` 约束）已改为注册 section；新插件请沿用。

### 16.2 身份与档案

- 输入适配器只提供事实身份（平台、主体 ID、群 ID、发言人）；不要直接读/写 `user.md`，也不要自行把显示名当 person id。核心用 `subjects.group_isolation` 决定群档案隔离。
- `PersonaText` 不再有 `user` 字段。需要用户信息时只能依赖核心注入的 `user_profile` 区；插件贡献的用户相关上下文必须带来源/证据、明确的 audience 与 untrusted 语义。
- 人设切换：通道插件通过 `app.personas.set_channel_resolver(channel, resolver)` 注册解析器（`plugins/napcatqq` 已迁移）。resolver 在每回合开始时求值，因此只影响下一回合；不要 monkey-patch `Personas.select`，不要在一轮中途改人设。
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
- `core.services.prompt_budget` 统一估算消息 JSON（`ensure_ascii=False`）与工具定义的 Token 开销；当前估算器按中日韩字符约 1.5 Token、其他字符约 1/3 Token，再加消息协议开销，不是提供商 tokenizer 的精确计数。
- 普通工具回合额外预留 `budget.tools`，Agent 实际工具定义使用相同计量口径，定义总量不超过该预留。后台 proactive 路由不携带工具，不预留该项。
- 上限为 `budget.total - budget.reserved_output`。最终裁剪会重新计算 Prompt hash，并记录 `prompt.budget` 和 `history.final_prompt_budget`。
- 固定内容已超限或当前工具调用过程中新增消息超限时，不拆分当前工具组、不截断核心约束；记录 `prompt.budget_exceeded` 的阶段、actual、limit、tool_cost。日志不包含提示词正文。插件应限制自身追加长度。
## 模型用量统计接口

概览按数据库中累计的实际请求统计，不再限定最近 500 个回合。主回复、Agent 工具轮次、图片解析、辅助任务、后台压缩/抽取、主动回复 planner、插件独立模型调用及提供商测试均纳入。每次重试是不同请求；失败、取消或回合提交失败前已消耗的用量也保留。计数来自提供商的 `usage`，不使用 Prompt 预算估算器补齐消耗。

### 使用核心模型的插件

宿主经通用门面调用，不能自行指定模型名称。`role` 可取 `main` 或 `auxiliary`，`requires_multimodal` 声明是否需要多模态；`plugin_id` 和 `purpose` 用于归属统计。

```python
response = await application.services.invoke(
    packet, ctx, role='auxiliary', requires_multimodal=False,
    plugin_id='my_plugin', purpose='classify',
)
# response.text / tool_calls 是结果；usage 是提供商统计，usage_id 是本次请求编号。
result = {'text': response.text, 'usage': dict(response.usage), 'usage_id': response.usage_id}
```

`ctx` 必须携带 `config`、`turn_id`、`trace`，有会话时同时传 `conversation`（ConversationKey）或 `conversation_key`。核心自动登记各次请求，不需要再次上报。门面返回值会隐藏具体模型和原始提供商响应。插件转换或拆分 LLMResponse 时须保留 `usage` 和 `usage_id`；用 `dataclasses.replace` 可以保留这些字段。已有主回复的语音翻译、QQ JSON 回复/动作解析共用同一次请求，不应作为插件新请求再次计数。

LuvPet 的独立动作选择与编辑器生成现使用该门面。其内部 JSON 映射结果保留 `.usage` / `.usage_id` 属性，避免将用量字段混入动作映射；编辑器 `compose` 返回 `{"mappings": {...}, "usage": {...}, "usage_id": "..."}`。动作选择的引用写入回合 state。GPT-SoVITS 的音频记录新增 `llm_usage={usage, usage_id, shared: true}`，只引用主回复用量，不重复上报。当前本地 ASR 与 TTS 服务没有提供商 LLM Token 统计，不能用转写字数、音频长度冒充 Token。

### 插件自行访问外部模型

确实需要自有协议的插件，在宿主中通过 `application.services.usage`（公开类型 `core.sdk.UsagePort`）上报。每一次实际网络请求生成独立 `call_id`，同一请求重复上报相同 ID 不会重复累加；首次登记后不覆盖，因此应在响应结束、异常或取消的 finally 中只提交最终已知数据。重试请求使用新 ID。

```python
import uuid

call_id = uuid.uuid4().hex
usage = {}
status = 'error'
try:
    response = await my_client.generate(...)
    usage = response.get('usage') or {}
    status = 'ok'
finally:
    application.services.usage.report(
        usage, call_id=call_id, ctx=ctx, source='plugin', plugin_id='my_plugin',
        role='auxiliary', purpose='classify', status=status,
    )
```

`report` 返回请求 ID。无 ctx 时可显式传 `turn_id`、`conversation_key`；不要伪造会话归属。`usage` 支持 OpenAI 的 `prompt_tokens/completion_tokens/total_tokens`，也支持 `input_tokens/output_tokens`；计数必须是非负整数，不接受布尔值。未给 total 时汇总已知输入与输出。其他提供商明细字段原样保留，不额外加到 total 中，避免重复计算缓存、推理等子项。未返回 usage 时传 `{}`，该请求计入 unknown，Token 合计不填估算值。返回部分字段时只合计已知数据；reported 表示至少返回一个计数字段，不代表完整账单。异常若携带 usage，须保留并上报。不得把密钥、Prompt 或完整响应写入 usage。

### 查询接口与历史导入

- `GET /api/v1/usage`：`total`（prompt/completion/total）、`coverage`（calls/reported/unknown）、`by_conversation`、`by_source`、`by_plugin`、最近 100 条 `calls`；`scope=all_saved_requests`。
- `GET /api/v1/usage/calls?limit=100&offset=0&plugin_id=my_plugin`：返回 `items/count/limit/offset`，limit 范围 1–500，支持 `plugin_id`、`source`、`conversation_key` 精确筛选。单条含 call_id、时间、归属、角色、用途、状态、原始 usage、known 和汇总计数。
- 宿主可直接调用 `application.services.usage.summary()` 或 `.calls(limit=100, offset=0, plugin_id='my_plugin')`，参数及返回语义与 HTTP 相同。普通 Hook 通过自己的宿主/能力接口取得该端口，不导入核心存储实现。

首次查询自动分批读取旧 turns/jobs trace，并保存导入进度；优先读取 `model.response`，避免与 Agent/aux 的重复 usage 事件相加。新 trace 的 usage_id 与账本共用，重复扫描不会重复计数。账本在程序重启后保留；清理会话不清除累计消耗。旧版本未保存的插件调用、被覆盖的后台重试 trace 或提供商未返回的用量无法恢复。FakeProvider 不产生远端模型消耗，不计入实际请求统计。

## 计划任务、动作与斜杠指令扩展

此节适用于 BandoriBotV2 新的通用任务服务。原有 `calculate`、`memory_search` 保留，新增 `tasks` 模型工具；聊天中的普通请求由模型结合人设决定是否创建，`/task <描述>` 强制进入参数解析与创建流程。两种入口共用持久化、权限和调度；命令、回执及后续真实回复全部进入上下文。

核心提供三份独立契约：`task:<插件ID>:<名称>` 登记其他工具的计划任务，`action:<插件ID>:<名称>` 供定时工具调用插件动作，`command:<插件ID>:<名称>` 注册命令。使用 `ctx.provide(name, factory)`，factory 返回 `(spec字典, async处理器)`；manifest 需要 `register:capability`，新增插件只修改自己的目录。

可运行的完整示例位于 `plugins/task_example/`，默认停用。在插件页启用后，`朋花 /task_example:count 一段文字` 登记一个非定时任务，由插件宿主统计字符数并回报，结果会进入独立「任务管理」页。它同时演示动作及指令注册，不依赖真实模型和外部通道。

## 一、登记工具自己的计划任务

```python
def register(ctx):
    async def lifecycle(request):
        # operation=start/update/pause/resume/cancel；不得重新执行已成功的外部动作。
        # 可由宿主读取通用任务列表，按最新状态协调自己的工作。
        return {'state': 'success'}

    ctx.provide('task:demo:export', lambda: ({
        'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}},
                       'required': ['query'], 'additionalProperties': False},
        'controls': ['pause', 'resume', 'cancel', 'update'],
        'timeout_s': 30,
    }, lifecycle))

    async def command(request, tasks):
        staged = tasks.register('task:demo:export', {'query': request['argument']},
            operation_id=request['turn_id'] + ':export', title='导出任务')
        return '任务已提交：' + staged['id']

    ctx.provide('command:demo:export', lambda: ({'description': '创建导出任务'}, command))
```

`parameters` 校验来源工具自己的 payload，不需要 `first_run_at` 等定时字段。`controls` 只声明确实支持的管理操作，页面据此显示按钮；`update` 的新 payload 使用同一 Schema 校验。命令端口 `tasks.register` 只允许当前插件自己的命名空间，创建者、租户与权限由核心从真实调用身份确定。

模型工具同样可以登记任务：保留原有单参数 `async handler(arguments)`，也支持 `async handler(arguments, tasks)`。第二个参数是核心绑定当前回合和插件身份的同一任务端口；使用 `tasks.operation_id` 作为操作 ID，可在重复提交时去重，同时区分不同回合和不同工具调用。`ToolSpec.read_only` 默认 false；只有声明为只读的工具可以并发读取，不能通过只读端口登记任务。插件工具仍沿用原来的 `tools.user_allowlist` 权限规则。

```python
from core.contracts import ToolSpec

async def export_tool(arguments, tasks):
    return tasks.register('task:demo:export', arguments,
                          operation_id=tasks.operation_id, title='导出任务')

ctx.provide('tool:demo:export', lambda: (
    ToolSpec('demo_export', '创建导出任务', parameters, read_only=False), export_tool))
```

登记返回 `pending_commit`；自然语言模型工具随本回合 S10 成功提交后生效，显式 `/` 命令则在空人设执行事务提交后、人设回复生成前生效。插件不得在登记时立即开始可产生外部效果的工作。事务提交后核心投递 `start` 控制请求，后续控制请求含 `operation_id`、`operation`、`attempt`、`version`、`data` 和 `task`。过期版本请求标记跳过；处理中重启则标记结果未知，不自动重新投递。

宿主通过已有的 `application.services` 门面取得自己来源的生产者端口：

```python
producer = application.services.tasks.producer('task:demo:export')
for task in producer.list():
    if task['state'] == 'active':
        # 在此协调自己的工作；处理外部效果时自行持久化幂等键和执行进度。
        producer.report(task['id'], expected_version=task['version'],
                        state='completed', result={'download': '结果引用'})
```

`producer.list()` 仅返回该来源的任务。`report()` 只允许对本来源、当前 active 且版本匹配的任务提交 `active/completed/failed` 状态和结果；暂停、取消或已被更新时会拒绝过期回报。通用列表中的 `payload.progress` 保存工具回报的进度或结果，不要求工具修改核心页面。

管理变更先由核心保存状态，再投递给来源处理器；执行详情中的 `control_requests` 展示是否已收到成功、失败或未知回执。插件应结合最新任务状态和版本协调工作，而不能把历史 `start` 通知当成永久执行许可。已完成的远端动作无法通过取消撤回。

## 二、注册定时工具可调用的插件动作

```python
async def echo(request):
    return {'state': 'success', 'value': request['arguments']['text']}

ctx.provide('action:demo:echo', lambda: ({
    'description': '返回指定文本作为动作结果',
    'parameters': {'type': 'object', 'properties': {'text': {'type': 'string'}},
                   'required': ['text'], 'additionalProperties': False},
    'channels': ['web', 'napcatqq'],
    'timeout_s': 30,
}, echo))
```

动作请求包含 `task_id`、`occurrence_id`、`action_id`、`attempt`、完整 `target` 会话对象、`target_user_id` 和 `arguments`。会话对象包含租户、通道、群聊/私聊、会话 ID 与 thread_id，不用会话名称或昵称代替稳定 ID。插件继续检查自己的开关、白名单、目标及通道权限；核心登记成功不会绕过这些限制。

回执 `state` 必须为 `success/failed/unknown`；可附 `value` 和 `error`。`success` 表示插件确认动作成功，`failed` 表示已确认未完成，`unknown` 表示可能已经发生外部效果但无法确认。超时、连接异常和非法回执按未知处理。不能把“请求已入队”描述为远端执行成功；异步插件需自行对账后返回可信回执，或返回 unknown。

QQ 插件现已在自己的 `plugin.py` 注册 `action:napcatqq:poke`，参数为 `{"user_id":"目标QQ号"}`，复用原通道的 `poke` 能力及发送开关、白名单校验。该动作只执行戳一戳，不伪造聊天文本；是否写入聊天上下文仍由插件决定，核心调度器不实现戳一戳上下文规则。

### 定时计划格式

```json
{
  "title": "分次问候",
  "first_run_at": "2026-12-14T08:00:00+08:00",
  "count": 3,
  "interval_min_s": 5,
  "interval_max_s": 5,
  "target": "napcatqq:group:123456",
  "target_user_id": "987654",
  "actions": [
    {"id":"reply", "kind":"reply", "instruction":"结合执行时的上下文简短问候"},
    {"id":"poke", "kind":"plugin", "name":"action:napcatqq:poke",
     "arguments":{"user_id":"987654"}, "depends_on":["reply"]}
  ]
}
```

`text` 动作使用 `text` 字段原样投递；`reply` 使用 `instruction`，每次读取执行时的上下文并走主回复 S0–S10 及现有插件 JSON 回复钩子；`plugin` 使用注册名称和参数。`target` 省略时为创建所在会话，显式指定时使用完整 policy_id 或完整会话对象。示例日期只是格式演示，实际请求必须是当前或未来时间。

`media` 动作可发送已保存的图片或音频，结构为 `{"kind":"media","text":"可选正文","attachments":[{"type":"image","id":"核心媒体ID"}]}`，纯媒体时可省略 text。附件必须先经 `application.services.media.save(data, mime)` 保存，调度器不接受任意本地路径；原文件和核心解析结果继续由媒体服务管理。

插件动作也可返回 `{"state":"success","value":{},"message":{"text":"正文","attachments":[...]}}`，将待发送的回复交给核心统一投递。此时不要在处理器里再次发送同一消息；任务动作的最终成功以核心投递回执为准，回复和附件正常入库并参与上下文及主动回复计算。`value` 仍只是工具结果，不会自动变成聊天消息；戳一戳等纯动作可只返回执行回执。

通道发送器通过 `supports_attachments = True` 声明支持 `DeliveryPart.attachments`，必须确认所有文本及媒体均已被通道接受后才返回 delivered。Web/CLI 本地邮箱和 NapCat 已适配；未声明支持的通道会明确失败，不会默默丢弃媒体后报告成功。计划执行不会引用合成的任务消息 ID，QQ 引用仅使用已有真实消息。

`depends_on` 引用动作 ID，核心校验引用存在且无环；省略表示独立动作。参数中的 `{"$from":"前置动作ID"}` 引用该动作整个 `value`，且必须声明相同依赖。前置动作明确成功才解锁依赖，失败或未知时依赖动作跳过，独立动作继续；成功动作不会重放。

次数表示计划执行点的总数，每次到期领取或被恢复流程标记错过后消耗一个计划点。错过或失败不会为了凑足成功数而延长任务。随机计划每次抽取并立即保存下一次时间，重启复用该值；不补发停机期间错过的计划点。任务仅在主程序运行期间执行。

### 重试和幂等

来源任务处理器和插件动作均默认不重试。只有明确失败且错误码符合声明时，才按如下策略重试；unknown 永不自动重试，已经成功的动作也不重试。

```python
spec['retry'] = {'max_attempts': 3, 'delay_s': 2, 'errors': ['temporarily_rejected']}
```

`max_attempts` 为含首次在内的总尝试次数，范围 1–5；`delay_s` 为 0–3600 秒。外部幂等键建议使用 `(task_id, occurrence_id, action_id)`，不能加入 attempt 而使同一动作变成新效果。若远端支持查询，插件应先对账；远端不提供幂等或查询能力时，不能承诺恰好执行一次。

## 三、通用斜杠指令

显式命令和补问后的继续执行采用空人设执行上下文（空 PersonaText、PersonaRender、用户档案及无人设钩子），权限仍使用真实调用者身份。命令先提交真实执行结果，再由本轮选定人设通过主模型表述；该阶段不开放工具，也不允许 QQ JSON 额外戳一戳；@ 和引用仍遵守插件开关及有效 JSON 选择。任务变更不在聊天中附加内部执行回执，明细保留在管理页与 trace；表达模型失败时回退到简短确认；不能以人设拒绝或回复中断撤销已提交命令。S10 继续保存命令输入、人设回复与 trace，自然语言非指令的自主工具调用仍沿用原有 S10 提交规则。

命令执行回执与命令变更在同一事务保存，以真实输入的 tenant/channel/message_id 去重。即使执行后 S10 聊天记录提交失败，重放同一消息也只读取已有执行结果，不再次创建任务或修改人设绑定。

`command:<插件ID>:<名称>` 默认对应 `/<插件ID>:<名称>`，spec 支持 `description`、`aliases` 和 `timeout_s`。处理器为 `async handler(request, tasks)`，request 含 `argument`、`turn_id`、真实 `actor` 和 `conversation`，返回非空文本；`tasks` 是绑定当前回合和插件来源的任务登记端口。

`/help` 自动收集可见指令。所有斜杠命令都要先写当前人设触发词或 @，例如 `朋花 /help`。核心保留 `/help`、`/persona`、`/task`、`/plugin`，注册时拒绝与核心或其他指令/别名冲突。核心仅按 `admin_commands` 判断命令是否限管理员，命令名与别名共享限制。插件声明的 `admin` 字段不影响权限。管理员身份按核心 `admins` 中的稳定用户 ID 校验。普通命令不得直接操作数据库或通过私有核心函数实现新分支。

`/task` 支持描述直接创建，以及 `list/show/update/pause/resume/cancel`。定时任务的 update 接受自然语言；其他来源的 update 接受该来源 Schema 对应的 JSON payload。`/task discard` 放弃当前会话中该用户待补充的请求。需要补问时暂不创建任务，后续补充仍保留原有强制创建语义。

只有当前真实文本输入会触发指令。历史、引用、图片解析或音频转写里的斜杠文本不会再次执行。所有命令输入、固定回复、模型回复和附带媒体正常保存，未来任务输出同样进入上下文；纯插件动作的上下文处理由插件负责。

命令只能位于消息开头，或紧跟 @ 机器人、当前人设触发词后，允许空白及中英文标点分隔，不能夹入普通正文。配置的触发前缀沿用仅消息开头生效的规则。NapCat 在移除真实 @ 消息段时记录 `bot_mention_offsets`，核心据此精确判断命令是否跟在 @ 后。普通句子、引号、Markdown 引用、代码或网址中的命令不触发强制执行；完整原文保留在历史与审计，`command.extract` 记录提取结果。

## 管理页、配置与追踪

独立「任务管理」页面展示所有来源工具的计划任务，并按声明能力提供管理按钮；非定时任务无需伪造时间字段。管理 API 位于 `/api/v1/tasks`，请求更新需携带稳定 `operation_id` 和当前 `expected_version`，旧版本冲突返回 409。HTTP 管理页沿用本地管理员边界，不接受请求体自行声明身份；聊天和命令入口只允许创建者及配置的管理员管理。

`tasks` 配置包含 `timezone`、`poll_s`、`random_min_s`、`random_max_s` 和 `max_active`，均可在任务管理页设置。管理员 ID 在核心配置中设置，使用身份服务的稳定用户键，例如 `napcatqq:123456`，绑定账号时沿用其统一用户键。

核心按实际 delivered 回执记录 `last_bot_output`，包括纯图片或音频以及部分投递成功的回合，供冷场间隔与发言后观察使用；概率接话的历史评分同样读取这些机器人消息。计划执行不伪装成新的用户输入，也不消耗自主主动回复的每日次数。任务状态 completed 表示计划点已处理结束，是否成功需查看每次执行及动作回执。

主回复动作可跳转原始回合 trace；插件动作的请求、参数、尝试、结果、依赖跳过和来源控制回执记录在任务执行详情及审计中。任务与普通回复允许同会话并行，任务回合不会伪装成新的用户输入；文本与媒体按实际回执记入历史。插件自己在核心投递结束后开启的后台工作，应通过自己的任务来源登记和回报，不能把文本发送回执当成后台媒体或其他动作的成功证明。

## 核心统一回复协议

旧能力 `expression:reply_json` 已移除。使用 `ctx.capability('core:reply')()`，无需声明 NapCatQQ 依赖。注册函数获取本代协议实例，按回合提交字段。示例中的两个 Hook 也要写入 manifest 的 attach。

```python
def register(ctx):
    protocol = ctx.capability('core:reply')()

    @ctx.hook('prompt.compile', 'transform', phase='post', priority=9000)
    async def prepare(packet, frame):
        protocol.request_field(frame.turn_id, 'mood', '情绪词，无则空串', example='')
        return packet

    @ctx.hook('llm.invoke', 'transform', phase='post', priority=10)
    async def extract(response, frame):
        result = protocol.result(frame.turn_id) or {}
        mood = result.get('mood', '')
        # 插件可按 turn_id 暂存 mood，正文校验及送达后再执行动作。
        return response
```

字段名必须唯一，reply 为核心保留。example 的类型决定顶层字段校验，省略时为字符串。可用 default 指定缺失值的安全默认值，以 validator 提供同步校验（仅 True 通过）。未指定默认值时忽略缺失字段。嵌套对象和业务权限由插件继续校验。未注册或类型错误的字段不参与动作。核心在所有提示词后置 Hook 结束后统一生成协议，在输出后置 Hook 之前解析。工具轮次仍走工具协议。没有扩展字段时保留纯文本。移除插件自行包装、解析和重复格式提醒。

命令通过 command 注册，/help 可列出授权目录。自然语言操作使用 tool，计划动作使用 action。tasks 的 catalog 操作按需查询会话和动作。发送适配器通过 ctx.state['reply_members'] 解析当前回合的 U 编号，不要从昵称或用户正文解析真实身份。
