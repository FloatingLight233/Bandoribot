# 四层记忆 v3 实施与验收报告

日期：2026-12-06。基线：bandoribot M2 + WebUI 小修改及接手时已有的未提交记忆重写代码。

## 实现结果

- 四层契约、SQLite v3 迁移、升级前备份、旧表隔离与人工分配预览。
- 稳定 memory_person_id、角色切换、群内共享/发言人私密、跨会话用户层和租户隔离。
- 各层检索配额、置信度、证据、supersedes、跨层正文去重及 total_top_k；独立 ContextBlock.source 注入，world 优先，动态预算按完整块裁剪。
- 自动抽取只写来源角色/会话/发言人的 persona_session/private；固定 source_turn，不用未来或其他发言人的证据。
- 分层 CRUD、summary、分页、真实检索预览、JSON 导出；归属不可编辑、owner_key 服务端计算、严格类型/正文/已知密钥校验与无正文审计。
- 世界观/角色自身自然语言生成草稿；草稿编辑 → 服务端预览 → token/hash 确认导入；source/evidence 保留 compose。
- 四层文件导入、1 MB/500 条限制、冲突 skip/replace/supersede、预览过期与 generation 校验、重复 token 不重复落库。
- WebUI 四层独立标签、列表、计数、归属、搜索、导入导出、旧数据待分配和 session → person 显式提升。
- 删除会话清理该会话的 session 和待执行关联任务；当前 Provider 的 session 删除通过持久 external_delete 排队；其他层保留。
- 更新示例 Provider、静态契约 Schema、配置示例、README/DEVELOPMENT/M2 文档入口和独立 v3 使用迁移指南。

## 自动验证

最终全量命令：

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
.\.venv\Scripts\lint-imports.exe
node --check core/web/app.js
node --check core/web/m2.js
node --check core/web/memory.js
git diff --check
```

结果：**127 passed**；5 条导入架构约束全部通过；三个前端脚本语法检查与差异空白检查通过。

新增测试覆盖四层可见性、stable person 与 separate/hybrid/same 解耦、账号绑定、角色切换、运行时群聊 A/B 隔离、Prompt world 优先、配额和去重、管理员字段校验、四层 round-trip、冲突策略、token 单次/配置失效、compose 不写库及保留来源、抽取强制 session 与来源截断、删除会话保留其他层、真实 v2 格式升级备份与 quarantine、旧数据显式分配、HTTP 跨租户/归属边界、Provider 会话清理。

旧 scope 测试已适配新模型，并保留身份、压缩、关系、幂等 outbox、证据截断等既有回归。测试数量与 M2 的 103 不直接相加：旧 visibility 的 9 组参数已替换为新 person 层的 6 组参数，再增加新的四层验收。

## 浏览器验证

使用已有 Playwright 与 Edge，在独立临时 Application、临时 SQLite 和随机本机端口上执行，不使用真实配置、聊天或密钥。验收脚本为 tests/browser_memory_v3.py。覆盖四层切换、新增保存、会话发言人标签、Fake 模式生成禁用、JSON 文件本地解析/服务端预览/独立确认导入，以及 390px 移动端无横向溢出。另用确定性测试辅助 Provider 验证自然语言草稿生成、生成不写库、预览后确认写入及 compose 来源。

截图：memory-ui-desktop.png、memory-ui-mobile.png。截图由浏览器生成；本会话模型不支持图像读取，未进行人工视觉评分。

## 兼容性与边界

- 数据库 user_version=3；配置版本保持 2，读取时补齐新默认值。旧 memories 进入 memories_legacy，不静默注入。
- 旧 scope/scope_key 构造及 /migrations/* 接口被新四层模型和 preview/import/promote 替换。Provider 搬迁改为显式导出/切换/导入。
- 本机 HTTP 管理 default 租户。无法从旧记录证明租户的条目仍保留在旧表/备份，需离线核对，不能猜测后展示。
- 生成与文件内容均为动态数据，不改静态人格文件，不修改 locked system 段。
- auto_persona_person 为未来保留配置，本期始终不自动提升。含用户归属的事实保守拒绝提升到角色自身，避免共享用户隐私。
- 远程 Provider 无跨系统事务保证，写入/删除依赖持久 outbox、稳定 id 和重试；pending 表示已排队而不是远端完成。
- 未进行真实付费 LLM 调用；生成的 Schema 与完整确认流程通过测试 Provider 验证。
- 未重启现有正式服务，未对实际 data/chatbot.sqlite3 执行升级；启动新版前先停止旧服务。迁移和回滚步骤见 MEMORY_V3_GUIDE.md。
