# NapCatQQ（V2）

从 Bandoribot 迁移，仅负责 OneBot WebSocket 接入、严格白名单、原始消息转交、回复动作和 Irodori-TTS / GSV 音频发送。核心文件无需改动，不再安装旧版人设、图片或语音解析包装器。

## 配置

在插件页填写正向 WebSocket 地址及访问 Token，启用 napcatqq。groups/users 只接受文本，每行一个纯数字 QQ 群号/私聊用户号，**groups 留空禁止群聊接入；users 留空允许全部私聊**。填写 users 后仅接入对应私聊用户；群白名单允许接收该群成员的消息。不会枚举并导入全部好友、群聊或历史消息。名单调整不会删除已保存历史。私聊名单清空后允许所有私聊接入和回复；群名单清空后阻止群聊接入和发送。

支持数组/CQ 格式的文本、图片、语音、视频、文件、引用、@ 和戳一戳通知。收到白名单内消息后由核心创建会话；普通群聊消息即使不触发回复也会保存，之后由核心历史逻辑选取。被 @、关键词、私聊可唤醒；被戳仅处理戳向当前机器人的通知，并有用户冷却。

图片、语音仅下载原件到核心 data/media，生成核心媒体 ID，不调用图片模型或 ASR，不另设解析窗口、额度或忽略自身语音设置。图片解析由核心负责，语音由 asr 插件及其上下文选择逻辑负责。原生 QQ 语音文件令牌通过 get_record 请求 WAV；服务须提供可下载 URL/base64，本机不会读取 NapCat 机器的任意文件路径。视频、文件保留附件来源，不自动解析。

## 回复和 JSON 协议

默认打开 json_actions。主模型同次返回：

```json
{"reply":"你好","napcat":{"quote":true,"at":false,"poke":true,"poke_user_id":"12345678"},"voice_translation":"こんにちは"}
```

voice_translation 仅在 GSV 本轮确实请求翻译时要求返回。reply 进入核心校验、聊天历史及正常文本发送；napcat 动作和译文不会混入正文或朗读内容。quote/at/poke 只接受布尔值；引用和 @ 仍针对当前消息/用户，戳一戳可用 poke_user_id 指定任意目标 QQ（建议字符串），不限本轮发言人；戳一戳最多随首条成功文本发送一次，不会重试不确定的发送。模型给出的原始 CQ 文字始终按纯文本发送。

GSV 停用或未开启翻译时，QQ JSON 动作独立工作；关闭 QQ JSON 动作后，GSV 仍可通过同一协议获得译文，但不会执行模型夹带的 QQ 动作。两者都不需要 JSON 时不强制格式。命令回复不拆 JSON。损坏结构仅尝试恢复完整 reply，不执行其中动作；无法恢复的结构由核心拒绝，不把 JSON 当正文发送。正文经后续校验改变时不采用不匹配的动作/译文。

文本发送走核心 channel:napcatqq 能力。开启 send_gsv_audio 后，最后一段文本成功发送才等待音频，优先使用 expression:irodori_audio，未启用时使用 expression:gsv_audio；核对 turn_id、核心会话键、用户、频道和完整正文，并以 base64 WAV 发到 NapCat，无需共享文件目录。无音频、语音插件停用或失败不影响文本。发送后由对应插件释放音频。语音插件的 channels、群/用户白名单仍需允许当前 QQ 会话。

戳一戳调用遵循 [NapCat 扩展 API](https://napneko.pages.dev/develop/api/doc) 的 group_poke/friend_poke。

## 插件能力

`ctx.capability('channel:napcatqq')()` 返回可调用发送器，也提供：

- `await channel.send_conversation('group', '123', '正文')`
- `await channel.send_user('42', '正文')`
- `await channel.poke('group', '123', '42')`
- `await channel.send_media('group', '123', 'base64://...', kind='image')`

这些接口发送前再次校验插件启用状态和当前白名单。普通聊天回复经核心提交记录；其他可信插件直接调用发送能力时，记录由调用方所属流程负责。

## 共享 JSON 扩展接口

启用 napcatqq 时提供通用 `expression:reply_json`，其他插件无需依赖 napcatqq 的 Python 文件：

1. 在 prompt.compile 后置 Hook（优先级小于 9500）通过 `protocol.request_field(turn_id, '字段名', '字段要求')` 请求顶层字段。
2. 9500 Hook 统一生成含 reply 的 JSON 协议及 response_format；不要再追加另一份互斥格式。
3. llm.invoke 优先级 0 统一解包；后续 Hook 通过 `protocol.result(turn_id)` 读取字段，LLMResponse.text 已是正文。

GSV 已适配该可选接口；没有此能力（napcatqq 未启用）时，继续使用 GSV 原有独立翻译协议。其他 JSON 插件需接入此接口才能合并格式，不能自动协调任意未知私有协议。字段应有独立名称，不覆盖 reply。

## 验证

`python -m pytest plugins/napcatqq/tests -q`

测试使用本地 WebSocket 与模拟模型/音频，不连接真实 QQ。包括白名单、消息附件转交、JSON/GSV 开关组合、损坏 JSON、发送能力、匹配音频与清理、移除名单后的延迟发送和宿主卸载。

Token 本文只能填写 access_token；token_env 仅接受合法环境变量名，不能填写 Token。名单及关键词配置不接受数组。

## 戳一戳／拍一拍熔断

插件设置增加“被戳／拍唤醒统计窗口（秒）”和“每分钟被戳／拍的唤醒熔断阈值”两个数字输入，默认 60 秒、3 次。按机器人和会话累计所有用户戳向机器人的通知，滚动窗口达到阈值的本次及后续事件不唤醒，即默认前两次可唤醒、第 3 次起只记录。统计低于阈值时自动恢复；不同会话独立统计，插件热重载保留窗口。

熔断、冷却和关闭被戳唤醒时，事件仍作为中性的用户输入交给核心，强制 wait；每个事件正常保存为一个回合、计入历史轮数，并在之后生成回复时进入上下文，不会被私聊自动回复或其他触发策略重新唤醒。不接收名单外会话或戳向其他人的通知。

“允许主动戳一戳／拍一拍”默认关闭。打开后 LLM 可用 napcat.poke=true 决定随成功文本回复戳 poke_user_id 指定的用户；关闭时即使模型返回 true 也不发送，channel.poke 能力同样受开关控制。接收事件和主动发送互不影响。

## 戳一戳能力说明与诊断

send_poke 开启时，主模型会明确得知当前具备真实戳／拍能力；用户要求“戳我”“拍拍我”时优先使用 poke=true 并配合简短正文，也允许自然互动时适度使用。关闭时明确禁止。不会靠关键词绕过模型直接发送。

共享 JSON 提示给出真正的对象示例，napcat 必须是对象而非包含 JSON 文本的字符串。仍不接受字符串动作；类型错误会记录 Invalid napcat action type。日志中的 QQ action decision 表示模型决策，QQ action dispatch 表示发送阶段请求及开关，QQ poke API accepted 表示 OneBot 已接受请求；API 失败会关联 turn_id 记录。API 接受不等于已经人工确认 QQ 动画显示。

## 指定任意目标与主动戳一戳

允许主动戳一戳开关开启时，模型可自行决定使用，不必等待用户明确要求。示例：`{"reply":"拍拍你。","napcat":{"poke":true,"poke_user_id":"987654321"}}`。群聊调用 group_poke，群号仍为当前会话，目标可为群内其他用户；私聊调用 friend_poke，目标可为其他 QQ 用户。目标是否为可戳好友/群成员及是否成功，由 NapCat/QQ 实际接口决定。

普通回复省略 poke_user_id 时默认当前发言人；显式填写错误目标不会退回戳当前用户。系统主动发言回合也支持动作，但必须明确指定目标号码。提示要求从上下文或用户明确提供的号码中选取，不猜测身份或 QQ 号。每回合最多随首条成功文本发送一次，不重试不确定结果。

白名单校验针对触发动作的当前会话；主动戳任意目标不要求该目标另在私聊输入白名单中。主动戳开关关闭时，模型动作及 channel.poke 能力均禁止发送。此扩展不增加独立调度器，是否产生系统主动发言仍由现有主动回复机制决定。
## 引用与 @ 开关

`quote_reply`、`at_reply` 是发送时的硬限制，关闭时模型返回 true 也不会执行。开启 JSON 动作后，在开关允许范围内由模型选择；JSON 缺失、格式错误或正文不匹配时，不回退为默认引用或 @。关闭 JSON 动作时，按开关直接决定。命令的人设回答同样遵守引用和 @ 设置，但不会额外戳人。
