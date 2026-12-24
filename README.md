# BandoriBot V2

BanG Dream! 聊天机器人，支持多核心管理、QQ 接入、桌宠联动、人设与记忆，以及可扩展的语音和工具插件。

> 代码以 **GNU GPL-3.0** 发布，全文见 [LICENSE](LICENSE)。随附和泉朋花人设文本来源于 [MashiroPet](https://github.com/mashirok015-eng/MashiroPet)，经整理用于本项目；来源、版权与第三方说明见 [NOTICE.md](NOTICE.md)。

## 目录与运行要求

- Python 3.12 或更新版本。
- 管理服务默认只监听本机 `127.0.0.1:8765`；它包含 WebUI、核心管理 API 和各核心的业务 API。
- 源码安装需要可用的 Python 包管理环境，首次运行需安装依赖。
- `config.yaml`、数据库、媒体和模型等本地运行文件位于工作区中，不应将密钥或聊天数据提交到版本库。

建议在项目目录执行以下命令安装并启动管理服务：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m core.http
```

Windows 下可通过双击启动first_run.bat。随后打开 <http://127.0.0.1:8765>，首次启动会在缺少配置时创建默认工作区配置。没有配置模型提供商时，机器人使用演示回复。

随后 Windows 下可通过项目生成的 `start-<核心名称>.bat` 入口启动指定核心。入口会启动或复用同一个管理服务、启动目标核心并打开对应页面。也可用命令启动：

```powershell
.\.venv\Scripts\python.exe -m core.launch --core-id default
```

管理服务与核心生命周期相互独立：停止所有核心后 WebUI 仍可访问。退出管理服务时才会关闭全部核心。管理页可新建、复制、重命名、启动、停止和删除核心。

## 多核心

```text
start-<核心名称>.bat / core.launch
└─ 工作区管理服务（默认端口 8765）
   ├─ WebUI 与核心管理 API
   ├─ 核心 A：独立 Application、配置视图、插件宿主与业务数据库
   ├─ 核心 B：独立 Application、配置视图、插件宿主与业务数据库
   └─ 工作区共享配置、共享 SQLite 库与共享资源
```

核心彼此平级，核心可以分别接入渠道、调用模型、管理会话、运行插件、任务和主动回复。同一渠道消息可以由多个核心各自处理，每个核心只读取自己的聊天历史和派生状态。

### 配置和数据边界

| 资源 | 工作区共享 | 每核心独立 |
|---|---|---|
| 模型 | 提供商定义、地址、模型和密钥 | 当前主模型选择、超时、尝试次数、辅助任务角色选择和运行状态 |
| 人设 | `personas/` 下的人设正文与资源 | 默认人设、读取模式、阈值、会话人设绑定 |
| 记忆与身份 | 共享记忆、跨平台身份关联、同一人设与用户的关系值 | 记忆启用/召回设置、会话历史、心情和会话状态 |
| 对话和后台工作 | 媒体文件可由共享资源目录保存 | 消息、摘要、工具记录、任务、审批、日志视图和主动回复状态 |
| 插件 | 声明为共享的插件配置 | 插件启用状态与未声明为共享的插件配置 |

配置保存在 `config.yaml` 的工作区格式中，分为 `shared` 和 `cores`。插件的具体配置范围以对应 `manifest.yaml` 的 `config_scope` 为准。

默认核心的业务库为 `data/chatbot.sqlite3`，新建核心使用 `data/cores/<核心ID>.sqlite3`；共享记忆等存放于 `data/shared.sqlite3`。核心删除会清理可确认归属的私有数据库、运行文件和自动生成的启动脚本；共享配置、人设、记忆、媒体和插件公共资源保留。至少保留一个核心。

## 对话、人设与记忆

- 内核保留 S0–S10 消息处理流程：输入归一化、触发判断、上下文和 Prompt 组装、模型调用、输出校验、分段投递及事务提交。
- 支持 OpenAI-compatible 模型提供商、主回复、辅助任务与联网搜索模型池、提供商测试、超时故障切换和调用用量统计。
- 人设支持 A/soul 文本和结构化单元。按需模式会先按范围、知悉边界、状态、有效期和替代关系过滤单元，再依据当前输入与单元正文/标签做字符匹配。
- 主体档案、记忆、关系值和人设绑定按各自可见性规则处理。
- 图片保存在媒体目录，回复时可使用多模态辅助模型解析。
- ASR 插件通过 faster-whisper 本机转写上传音频或主机录音，并可为选定的语音消息提供上下文。
- 系统提供会话人设管理、工具/MCP、摘要和计划任务。

### 斜杠命令

需要在斜杠命令前写目标核心在当前会话使用的人设触发词，或 @ 当前人设、在 QQ 中实际 @ 对应机器人。例如 `朋花 /help`、`@朋花 /task list`、`朋花，/task 明早八点提醒我开会`。斜杠命令会使用空人设执行命令并将结果拼接进上下文，再由原人设生成回复。通过自然语言描述触发命令受限于人设，可能不执行。可在核心设置配置界面设置命令权限。

### /help 帮助命令
`/help` 列出所有可用命令

### /task 定时任务命令
`/task list` 目前任务列表  
`/task 自然语言描述任务` 根据要求强制创建任务，某些细节可能会需要二次确认  
`自然语言描述任务` 根据要求创建任务，某些细节可能会需要二次确认，如果使用有叛逆心理的人设请备好降压药

### /plugin 插件管理命令

| 操作 | 命令 |
| --- | --- |
| 列出插件 ID、版本和状态 | `/plugin list`（也可省略 list） |
| 查询插件说明和配置字段名 | `/plugin show task_example` |
| 启用或停用 | `/plugin enable task_example`、`/plugin disable task_example` |
| 重载当前核心全部插件 | `/plugin reload` |
| 修改单个顶层配置字段 | `/plugin set napcatqq at_wake true` |
| 重载所有插件 | `/plugin reload` |

`set` 的值使用 JSON，字符串要加英文双引号。命令会进入聊天记录，请勿通过聊天输入密钥。

### /persona 切换人设
`/persona reset` 将本会话人设切换为默认人设
`/persona 人设名称`  将本会话人设切换为目标人设
`/persona 会话id reset`   将目标会话人设切换为默认
`/persona 会话id 人设名称`    将目标会话人设切换为目标人设

权限按发送者的 `admins` 配置判断。未关联账号时，Web 本地用户为 `web:local`，QQ 用户为 `napcatqq:发送者QQ号`。使用 `朋花 /persona list` 查看人设，也可用人设 ID 或别名。省略会话 ID 仍操作当前会话，`reset` 解除会话绑定。

## 主动回复

主动回复设计参考了 [XcBot](https://github.com/Qzy327422/XcBot)。

主动回复调度已移入核心，不需要旧版的 `proactive_reply` 插件。可在「主动回复」页分别设置会话接话、冷场主动回复和发言后观察续聊，配置名单、触发概率、静默时段、每日上限和放行方法。

## 随附插件

插件位于 `plugins/<插件ID>/`。插件页面提供配置、启停及各插件自带的设置界面，启停后由核心加载或刷新宿主。

| 插件 | 用途 |
|---|---|
| `napcatqq` | 通过 [NapCatQQ](https://github.com/NapNeko/NapCatQQ)/OneBot WebSocket 接入 QQ，按群聊与私聊白名单收发消息和媒体，支持引用、@、戳一戳及媒体发送。 |
| `asr` | 使用 faster-whisper 处理语音转写和麦克风录音。 |
| `gptsovits_voice` | GPT-SoVITS 语音合成。 |
| `irodori_tts` | Irodori 日语语音合成。支持原版[Irodori-TTs](https://github.com/Aratako/Irodori-TTS)和可观测宇宙最快推理rust版[Irodori-Rust](https://github.com/HELPMEEADICE/Irodori-Rust)。 |
| `luvpet` | 与 [LuvPet](https://github.com/jiangyunxi222/LuvPet-Windows) 桌宠联动，管理模型/服装档案、动作表情。 |
| `local_stickers` | 根据主回复选择分类并随机发送本地表情包，在后台保存感兴趣的表情包。 |
| `task_example` | 演示计划任务、插件动作和命令扩展接口，默认停用。 |
| `l2d_stickers`  | 生成并发送Live2D表情包。

插件运行及配置细节见各插件目录中的说明，例如 [NapCatQQ](plugins/napcatqq/README.md)、[ASR](plugins/asr/README.md)、[GPT-SoVITS](plugins/gptsovits_voice/README.md) 和 [LuvPet](plugins/luvpet/README.md)。

## 旧BandoribotV1 与 V2 的对比

| 方面 | 旧Bandoribot | BandoriBotV2|
|---|---|---|
| 运行方式 | 一个 `core.http` 服务对应一个机器人实例和一份配置/运行状态。 | 一个工作区管理服务托管多个可独立启停的核心，共用一个 WebUI。 |
| 会话数据 | 单实例数据库管理所有会话。 | 每核心独立业务数据库和共享库。 |
| 配置 | 单份机器人配置。 | 配置分为共享项和核心项。 |
| 启动管理 | `start.bat` 或直接运行 `python -m core.http`。 | 每个核心有 `start-<名称>.bat` 入口，也可在 WebUI 统一管理，管理页可独立运行。 |
| 主动回复 | 主要由可替换的主动回复插件接管核心调度。 | 主动回复能力移入核心，插件不再需要接管调度。 |
| 媒体能力 | 通过插件组合语音和渠道能力 | 媒体解析统一走核心服务 |


## 数据、安全与限制

- Web 服务默认仅监听本机回环地址，没有远程访问认证系统，不应直接暴露到公网。
- API Key 保存在本地工作区配置中，请妥善保护 `config.yaml` 及备份文件。
- 插件为同进程可信代码。
- 主动回复和计划任务依赖管理服务及核心保持运行，系统重启后不补发错过的计划任务。

## 开发与验证

- 核心架构、公开 API 和主要数据契约：见 [DEVELOPMENT.md](DEVELOPMENT.md)。
- 插件 Hook、配置作用域与任务扩展：见 [PLUGIN_GUIDE.md](PLUGIN_GUIDE.md)。
- 单元与集成测试位于 `tests/`，插件测试位于 `plugins/*/tests/`。安装测试依赖后可运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## 待完成
- ~~实现单元化人设和记忆的向量语义检索~~或LLM单元抽取 
- 清除 WebUI 丑陋的 gpt 式小字和不能证明并非不等于不代表
- 缩短从输入到播放 l2d 纸片人的耗时
- 优化输入 token （目前6k-8k）
- 支持 edgel2dpet
- 支持 SnowLuma
- ~~`local_stickers`插件增加保存表情包能力~~

## 许可、版权与人设来源

- **代码许可**：本项目代码以 GNU General Public License v3.0（GPL-3.0）发布。复制、修改和分发应遵守 [LICENSE](LICENSE)，保留适用的版权与许可声明，分发修改版时提供许可证要求的对应源代码。
- **人设来源**：随附的 `personas/hoka/` 人设文本来源于 [MashiroPet](https://github.com/mashirok015-eng/MashiroPet)，在本项目中进行了整理与结构化适配。原始内容的版权归原作者及相关权利人所有，详细来源见 [NOTICE.md](NOTICE.md)。
- **角色与素材**：BanG Dream! 相关角色设计、立绘、Live2D 模型、贴图、动作和语音的权利归 Bushiroad、Craft Egg、BanG Dream! Project 等相应权利方所有。代码许可不授予这些素材的使用或再分发权；模型、音频及权重需自行准备并遵守各自条款。
- **项目定位**：本项目用于同人交流与技术研究。GPL-3.0 本身允许商业使用，不应将同人素材的用途限制解释为对 GPL 代码额外增加的非商业限制。
- **AI 内容**：模型生成的对话不代表项目作者或角色官方的观点；使用者应自行确认输入素材、合成音色及输出内容的适用授权。

## 致谢

感谢以下项目及其作者、维护者提供的创作、探索与参考：

- **Bandori Sekai**
- [LuvPet](https://github.com/jiangyunxi222/LuvPet-Windows)
- [MashiroPet](https://github.com/mashirok015-eng/MashiroPet)
- [BandoriPet](https://github.com/HELPMEEADICE/BANDORI-PET-REV)
- [Irodori-Rust](https://github.com/HELPMEEADICE/Irodori-Rust)
- [XcBot](https://github.com/Qzy327422/XcBot)
