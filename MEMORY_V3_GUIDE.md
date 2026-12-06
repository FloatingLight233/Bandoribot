# 四层记忆 v3 使用与迁移

当前记忆模型为 `world / persona / persona_person / persona_session`。四层是额外动态上下文，静态人格文件不会被自动改写。

| 层 | 归属 | 可见性与写入 |
|---|---|---|
| 世界观 | 当前租户 | 所有角色可见；管理员、生成确认、文件导入 |
| 角色自身 | 当前角色 | 该角色跨聊天使用；不应包含具体用户隐私 |
| 角色 × 用户 | 角色 + 稳定 person_id | private 仅该用户私聊；shareable 还可用于该用户发言的群聊 |
| 角色 × 会话 | 角色 + 完整会话 + 可选发言人 | private 仅当前发言人；group 仅该群共享 |

`memory_person_id` 由账号绑定解析，没有绑定时使用 `channel:user_id`。旧 identity 的 separate/hybrid/same 不再决定四层记忆的可见性；它们仍用于旧身份与关系功能。第三层默认开启，关闭 `memory.persona_person_enabled` 可停止查询该层。自动抽取仅写当前角色、当前会话、当前发言人的 private session，不自动写群共享和其他层。`auto_persona_person` 是保留选项，本期没有自动提升行为。

## 升级和回滚

1. 停止旧服务，避免两个版本同时使用数据库。不要热启动新版覆盖运行中的旧服务。
2. 启动新版后，数据库升级到 `PRAGMA user_version=3`；现有数据库升级前使用 SQLite backup 生成 `chatbot.sqlite3.pre-memory-v3-<时间戳>.bak`。
3. 原 `memories` 表保留为 `memories_legacy`，新四层表使用 `memories`。旧记录不会静默进入上下文。
4. 在记忆页的「旧数据待迁移」区逐条指定目标层、角色、用户/会话/发言人，先预览，再确认分配。旧表保留，重复分配默认 skip。
5. 旧记录若无法从来源会话或归属可靠证明所属租户，不通过本机单租户 API 显示，也不注入。需要管理员离线核对备份和归属后另行导入，不能猜测租户。
6. 回滚时先停止新版，保存一份当前数据库，再用升级前备份恢复数据库，并运行旧版本代码。备份之后的新聊天和新记忆不在旧备份中，需先导出保存。不要对仍运行的 WAL 数据库直接覆盖文件。

本次开发验证使用临时数据库；不会为了测试启动实际数据目录的新版应用。旧库自动升级将在你正式启动新版时发生。

## WebUI

记忆页四个独立标签各自新增、查看、搜索、计数和导入。第三层显示角色、稳定用户和来源会话；第四层显示角色、会话标题/key、发言人或群共享。世界观和角色自身删除需要二次确认。

世界观/角色自身支持自然语言生成：输入描述 → 生成草稿 → 在 JSON 编辑框修改或删除条目 → 服务端预览 → 确认导入。生成操作本身不写记忆。未配置真实模型时按钮禁用；空草稿明确提示；失败保留原输入和草稿。

每层支持 JSON 文件导入，也可导入混合四层文档。文件先本地解析，再服务端预览。预览显示分层条数、重复/冲突与归属。导出当前层或全部四层后可以再次导入。

## 文档格式

```json
{
  "schema_version": 1,
  "items": [
    {"layer": "world", "kind": "note", "content": "世界观设定", "audience": "shareable"},
    {"layer": "persona", "persona_id": "mashiro", "content": "角色自身设定"},
    {"layer": "persona_person", "persona_id": "mashiro", "person_id": "web:alice", "content": "用户偏好", "audience": "private"},
    {"layer": "persona_session", "persona_id": "mashiro", "conversation_key": "[\"default\",\"web\",\"private\",\"private:existing-id\",null]", "actor_id": "alice", "content": "本次对话事实", "audience": "private"}
  ]
}
```

会话 key 必须是现有会话的完整规范 key。非 world 层必须填写规范角色 id。session 的稳定用户由发言人解析；客户端提交不匹配 person_id 会被拒绝。群共享要求 group 会话、空 actor_id/person_id。归属矛盾、未知字段、客户端 id/source/tenant_id、错误类型、已知密钥、空正文或超过 500 字符会被拒绝。文件最大 1 MB、500 条。

所有 owner_key 由服务端计算，内容 hash 为规范化内容的 SHA-256。同一归属去重。supersedes 只允许同一归属，并保留旧记录用于审计；查询排除旧记录。skip 跳过重复；replace 更新已有重复记录的元数据；supersede 建立新 id 替代旧记录。预览 token/hash 有效 10 分钟、单次使用，配置 generation 变化返回 409；已执行 token 再次提交也返回 409，不重复写入。

外部 Provider 写入走持久后台任务；前端返回 pending 时可到后台任务页查看结果。Provider 后端迁移采用显式导出 → 切换配置 → 预览导入，不提供旧 scope 的静默后端迁移。

## API

前缀 `/api/v1`，本机管理员固定管理 default 租户；所有写请求 JSON，继续进行同源和 Host 检查。

| 方法 | 路径 | 行为 |
|---|---|---|
| GET / POST | `/memory` | 分层过滤/分页列表；新增 |
| PUT / DELETE | `/memory/{id}` | 编辑正文、类型、可见性、置信度、置顶；删除。不可改归属 |
| GET | `/memory/summary` | 四层/角色计数、待迁移数量、生成可用状态 |
| POST | `/memory/preview` | 指定会话、发言人、角色、可选层的真实检索 |
| POST | `/memory/compose` | world/persona 自然语言草稿，不写库 |
| POST | `/memory/import/preview` | 直接提交统一文档，或 `{document, source:"import"|"compose"}` |
| POST | `/memory/import` | `{token, hash, on_conflict:"skip"|"replace"|"supersede"}` |
| GET | `/memory/export` | 统一文档；旧 `/memory-export` 作为别名 |
| GET | `/memory/legacy` | 已证明 default 租户的旧记录 |
| POST | `/memory/legacy/preview` | `{assignments:[{legacy_id, layer, persona_id?, person_id?, conversation_key?, actor_id?, audience?}]}` |
| POST | `/memory/{id}/promote` | `{target_layer, confirm:true}`，显式向上提升，保留来源/证据/原记录 |
| POST | `/memory-extract` | 手动入抽取队列，请求时固定来源回合边界 |

涉及具体用户的事实保守拒绝提升为角色自身设定；用户私事不能通过提升进入所有用户共享的角色层。session → person 提升根据原 actor 的当前账号绑定解析，不能指定其他用户。

## 预算与观测

默认层配额 4/4/4/6，总 top_k=12，置信度阈值 .6。先逐层检索，再按 world → persona → person → session 去重和合并。Prompt 以独立来源保留完整块，优先世界观；不把动态记忆放进 system。预算不足时按完整块裁剪，trace 记录层数量、id/hash、裁剪原因与用户/会话哈希，不保存正文。
