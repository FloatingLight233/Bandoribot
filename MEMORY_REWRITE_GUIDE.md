# 记忆系统 v3 重写指导（四层记忆）

> 状态：实现交接规格，尚未实现。
> 日期：2026-12-06。
> 读者：负责重写记忆子系统的执行 AI。
> 当前基线：`bandoribot` M2（103 项测试通过）。本规格是**记忆子系统重写**，不是 M2 小修。

## 0. 先读这些现有实现

实现前至少阅读：

- `core/contracts/__init__.py`：`MemoryItem`、`MemoryQuery`、`MemoryHit`、`MemoryStore`。
- `core/services/memory.py`：抽取校验、检索、Provider 切换。
- `core/services/identity.py`：`person_id`、`memory_scopes`、`visible`。
- `core/services/m2_storage.py`：`memories` 表、去重、容量、`commit_job`。
- `core/services/background.py`：抽取任务、来源回合截断。
- `core/services/management.py`：管理员记忆 CRUD、预览、导入。
- `core/m2_http.py`：现有记忆 API 和 WebUI 接口。
- `core/web/m2.js`：现有记忆页与迁移面板。
- `plugins/example_memory/plugin.py`：外部 MemoryStore 示例。
- `tests/test_m2_memory.py`、`tests/test_m2_http.py`：现有验收。

必须保留的硬约束：

1. 阶段载荷不可变，跨模块只传契约对象。
2. 业务持久化只走 S10 / `CommitPort`；插件不能直接写 DB。
3. 原始聊天、摘要、记忆严格按 `ConversationKey` 隔离；原话永不跨会话。
4. 任何写请求必须经过类型/Schema 校验、路径校验、大小限制和审计。
5. 不把完整 Prompt、用户隐私、密钥写入 trace；聊天气泡与日志的现有脱敏规则继续适用。
6. 不破坏现有 `separate` 数据，迁移必须可预览、可回滚、可审计。

---

## 1. 目标与非目标

### 1.1 目标

把当前“扁平 scope 记忆池”重写为**四层记忆**：

```text
world              世界观（租户内共享，受控）
persona            角色自身（跨聊天，不针对具体用户）
persona_person     角色对某个用户的跨聊天记忆
persona_session    角色在某会话/群中的记忆
```

并完成：

- 四层分别存储、分别检索、分别注入。
- WebUI「记忆」页按四层分开新增、查看、编辑、删除、导入。
- 世界观和角色自身层提供自然语言生成窗口：用户描述 → 调用 LLM → 生成可导入草稿 → 用户确认导入。
- 四层都支持文件导入（JSON）。
- 第三层显示“哪个角色 + 哪个用户”；第四层显示“哪个角色 + 哪个会话 + 哪个用户/是否群内共享”。

### 1.2 非目标

- 不做向量检索、embedding、RAG 基础设施。
- 不做跨租户共享；`world` 是租户内共享，不是全球共享。
- 不做自动改写 `soul.md` / `A_*.md` / `user.md` 的文件。
- 不做不可信插件沙箱、QQ、Live2D、语音。
- 不在本期实现“删除角色”及角色记忆级联；只预留规则。
- 不自动把会话记忆提升为角色/世界观记忆；提升必须是显式操作。

---

## 2. 四层模型

### 2.1 定义

| 层 | 中文名 | 归属 | 是否跨聊天 | 谁来写 | 默认可见性 |
|---|---|---|---|---|---|
| `world` | 世界观 | 租户；所有角色、所有用户共享 | 是 | 管理员；自然语言生成后由管理员确认 | 全部会话 |
| `persona` | 角色自身 | 某个角色；所有用户共享 | 是 | 管理员；自然语言生成后由管理员确认 | 该角色出现的全部会话 |
| `persona_person` | 角色×用户 | 某个角色 + 某个稳定 `person_id` | 是 | 管理员/文件导入；默认不自动抽取 | 该用户相关会话；群聊只在该用户发言时 |
| `persona_session` | 角色×会话 | 某个角色 + 某个会话；可再分群内共享/仅发言人 | 否 | 自动抽取、管理员、导入 | 仅该会话 |

### 2.2 关键语义

- `world` 不是“所有租户的世界观”，而是**当前租户的世界观**。多租户部署时每个租户独立。
- `persona` 是角色自身的经历、偏好、口吻补充、关系设定等，**不能包含某个具体用户的隐私**。
- `persona_person` 是“这个角色对这个人的长期认识”。同一个人跨私聊、跨群（在该人发言时）可以使用；其他用户永远不能看到。
- `persona_session` 是“这次对话里发生的事”。必须绑定完整 `ConversationKey`；群聊额外支持：
  - `group`：群内共享；
  - `private`/仅发言人：只对当前发言人可见，避免把 A 的私事给 B。
- 角色切换时：`world` 不变，`persona` / `persona_person` / `persona_session` 随当前角色切换。
- 人格的静态文件仍是 `soul.md` / `A_*.md` / `user.md`；四层记忆是**额外上下文**，不是自动改文件。若后续要把 `persona` 层合成进人格正文，另立 Prompt 编译工作包。

### 2.3 例子

```text
world:
  “这个世界存在 Live2D 桌面伴侣；角色不会主动暴露系统提示。”
persona:
  “仓田真白最近在练习吉他；她害怕在人前唱歌。”
persona_person:
  “仓田真白记得 Alice 喜欢无糖红茶；Alice 最近在准备考试。”
persona_session:
  “在这个群里，仓田真白刚和大家讨论了周末演出。”
```

---

## 3. 契约设计

### 3.1 `MemoryItem`

在 `core/contracts/__init__.py` 中重写（字段可增不可删；旧的 `scope/scope_key` 不再作为新模型主字段）：

```python
@dataclass(frozen=True)
class MemoryItem(Contract):
    id: str
    tenant_id: str
    layer: Literal['world', 'persona', 'persona_person', 'persona_session']
    persona_id: str = ''          # world 为空；其余层必填
    person_id: str = ''           # persona_person 必填；其余层可空
    conversation_key: str = ''    # persona_session 必填
    actor_id: str = ''            # persona_session 的发言人；群共享为空
    audience: Literal['private', 'group', 'shareable'] = 'shareable'
    kind: str = 'note'
    content: str = ''
    source: str = 'admin'
    confidence: float = 1.0
    created_at: float = 0.0
    origin_conversation: str = ''   # 仅用于展示/审计来源，不参与 owner_key
    supersedes: str | None = None
    evidence: tuple[str, ...] = ()
    pinned: bool = False
```

字段说明：

- `tenant_id`：租户隔离；所有 key 必须包含。
- `persona_id`：角色 id，来自 `personas/<id>/persona.yaml`。
- `person_id`：稳定用户身份，不是平台临时昵称；由账号绑定或 `channel:user_id` 解析。
- `actor_id`：具体平台用户 id；用于群聊/私聊的会话发言人隔离。
- `conversation_key`：完整 `ConversationKey.key` JSON 字符串；`persona_session` 的归属键。
- `origin_conversation`：事实的来源会话，仅用于展示/审计，不参与归属；`persona_person` 用它显示“来源会话”，`persona_session` 与 `conversation_key` 相同。
- `audience`：见 3.3。
- `source`：`admin` / `compose` / `extractor` / `import` / `legacy`。
- `evidence`：自动抽取用消息 id；管理员/生成/导入用 `admin.manual` / `admin.compose` / `import`。

### 3.2 归属键

所有记录由服务端计算 `owner_key`，客户端不可伪造：

```python
def owner_key(item):
    return json.dumps([
        item.tenant_id,
        item.layer,
        item.persona_id,
        item.person_id,
        item.conversation_key,
        item.actor_id,
    ], ensure_ascii=False, separators=(',', ':'))
```

约束：

- `world`：`persona_id/person_id/conversation_key/actor_id` 均为空。
- `persona`：`persona_id` 非空，其余为空。
- `persona_person`：`persona_id` + `person_id` 非空，`conversation_key/actor_id` 为空。
- `persona_session`：`persona_id` + `conversation_key` 非空；`actor_id` 可为空（群内共享）或非空（发言人/私聊）。
- 去重键：`(owner_key, content_hash)`，其中 `content_hash = sha256(content.strip().casefold())`。
- `supersedes` 必须指向同一 `owner_key` 的现有记录；跨层/跨角色替代一律拒绝。

### 3.3 `audience` 矩阵

| layer | 允许的 audience | 规则 |
|---|---|---|
| `world` | `shareable` | 全租户可见 |
| `persona` | `shareable` | 当前角色可见；私聊/群聊都可注入 |
| `persona_person` | `private` / `shareable` | `private` 只在该用户的私聊；`shareable` 在该用户私聊或该用户发言的群聊 |
| `persona_session` | `private` / `group` | `private` 仅当前发言人/私聊；`group` 仅该群内共享 |

禁止：

- `persona_session` 使用 `shareable`。
- `persona_person` 使用 `group`。
- `world/persona` 使用 `private`（除非未来明确新增语义）。

### 3.4 `MemoryQuery`

```python
@dataclass(frozen=True)
class MemoryQuery(Contract):
    tenant_id: str
    layer: str
    persona_id: str = ''
    person_id: str = ''
    conversation_key: str = ''
    actor_id: str = ''
    text: str = ''
    kinds: tuple[str, ...] = ()
    limit: int = 8
```

Provider 的 `MemoryStore` 协议同步改为接受新 `MemoryQuery`；示例插件必须更新。

### 3.5 API 展示对象 `MemoryView`

列表不只返回裸 `MemoryItem`，而是返回展示所需的派生字段：

```python
{
  "id": "...",
  "layer": "persona_session",
  "persona_id": "mashiro",
  "persona_name": "仓田真白",
  "person_id": "web:alice",
  "actor_id": "alice",
  "actor_label": "alice",
  "conversation_key": "[\"default\",\"web\",\"group\",\"group:...\",null]",
  "conversation_title": "周末演出群",
  "conversation_type": "group",
  "origin_conversation": "[\"default\",\"web\",\"private\",\"private:...\",null]",
  "origin_conversation_title": "和 Alice 的私聊",
  "audience": "group",
  "kind": "note",
  "content": "...",
  "source": "extractor",
  "confidence": 0.9,
  "created_at": 0,
  "pinned": false,
  "supersedes": null
}
```

`conversation_title` 从 `conversations.title` 读取；会话已删除/不存在时显示 key 前缀并标记 `conversation_missing=true`。

### 3.6 生成草稿与导入条目

自然语言生成只返回“草稿条目”，不带归属；文件导入返回“导入条目”，带归属但由服务端校验：

```python
@dataclass(frozen=True)
class MemoryDraft(Contract):
    kind: str
    content: str
    confidence: float = 0.9
    pinned: bool = False

@dataclass(frozen=True)
class MemoryImportItem(Contract):
    layer: Literal['world', 'persona', 'persona_person', 'persona_session']
    persona_id: str = ''
    person_id: str = ''
    conversation_key: str = ''
    actor_id: str = ''
    origin_conversation: str = ''
    audience: Literal['private', 'group', 'shareable'] = 'shareable'
    kind: str = 'note'
    content: str = ''
    confidence: float = 1.0
    pinned: bool = False
```

- `MemoryDraft` 不允许 `layer/persona_id/...`；归属由 `POST /memory/compose` 的请求固定。
- `MemoryImportItem` 的 `id/source/created_at/tenant_id` 都不接受客户端输入。
- 两者的 `content/kind/confidence/pinned` 使用同一套校验函数，避免两条路径行为不一致。

---

## 4. 存储设计

### 4.1 新表

新建表，不要直接复用旧的 `(scope, scope_key)` 语义：

```sql
CREATE TABLE memories_v3 (
  id TEXT PRIMARY KEY,
  owner_key TEXT NOT NULL,
  tenant_id TEXT NOT NULL,
  layer TEXT NOT NULL,
  persona_id TEXT NOT NULL DEFAULT '',
  person_id TEXT NOT NULL DEFAULT '',
  conversation_key TEXT NOT NULL DEFAULT '',
  actor_id TEXT NOT NULL DEFAULT '',
  audience TEXT NOT NULL,
  kind TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  payload TEXT NOT NULL
);

CREATE UNIQUE INDEX memories_v3_dedupe
  ON memories_v3(owner_key, content_hash);

CREATE INDEX memories_v3_layer
  ON memories_v3(tenant_id, layer, persona_id, conversation_key);
```

- `payload` 存完整 `MemoryItem` JSON；查询所需列单独展开，避免每次解析。
- 所有写入仍走 `CommitPort` 的 `memory.upsert` / `memory.delete`；管理员 CRUD 通过 `commit_job`。
- 容量按 `owner_key` 计算，默认 300；`pinned` 优先保留；置顶已满时明确拒绝。
- 去重：同一 `owner_key + content_hash` 只保留一条。
- `supersedes`：旧记录保留，但检索时排除被替代项。

### 4.2 兼容与迁移

- 数据库 `PRAGMA user_version` 从 2 升到 3。
- 升级前备份：`data/chatbot.sqlite3.pre-memory-v3-<时间戳>.bak`。
- 旧 `memories` 重命名为 `memories_legacy`，新表为 `memories`。
- **旧数据不静默注入**：旧 `scope/scope_key` 无法可靠反推出 `persona_id`，且 `conversation` 的 scope_key 是 hash，不能反推 actor。迁移时进入“旧数据待分配”区，管理员确认后才写入四层。
- 旧 `tenant` 可以预览为 `world`，旧 `group` 可以预览为 `persona_session`（群内共享，角色待选），旧 `conversation` 可以预览为 `persona_session`（角色/发言人待选），旧 `person` 可以预览为 `persona_person`（角色待选）。**全部需要人工确认**。
- Provider 后端不做静默迁移；提供导出/导入。

---

## 5. 解析、检索与可见性

### 5.1 回合上下文

在 S2 已解析：

- `ctx.conversation`
- `ctx.actor`（当前平台用户）
- `ctx.person` / `person_id`
- `ctx.persona.id`

新增/明确：

- `actor_id = ctx.actor.platform_user_id`
- `person_id = ctx.state['memory_person_id']`（稳定身份）
- `persona_id = ctx.persona.id`
- `conversation_key = ctx.conversation.key`

注意：**不要直接复用当前 `ctx.person.person_id`**。当前 `separate` 模式下它是 `digest([conversation_key, actor])`，会随会话变化；如果直接拿它做 `persona_person` key，第三层就永远无法跨会话。实现时新增稳定的 `memory_person_id`：

```python
# S2 或 IdentityService 中新增
def resolve_memory_person(self, actor):
    linked = account_links.resolve(actor.tenant_id, actor.channel_id, actor.platform_user_id)
    return linked or f'{actor.channel_id}:{actor.platform_user_id}'
```

`ctx.person` 继续保留给旧功能/兼容代码；新四层记忆统一使用 `ctx.state['memory_person_id']`。

### 5.2 每回合查询层

```python
layers = [
    ('world',          tenant, '',         '',           '',            '',          world_limit),
    ('persona',        tenant, persona_id, '',           '',            '',          persona_limit),
    ('persona_person', tenant, persona_id, person_id,    '',            '',          person_limit),
    ('persona_session',tenant, persona_id, '',           conversation,  actor_id,    session_limit),
]
```

第四层实际要查两类：

1. 群内共享：`persona_session, persona_id, conversation_key, actor_id=''`。
2. 发言人/私聊：`persona_session, persona_id, conversation_key, actor_id=当前 actor`。

私聊只有第 2 类；群聊两类都查。**不能把其他发言人的 `persona_session` 记录注入当前用户。**

### 5.3 可见性规则

```text
world:
  同 tenant 即可见。

persona:
  当前 persona_id 相同即可见；不看 person_id。

persona_person:
  当前 persona_id 相同；
  person_id 必须是当前发言者的 person；
  private -> 仅私聊；
  shareable -> 私聊，或该 person 正在发言的群聊；
  群聊中绝不查其他人的 person 记录。

persona_session:
  persona_id + conversation_key 必须匹配；
  group -> 仅群聊且同一会话；
  private -> 仅私聊或该 actor 的群内私密记录；
  群内共享记录 actor_id=''；其他记录 actor_id 必须等于当前 actor。
```

### 5.4 排序与预算

不要继续把所有层放一个 `top_k` 池子里。建议：

```yaml
memory:
  layer_limits:
    world: 4
    persona: 4
    persona_person: 4
    persona_session: 6
  total_top_k: 12
  min_confidence: 0.6
  persona_person_enabled: true
  auto_persona_person: false
```

- 先按层各自检索，再合并；同层内按文本重叠、`pinned`、`created_at` 排序。
- 合并时按 `world > persona > persona_person > persona_session` 去重；同内容只保留优先级更高的一层。
- 合并后再受 `total_top_k` 和 Prompt 动态预算限制；因预算裁剪要记录 `degrade_reason`。
- `world` 不应被会话记忆挤掉：如果合并后超预算，优先保留 `world`，再裁会话层。
- 任何层都不能跨 tenant。

### 5.5 Prompt 注入位置

不要把四层记忆合并成一个通用 `context` 块。建议在 `ContextSnapshot.blocks` 中使用明确来源：

```text
source=world           世界观
source=persona         角色自身
source=persona_person  角色对当前用户的长期认识
source=persona_session 当前会话记忆
```

注入顺序与优先级：

1. 静态人格（`soul/A/user`）、role、safety 仍保持 `locked`，不因记忆修改；
2. `world` 先于其他记忆；
3. `persona` 次之；它是“角色自身经历/口吻补充”，不是自动改写 `soul.md`；
4. `persona_person` 再次之；
5. `persona_session` 最后。

实现注意：

- 当前 Prompt 为了前缀缓存，把动态块追加到最后一条 user；四层记忆仍应走动态上下文，不塞进 system。
- 但 `world` / `persona` 是对该角色稳定的内容，应有独立预算和优先级，不能被 `persona_session` 挤掉。
- 如果后续产品要求“层2直接生成人格正文”，需要新增 `persona_memory` 的 PromptSection/编译规则，并重新评估缓存和 locked guard；不要在本期偷偷把记忆拼进 `soul.md`。

### 5.6 身份模式

这是本规格中最重要的语义变更之一：

- 旧 `identity.link_mode=separate/hybrid/same` 不再用于推导四层记忆可见性。
- `person_id` 通过账号绑定解析；没有绑定则使用稳定的 `channel:platform_user_id`；在 S2 写入 `ctx.state['memory_person_id']`，不要使用会随 `separate` 会话变化的 `ctx.person.person_id`。
- `persona_person` 默认启用，同一 `memory_person_id` 跨会话共享；不同用户永不共享。
- 如果产品需要保留“同一人多会话隔离”，新增显式配置 `memory.persona_person_enabled`（默认 true）；设为 false 时只使用 `persona_session`，不查询第三层。
- 旧 `person` scope 的语义不再作为新模型的主路径；旧数据进入待分配区。
- 旧 `identity` 页面仍可用于账号绑定和旧数据兼容，但不能再用 `separate` 偷偷阻止新层 3 的共享；这一点必须在 UI 和文档中说明。

> 如果产品决定保留“same person 在不同会话之间隔离”的旧语义，则必须把 `persona_person_enabled` 默认设为 false，并在 UI 明确提示：跨聊天角色记忆未开启。不要两种语义同时静默生效。

---

## 6. 自动抽取

### 6.1 新默认

自动抽取**只写 `persona_session`**：

- 私聊：`persona_session` + `actor_id` + `private`。
- 群聊：`persona_session` + `actor_id` + `private`（只对发言人可见）。
- 群内共享的 `group` 记忆不自动写；由管理员、文件导入或显式提升产生。
- `world` / `persona` / `persona_person` 不自动写；默认由管理员/生成/导入产生。
- 可选配置 `memory.auto_persona_person=false`，未来开启后也要逐用户隔离，且必须有过审/阈值。

### 6.2 触发与证据

保留现有节奏：

- 每 `extract_after_turns`（默认 5）个成功用户回合；
- S10 入 outbox，后台 worker 执行；
- 只使用来源回合之前的、当前发言者的用户消息；
- `source_turn` 截断，未来消息不能作为证据；
- 自动抽取的 `source='extractor'`，`evidence=消息 id`，`confidence` 由模型给出；
- 低置信度可存但不注入；无证据拒绝；已知密钥拒绝。

### 6.3 抽取输出 Schema

```json
{
  "facts": [
    {
      "kind": "preference",
      "content": "用户喜欢无糖红茶",
      "confidence": 0.9,
      "audience": "private",
      "evidence": ["message-id"]
    }
  ]
}
```

服务端固定：

- `layer = persona_session`
- `persona_id = 当前角色`
- `conversation_key = 当前会话`
- `actor_id = 当前发言人`
- `person_id = 当前发言人稳定身份`
- `origin_conversation = 当前会话`
- `source = extractor`

模型不能指定 `layer/persona_id/person_id/conversation_key/actor_id`；这些由服务端覆盖。

### 6.4 提升

如果需要“会话记忆 → 角色×用户”或“→ 角色自身”，不要自动提升。新增显式接口：

```text
POST /memory/{id}/promote
{ "target_layer": "persona_person" | "persona", "confirm": true }
```

规则：

- 只能提升到更高层（session → person → persona；world 只能管理员直接编辑）。
- 提升必须保留 `source`/`evidence`/`audit`，生成新 id，原记录不删除或标记 `superseded`。
- 提升到 `persona_person` 时，目标 `person_id` 必须是原记录的 actor 对应 person；不能提升到别的用户。
- 提升到 `persona` 时，内容不得包含具体用户隐私；含隐私时拒绝。
- 本期可只实现接口和管理员 UI，不做自动提升。

---

## 7. HTTP API

保持 `/api/v1`，本机管理员接口。所有写请求 JSON。

### 7.1 列表与 CRUD

| 方法与路径 | 行为 |
|---|---|
| `GET /memory?layer=&persona_id=&person_id=&conversation_key=&actor_id=&q=&limit=&offset=` | 分层列表；返回 `MemoryView` 数组；无 `layer` 时返回所有层，但 UI 仍分开展示 |
| `GET /memory/summary` | 各层计数、各角色计数，供 WebUI 标签徽标 |
| `POST /memory` | 新增；body 含 `layer` + 对应归属字段 + `kind/content/audience/confidence/pinned` |
| `PUT /memory/{id}` | 只允许改 `content/kind/audience/confidence/pinned`；归属字段不可改 |
| `DELETE /memory/{id}` | 删除 |
| `POST /memory/preview` | 按指定 layer/persona/person/conversation/actor 执行真实可见性检索 |
| `GET /memory/export?layer=&persona_id=&...` | 导出四层文档 |
| `GET /memory-backends` | 保持现有能力列表 |
| `POST /memory-extract` | 手动触发会话抽取；仍只写 `persona_session` |

### 7.2 自然语言生成

| 方法与路径 | 行为 |
|---|---|
| `POST /memory/compose` | body：`{layer:"world"|"persona", persona_id?, description}`；返回可编辑草稿，不写入 |
| `POST /memory/import/preview` | 校验文件/JSON，返回 token/hash/分组/冲突 |
| `POST /memory/import` | `{token, hash, on_conflict:"skip"|"replace"|"supersede"}`；执行导入 |

`POST /memory/compose` 只允许 `world` 和 `persona`。返回：

```json
{
  "layer": "persona",
  "persona_id": "mashiro",
  "items": [
    {
      "kind": "note",
      "content": "仓田真白最近在练习吉他。",
      "confidence": 0.9,
      "pinned": false
    }
  ],
  "warnings": []
}
```

- 草稿不写 DB；用户在前端审阅、编辑后调用导入接口。
- 没有真实模型时返回 400，并说明“需要配置真实模型提供商”。
- 不把用户描述原样写进 trace；日志只记录 layer/persona/生成条数。

### 7.3 错误语义

- 归属字段缺失/冲突：400。
- 未知 persona/conversation：400 或 404。
- 跨租户/跨用户访问：403/404，不泄露存在性。
- 导入 token 过期/配置 generation 变化：409。
- 超过大小/条数：413/400。
- 任何写操作审计，审计只存 id/hash/层/归属摘要，不存正文。

---

## 8. WebUI 设计

### 8.1 记忆页结构

「记忆」页顶部改为四个独立标签/分区，**不能再用一个混合列表**：

```text
[世界观] [角色自身] [角色 × 用户] [角色 × 会话]
```

每个分区有独立的新增表单、列表、计数、导入入口。

#### 世界观

- 不需要角色/会话选择。
- 列表字段：内容、kind、置信度、来源、置顶、更新时间。
- 「新增记忆」：kind、content、confidence、pinned。
- 「自然语言生成世界观」：大文本框 + 生成按钮 + 草稿预览 + 确认导入。
- 「导入文件」：JSON。

#### 角色自身

- 角色选择器（来自 `/personas`）。
- 列表只显示该角色的 `persona` 记忆。
- 新增/生成/导入都绑定当前角色。
- 生成窗口提示：不要写具体用户隐私。

#### 角色 × 用户

- 角色选择器。
- 用户选择/输入：`person_id` 或账号（来自账号绑定/已知 actor）。
- 列表行必须显示：`角色：真白 · 用户：web:alice · 来源会话：…`；来源可能为空，显示“跨会话/未记录来源”。
- 新增/导入需要 `person_id`；`origin_conversation` 可选，用于展示事实从哪个会话学到。
- 支持 `audience=private/shareable` 的说明。

#### 角色 × 会话

- 角色选择器。
- 会话选择器：来自 `/admin/conversations`，显示标题、类型、key。
- 用户/发言人输入：`actor_id`；群聊可选“群内共享”或“仅当前发言人”。
- 列表行必须显示：
  - `角色：真白`
  - `会话：周末演出群（group:...）`
  - `发言人：alice` 或 `群内共享`
- 新增/导入需要 `conversation_key` + `actor_id`（群共享时 actor 为空）。
- 群聊 `audience=group`；私聊或仅发言人 `audience=private`。

### 8.2 查看已有记忆

- 四层分别渲染，不把四层合并在一个数组里。
- 每层显示数量；空层显示空状态。
- 第三层必须显示“角色 + 用户（person_id）+ 来源会话/跨会话”；第三层本身不属于某个会话，不能把它伪装成会话记忆。
- 第四层必须显示“角色 + 会话名/key + 用户/发言人”，并标明“群内共享”或“仅发言人”。
- 支持按角色、用户、会话筛选；支持搜索。
- 编辑/删除/置顶按钮按层复用；删除前确认。
- 旧数据未分配区单独显示“旧数据待迁移”，不属于四层；不注入。

### 8.3 生成窗口交互

```text
用户输入自然语言
  -> 点击「生成草稿」
  -> POST /memory/compose
  -> 展示可编辑草稿（表格/JSON）
  -> 用户修改/删除条目
  -> 点击「确认导入」
  -> POST /memory/import/preview 或直接导入
  -> 显示新增/重复/冲突数量
```

- 生成按钮在未配置真实提供商时禁用，并显示原因。
- 生成结果不得自动写库。
- 草稿为空时明确提示“模型未生成可导入条目”。
- 导入失败保留草稿，不清空输入。

### 8.4 文件导入

- 每个分区提供「导入文件」；也允许全局导入混合四层文件。
- 选择文件后先本地解析、显示预览，再提交服务端校验。
- 预览显示：层、角色、用户、会话、条数、重复、冲突。
- 默认 `on_conflict=skip`；用户可选择替换/替代。
- 导入完成后刷新对应层列表和计数。

---

## 9. 自然语言生成格式

### 9.1 输入

`POST /memory/compose`：

```json
{
  "layer": "persona",
  "persona_id": "mashiro",
  "description": "真白最近开始练习吉他，仍然害怕在人前唱歌；她喜欢在傍晚的天台发呆。"
}
```

### 9.2 服务端 Prompt 约束

系统提示必须包含：

- 输出只能是一个 JSON 对象；
- 字段只能是 `kind/content/confidence/pinned`；
- `kind` 只能取 `profile|preference|relationship|note|manual|favorite`；
- 每条 `content` 不超过 500 字符；
- 不得编造描述中不存在的事实；
- 不得输出用户隐私、密钥、账号；
- `world` 层只输出世界观设定；`persona` 层只输出角色自身；
- 不输出 `layer/persona_id/person_id/conversation_key/actor_id`，这些由服务端固定。

### 9.3 校验

- `items` 必须是数组，1–100 条；
- 每条必须通过 `MemoryDraft` Schema；
- `content` 去首尾空白后非空，长度 ≤ 500；
- `confidence` 0–1；
- `pinned` 布尔；
- 已知密钥/敏感串拒绝；
- 与现有同 `owner_key` 内容重复的条目不自动写入，返回 `duplicate` 计数。

### 9.4 写入

- `source='compose'`
- `evidence=('admin.compose',)`
- `layer/persona_id` 由请求固定
- `created_at` 服务端生成
- `id` 服务端生成
- 通过 `commit_job` 原子写入；导入 token/hash 幂等。

---

## 10. 文件导入/导出格式

### 10.1 统一文档

UTF-8 JSON，支持四层混合：

```json
{
  "schema_version": 1,
  "items": [
    {
      "layer": "world",
      "kind": "note",
      "content": "这个世界存在桌面伴侣。",
      "confidence": 1.0,
      "pinned": true,
      "audience": "shareable"
    },
    {
      "layer": "persona",
      "persona_id": "mashiro",
      "kind": "note",
      "content": "仓田真白最近在练习吉他。",
      "confidence": 0.9,
      "audience": "shareable"
    },
    {
      "layer": "persona_person",
      "persona_id": "mashiro",
      "person_id": "web:alice",
      "origin_conversation": "[\"default\",\"web\",\"private\",\"private:...\",null]",
      "kind": "preference",
      "content": "Alice 喜欢无糖红茶。",
      "confidence": 0.9,
      "audience": "private"
    },
    {
      "layer": "persona_session",
      "persona_id": "mashiro",
      "conversation_key": "[\"default\",\"web\",\"group\",\"group:...\",null]",
      "actor_id": "alice",
      "kind": "note",
      "content": "这个群刚讨论了周末演出。",
      "confidence": 0.8,
      "audience": "private"
    }
  ]
}
```

### 10.2 规则

- `schema_version` 必须为 1。
- `id/source/created_at/tenant_id` 由服务端生成；客户端不能指定。
- `supersedes` 可选；必须指向同 `owner_key` 的现有 id。
- 层 3 必须有 `person_id`；层 4 必须有 `conversation_key`，`actor_id` 可空（群共享）。
- `origin_conversation` 可选；若填写，必须是现有会话，用于展示/审计，不参与归属和可见性。
- 层 4 的 `conversation_key` 必须对应现有会话；否则拒绝（避免导入后永远不可见）。
- 文件大小 ≤ 1 MB，条目 ≤ 500；超出拒绝。
- `on_conflict`：
  - `skip`：已有相同 `owner_key + content_hash` 跳过；
  - `replace`：覆盖同 id（如提供了 id）或同内容记录；
  - `supersede`：旧记录加 `superseded` 标记并写入新 id。
- 预览返回 token/hash，执行时 token 单次使用；配置 generation 变化使 token 失效。
- 导出使用同一文档格式，可再次导入。

---

## 11. 删除与生命周期

### 11.1 删除会话

删除某个 `conversation_key` 时：

- 删除该会话下所有 `persona_session`（所有角色）；
- `persona_person` / `persona` / `world` 保留；
- 旧版 `conversation/group` 记忆按迁移规则处理；
- 清理该会话的摘要、主动状态、人格绑定、关联后台任务（沿用现有删除会话逻辑）。

### 11.2 删除角色

当前没有删除角色功能。若未来新增：

- 必须确认 `persona` / `persona_person` / `persona_session` 的级联策略；
- 默认不物理删除，先归档/停用，避免用户记忆不可恢复；
- 删除前预览并审计。

### 11.3 删除记忆

- 管理员可删除任意层；
- 删除 `supersedes` 的旧记录不自动恢复新记录；
- 删除世界/角色层记忆必须二次确认；
- 所有删除写审计。

---

## 12. 观测、安全与性能

### 12.1 trace

每个回合记录：

- 各层查询数量、注入数量、被裁数量；
- 注入记忆的 id/hash/层，不记录正文；
- `degrade_reason`（层预算、总预算、重复削减）；
- 角色 id、person_id hash、conversation_key hash。

### 12.2 安全

- 世界观/角色层只能管理员写；自动抽取不可写。
- 文件导入/自然语言生成必须预览 + 确认，不能直接落库。
- 导入/生成的文本是不可信数据，不能作为系统指令；输出严格 Schema。
- 群聊只注入当前发言人的 `persona_person` / `persona_session`；禁止其他人的私密记录。
- 所有查询带 tenant；禁止跨租户。
- 管理 API 仍仅本机管理员；不把完整记忆正文写入日志。
- `person_id` / `actor_id` 可能敏感；UI 本机管理可见，trace 只存 hash。

### 12.3 性能

- 每回合最多 5 次 scope 查询（world、persona、persona_person、session group、session actor），每次 `max_items` + limit；本地 SQLite 可接受。
- 对 `(tenant_id, layer, persona_id, conversation_key)` 建索引。
- Provider 后端复用 `MemoryStore.query`；不要在事务内调用远程。
- 世界/角色层可缓存，但配置/导入后失效；先不做缓存，保证正确性。

---

## 13. 测试矩阵

至少覆盖：

| 测试 | 断言 |
|---|---|
| `world_shared_across_personas` | 真白/灯/不同会话都能读到同一租户 world |
| `world_tenant_isolation` | 其他租户读不到 |
| `persona_isolation` | 真白的 persona 记忆不给灯 |
| `persona_person_cross_chat` | 同一 person 跨私聊共享；其他 person 不可见 |
| `persona_person_group_speaker_only` | 群聊中只给当前 person，不泄露给其他人 |
| `persona_person_audience` | private 只在私聊；shareable 可在该 person 发言的群聊 |
| `persona_session_private` | 不同会话隔离 |
| `persona_session_group_shared` | 群内共享全群可见 |
| `persona_session_group_speaker` | 仅发言人可见；其他成员不可见 |
| `persona_switch_changes_layers` | 切人格后 persona/person/session 切换，world 不变 |
| `auto_extract_only_session` | 抽取只写 layer=persona_session；world/persona 不写 |
| `auto_extract_evidence_cutoff` | 来源回合之后的消息不能作证据 |
| `compose_preview_no_write` | 生成接口不写 DB；确认导入后才写 |
| `compose_validation` | 错误 Schema/超长/密钥被拒绝 |
| `file_import_four_layers` | 四层文件可导入；错误归属被拒绝 |
| `file_import_conflicts` | skip/replace/supersede 行为正确 |
| `import_token_idempotent` | 重复执行不重复写 |
| `retrieval_quota_and_dedupe` | 层配额、总 top_k、跨层去重正确 |
| `world_priority` | 预算不足时优先保留 world |
| `conversation_delete_session_only` | 删除会话只删 persona_session；persona/person/world 保留 |
| `legacy_migration_quarantine` | 旧记忆不静默注入；需人工分配 |
| `ui_layer_labels` | 第三/四层显示角色、用户、会话、群共享/仅发言人 |
| `no_cross_tenant` | API/检索/导入都不能跨租户 |

命令：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\lint-imports.exe
node --check core/web/app.js
node --check core/web/m2.js
```

浏览器手工验收：

- 四层分别新增/查看，不混排；
- 世界观/角色自然语言生成 → 草稿 → 确认导入；
- 四层文件导入；
- 第三层显示角色+用户，第四层显示角色+会话+发言人/群共享；
- 群聊中 A 的私密 session 记忆不出现在 B 的上下文；
- 切人格后世界不变，角色层切换。

---

## 14. 分阶段实施

### P0：契约与迁移设计

- 新 `MemoryItem/MemoryQuery/MemoryView/MemoryDraft/MemoryImportDocument`；
- DB v3 表、备份、legacy 隔离；
- 迁移预览接口；
- 测试旧库升级。

### P1：存储与检索

- `memories_v3` 写入/查询/去重/容量/supersedes；
- 四层 scope 构造、可见性、配额、合并去重；
- 自动抽取只写 session；
- 测试矩阵中的隔离/可见性。

### P2：管理员 API

- 分层 CRUD、summary、preview、export；
- 归属字段服务端计算，不接受客户端伪造；
- 审计。

### P3：WebUI 记忆页

- 四个分区/标签；
- 分层新增表单、列表、标签；
- 第三/四层归属展示；
- 文件导入 UI。

### P4：自然语言生成

- `/memory/compose`；
- 世界观/角色生成窗口；
- 草稿预览、编辑、确认导入；
- 真实模型/失败/空结果处理。

### P5：文件导入

- 统一文档、预览 token/hash、冲突策略、四层混合；
- 导出 round-trip。

### P6：回归与文档

- 全量测试、浏览器验收、移动端检查；
- 更新 `README`、`DEVELOPMENT`、`M2_GUIDE`；
- 在验收报告中列出 breaking changes 和迁移步骤。

每个阶段完成即跑对应测试；不要等 P6 才修 P1 的数据模型问题。

---

## 15. 默认决策（可直接实现）

1. 四层固定为 `world/persona/persona_person/persona_session`，不做第五层。
2. `world`、`persona` 每租户/每角色独立；不跨租户。
3. `persona_person` 使用稳定 `person_id`；默认启用（`memory.persona_person_enabled=true`）。
4. 旧 `separate/hybrid/same` 不再决定新层可见性；只保留账号绑定/旧数据兼容。若产品要求旧隔离，显式关闭 `persona_person`。
5. 自动抽取只写 `persona_session`，且默认 `audience=private`；不自动写 group/persona/person/world。
6. 群内共享记忆由管理员/导入/显式提升产生；自动不写。
7. 世界/角色层只能管理员或生成确认导入；不能被自动抽取污染。
8. 自然语言生成只做草稿，必须人工确认导入。
9. 文件导入默认 `on_conflict=skip`；预览后才执行。
10. 删除会话只删该会话的 `persona_session`；其他层保留。
11. 旧数据进入 legacy 待分配区，不静默注入。
12. 静态人格文件仍是 `soul/A/user`；记忆是额外上下文，不自动改文件。

## 16. 完成定义

- 四层数据模型、存储、检索、可见性全部落地。
- WebUI 四层分开新增/查看；第三层显示角色+用户；第四层显示角色+会话+发言人/群共享。
- 世界观/角色自然语言生成 → 草稿 → 导入完整可用。
- 四层文件导入/导出完整可用。
- 自动抽取只写 session，来源回合截断、证据校验、去重/容量正常。
- 旧库升级有备份、预览、legacy 隔离；没有静默数据丢失。
- 全量测试通过；群聊/私聊/跨用户/跨租户无泄漏；切人格行为符合本规格。
