# M1 实现与验收报告

> 此文件保留 M1 历史记录；当前 M2 实现与验收见 [M2_REPORT.md](M2_REPORT.md)。

日期：2026-12-06。目标依据：`NEW_CORE_FINAL_DECISIONS.md`、`IMPLEMENTATION_HANDOFF.md`，以及本次确认的 M1 + WebUI 方案。

## 完成项

- W1–W3：独立 Python 项目、版本化不可变契约、边界 JSON Schema、配置快照、注入式阶段执行器、导入约束。
- W4–W6：S0–S5、完整 ConversationKey 隔离、独立身份、零 token 触发策略、历史预算、人设逐字加载与下一轮切换。
- W7–W8：LLMProvider/Router、Fake 与 OpenAI-compatible、重试分类、SafetyGate、分段/引用/回执、S10 原子幂等提交和提交恢复接口。
- W9：可信插件目录加载、manifest/版本/依赖/权限声明/签名/配置校验、五类钩子、超时与熔断、generation 快照、两个默认关闭的示例插件。
- W10–W11：脱敏 trace、CLI、HTTP API、中文 WebUI、测试、使用及开发文档、CI 配置。
- WebUI：概览、会话/聊天/停止、模型与核心配置、人格绑定、插件启停/配置/重载、trace；所有聊天走同一 Kernel。

主要文件按子系统组织：

| 子系统 | 文件 |
|---|---|
| 契约与校验 | `core/contracts/__init__.py`、`validation.py`、`schemas/` |
| 内核与阶段 | `core/kernel/kernel.py`、`core/stages/__init__.py` |
| 服务 | `core/services/storage.py`、`persona.py`、`llm.py` |
| 配置与插件 | `core/config/`、`core/plugins/`、`core/sdk/`、`plugins/` |
| 入口与界面 | `core/bootstrap.py`、`cli.py`、`http.py`、`web/` |
| 验收与文档 | `tests/`、`.github/workflows/ci.yml`、README、DEVELOPMENT |

## 实测结果

环境：Windows、Python 3.14.7、Node 24.21.0。

| 检查 | 结果 |
|---|---|
| `python -m pytest -q --basetemp=.test-tmp8` | **39 passed，7.28 秒** |
| `lint-imports` | **5 条约束通过，0 违反** |
| `node --check core/web/app.js` | 通过 |
| `python -m compileall -q core` | 通过 |
| CLI `--message "你好"` | Fake 模式完整回合，outcome=ok，SQLite 已提交 |
| 仓田真白 A/soul 与源文件逐字节比较 | 两份均相同 |
| 浏览器聊天 | 实际发送验收消息、显示 Fake 回复和 delivered 回执 |
| 浏览器配置/插件/追踪 | 保存配置成功，页面正常，trace 可查看 S0–S10 与 usage |
| 响应式 | 检查默认窄屏、1366px 桌面及 390px 手机宽度，无页面横向溢出 |
| 最终服务重启与页面重载 | 页面正常，浏览器捕获的 error 日志为空 |

测试覆盖：隔离、群排队/私聊打断、重复投递、静默短路、人格切换、不可变与 schema、预算、替换与锁定约束、群聊私密上下文拒绝、回执与不确定发送、事务回滚/仅重试提交/幂等、重启历史、插件顺序/冲突/依赖环/超时/熔断/热更快照、配置 false/0/空串、Origin/Host、HTTP 聊天/取消/管理接口、OpenAI 请求格式与嵌套 usage 响应解析。

所有自动测试离线，不调用真实 LLM；HTTP 测试只访问本机。Windows 沙箱会阻塞 asyncio 的本地 socketpair，验收命令在允许本地套接字的执行环境完成。

## 依赖理由

| 依赖 | 用途 |
|---|---|
| aiohttp | 同进程异步 HTTP 服务、静态 WebUI 和本地接口测试 |
| httpx | OpenAI-compatible 异步调用、超时与传输错误分类 |
| PyYAML | 中央配置、人格与插件 manifest |
| jsonschema | 配置及阶段契约边界校验 |
| pytest / pytest-asyncio | 离线单测和异步集成验收 |
| import-linter | 自动检查核心、阶段、服务和 SDK 的依赖边界 |

未引入 Django、LangChain、前端构建框架或 QQ/Live2D/语音依赖。

## 实现细化与偏差

- 为便于首版阅读，默认阶段集中在一个模块，契约集中公开导出；仍保留约定的物理包边界，并用 import-linter 强制检查。
- pre transform 校验输入契约，post transform 校验输出契约，修正交接伪代码中的类型歧义。
- WebUI 是本次额外要求，加入 M1 交付；视觉与交互参考 XcBot，代码独立编写。
- JSON Schema 由契约类型生成，提供关键边界静态导出。插件加载校验异步签名；真实载荷契约在首次执行时验证，没有在加载阶段执行可能产生副作用的人工样例回调。
- token 为确定性字符估算；并非模型 tokenizer。保底历史与总预算冲突时，优先满足总预算并记录原因；历史按真实 turn 分组裁剪，不会因多分段误计轮数。
- SQLite 使用紧凑的 conversations/turns/messages/persona_bindings/audit 表；M2 的 actors/account_links/memories/relationships 等不提前创建。审计与回合写入保持原子。
- S10 存储 trace 中的耗时为事务准备耗时，不包含最后的 SQLite COMMIT/fsync；成功事务本身及幂等结果可查。
- 本地 delivered 表示通道接受，HTTP 回复只在提交后对界面可见；failed/unknown 不进入已确认助手历史，回合结果仍保留完整回执。

## 未实现与边界

- 按范围不实现：QQ/OneBot、Live2D、TTS/ASR；M2 长期记忆/抽取、身份共享、judge、主动开口、工具/MCP、关系情绪、压缩；M3 沙箱、采样回放、插件商店。
- 没有真实模型密钥，未做真实提供商联网验收；已完成协议的离线模拟。
- SafetyGate 提供本地阻断、密钥防回显和清理，不是完整语义审核服务。
- 插件在同进程受信运行，声明与导入检查不能阻止恶意 Python；非协作阻塞无法可靠强制超时。
- commit_failed 恢复上下文目前只保留在内存。重启后不能恢复未提交回合；不会自动重发。已提交历史不受影响。
- WebUI 为本机单用户管理界面；不提供公网部署、认证、多管理员冲突合并或持久轮询任务恢复。
- CI 配置已写入，远程 GitHub Actions 尚未运行；本地验收已完成。

## 运行

```powershell
cd G:\Repository\chatbot\bandoribot
.\.venv\Scripts\python.exe -m core.http
# http://127.0.0.1:8765
.\.venv\Scripts\python.exe -m core.cli --message "你好"
```

当前 WebUI 已以 Fake 演示模式启动，两个示例插件保持关闭。真实模型配置方式见 README。

## 后续修改：WebUI 密钥与控制台日志

- WebUI 支持直接输入 API Key、保存/替换/清除、保存状态提示；读取配置不回显密钥，兼容旧环境变量配置。
- 直接密钥保存在本机 config.yaml，不加密；配置文件已排除 Git。更新从下一回合生效。
- 控制台加入启动、聊天接收与回复、调用、耗时、usage、警告、错误以及 DEBUG 阶段日志；聊天日志为本次用户明确要求，不改变持久 trace 的脱敏策略。
- 配置密钥与环境变量均参与日志脱敏及输出防回显校验。
- 回归：46 项测试通过；5 条依赖边界检查通过；JavaScript 语法检查通过。覆盖密钥保存/读取遮蔽/留空保留/替换/清除/重启/请求优先级、密钥防回显、日志内容与脱敏。
- 浏览器隔离验收：API Key 密码框保存后显示已保存且不回显，勾选清除后显示未保存；无浏览器 error 日志。CLI 实测输出接收、模型调用/完成、回复、预算警告和回合结果。临时 8766 测试服务已关闭，未修改用户运行中的 8765 服务。
