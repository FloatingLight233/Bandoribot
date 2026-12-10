# Bandoribot Live2DViewerEX

在 Bandoribot WebUI 插件页启用「Live2DViewerEX 角色联动」，正常启动 `python -m core.http`。不改核心，不替换原通道，只镜像成功回复。现有工作区其他修改不受影响。

## 连接

1. EX 中先加载目标模型。在插件设置填写 `model_id`（界面模型 #1 填 0）、`model_path`，路径可为绝对路径或相对启动目录路径。读取列表不会自动替换 EX 模型，必须保证它们是同一个模型。
2. 默认直接连接 `ws://127.0.0.1:10086/api`，无需连接程序。若 EX 端口被占用会自动变化，可使用下一种方式。
3. 在 EX 托盘「运行」选择本目录 `connect.cmd`（需要 Bandoribot 自带 `.venv`）；EX 传入当前端口，连接程序监听本机 10087。插件 `ex_url` 改为 `ws://127.0.0.1:10087/api`。也可手动执行 `.venv\Scripts\python plugins/live2dviewerex/connect.py 10086`。该进程需持续运行，退出即断开中继。连接每次回复重新建立，EX 恢复后下一回合自动重试，不重发可能已送达的回合。
4. `bandori.ex.txt` 可由 EX 托盘运行，用于配置桌面模式、置顶和悬浮图标。官方 EX Script 只提供配置命令，没有 HTTP/WebSocket 客户端命令；通信由 `connect.cmd/connect.py` 完成，不能把 Python 当作 EX Script 导入。

## 动作、表情与模型

导出列表（在 Bandoribot 目录运行）：

```powershell
.venv/Scripts/python.exe plugins/live2dviewerex/connect.py --catalog "../l2d model/四宫宁月/00_integrated.model3.json"
```

支持 Cubism 3 `FileReferences.Motions/Expressions`、旧版 `motions/expressions`、ViewerEX 扩展的 `Name/Command` 动作。普通文件动作通过绝对路径播放；具名 EX 动作使用 `group:Name`，保留模型自定义行为。列表仅包含指定 JSON 的资源，不递归猜测子模型；服装子模型可分别导出参考。表情按 JSON 顺序生成 EX `expId`，如 EX 编辑过顺序，应调整模型 JSON 与实际加载模型保持一致。

将导出列表中的完整键名填入 WebUI 的 `mappings` JSON，例如：

```json
{"default": {}, "happy": {"motion": "从列表复制动作键", "expression": "从列表复制表情名"}, "wave": {"motion": "从列表复制动作键"}}
```

映射模式：按核心 AcceptedOutput 的 emotion 匹配，再按 actions 行为键覆盖。常见心情包括 happy、excited、soft、sad、angry、shy、thoughtful、surprised、calm。没有心情或未知键回退 default，缺失资源不发送任意命令。`clear_expression` 控制未选表情时是否清除旧表情。

LLM 模式：通过主回复提示附加 `<l2d>` JSON，从当前模型的候选列表选择动作表情；在校验、发送、语音合成之前移除标签。无效选择忽略并回退心情映射。大模型动作列表会增加提示词长度，建议选择实际使用的服装 JSON。

## 语音和清理

启用 GPT-SoVITS 插件，并在其 channels/白名单允许来源会话，再打开本插件 `send_audio`。无音频、超时或合成失败时仍发送文本。仅使用 `wait_audio(turn_id)` 返回、且回合/会话/回复正文匹配的 WAV，不轮询 latest.json，因此不会拿到其他会话语音。可用 channels 限定镜像来源（默认 web/cli；QQ 填 napcatqq；`*` 允许全部）。

有语音时等待生成后在同一连接连续发送动作、表情、气泡、Base64 音频。EX 未提供原子同步接口，无法保证同一帧播放。WebSocket 写入全部完成后调用 GSV `release_audio`，清除生成 WAV、sidecar 与匹配的 latest/会话索引。EX 官方没有播放成功 ACK，因此这里只表示传输完成，不代表已播放；不等待气泡按钮回应。失败或任务取消保留文件以便排查，**不要与 QQ 等会删除同一份 GSV 文件的消费端同时启用**。生成审计 index.jsonl 由 GSV 保留。

关闭/重载插件会取消后台任务。等待队列有上限，满时跳过镜像并保留原回复。所有网络副作用只在宿主启动后执行；保存配置不会连接 EX。

参考：[ExAPI 列表](https://live2d.pavostudio.com/doc/zh-cn/exapi/api-list/)、[API 结构](https://live2d.pavostudio.com/doc/zh-cn/exapi/api-structure/)、[EX Script](https://live2d.pavostudio.com/doc/zh-cn/exapi/ex-script/)。


## 配置方案与输入频道（更新）

动作表情配置方案支持新增、改名、修改、删除和选择。每个方案独立保存模型路径与 mappings JSON；“当前使用的配置”选择后点击“保存设置并应用”，下一回合启用。默认内置四宫宁月常服（001_costume.model3.json），映射参考其 ControlPanel 常服动作名称；默认 JSON 另存为 shizuku-default.json。EX 需加载同一常服模型。更换模型时请修改方案模型路径和映射。

映射可读取的心情为 happy、excited、soft、concerned、sad、hurt、annoyed、angry、shy、thoughtful、surprised、tired、calm；default 是回退。目前核心 SafetyGate 会清空 actions，因此无内置行为名称，不会自动产生 wave 等行为。映射模式读取核心提供的心情，不自行根据正文推断。LLM 模式仍可直接从模型候选中选择动作表情。

输入频道为触发镜像的来源输入，例如 web、cli、napcatqq。控件使用逗号分隔，可填 *；兼容原先保存的数组。设置界面每 5 秒更新现有频道提示，也可手动刷新；列出内置、运行时已注册及历史会话的频道名称，历史频道不代表当前在线。未知名称允许提前填写。音频开关仍需 GSV 同时允许对应频道及会话。


## 随机候选、资源面板与 LLM 配置

一个心情既可保留原先的单对象，也可以配置多组候选，触发时等概率选择其中一组，动作与表情配对抽取。例如：

```json
{"happy": [{"motion": "ui_motion_body:motion_012", "expression": "exp_smile01"}, {"motion": "ui_motion_body:motion_006", "expression": "exp_kirakira01"}]}
```

每个方案右侧显示该方案模型的动作和表情下拉列表、数量与可展开的完整列表。修改模型路径后自动读取，也可点击刷新。窄屏显示在下方。资源面板需要启用插件，新增此功能后须重启核心以注册编辑器 API。

选择动作或表情后点击测试按钮会立即控制 EX，使用当前已应用的 ex_url 和 model_id；无须发送聊天消息。不加载模型、不修改方案，EX 必须加载与方案一致的模型。

自然语言生成：填写描述 → 用 LLM 生成 JSON 预览 → 将预览导入当前方案 → 保存设置并应用。使用核心配置的 LLM 提供商；插件须启用，真实 LLM 提供商须配置。生成只提交描述和模型候选列表，不发送聊天历史，不执行工具。服务端校验 JSON 结构与资源名称；无效输出拒绝导入。导入将替换当前方案整个映射，未保存前可重新编辑。此功能独立于运行时 selection_mode，映射模式也可用 LLM 辅助配置。


## LPK 创意工坊模型解包

独立命令行程序 `unpack_lpk.py` 仅依赖 Python 标准库，参考 LuvPet 的 STD2_0 / STM_1_0 格式处理方式。它不运行包内脚本。STM_1_0 默认读取 LPK 同目录 config.json，也可用 `--workshop-config` 指定。

从 Bandoribot 目录运行：

```powershell
.venv/Scripts/python.exe plugins/live2dviewerex/unpack_lpk.py "../l2d model/3838865493/3838865493.lpk" "../l2d model/3838865493-unpacked"
```

输出目录必须不存在；原包保留。解码后识别模型、动作、表情、MOC、纹理和音频，追加实际扩展名（保留原 .bin/.bin3 以避免同名碰撞），同步替换 JSON 字段及 EX Command/PostCommand 中的资源引用。未知二进制资源保留原名。生成 unpack-report.json，包含入口、模型动作表情数量与原始/输出文件名映射；package-metadata.json 保存重写后的包元数据。

当前包的主入口是 `e5dd78555bbfd71f45b526c96f80fced.bin3.model3.json`。主入口是集成模型，表情可能在服装子模型中；查看 unpack-report.json 选择具体服装模型作为插件的资源目录来源。完整 EX 自定义命令需要 EX 或兼容播放器支持，解包成功不代表普通 Cubism 播放器支持整套菜单和换装逻辑。当前验证覆盖解码、结构和直接资源引用，尚未验证 EX 实机播放。


## 设置页直接导入 LPK

每个配置方案现提供“从 LPK 导入角色”区域：

1. 填写本机 LPK 路径和对应创意工坊 config.json 路径。
2. 点击“解包并读取动作”，等待完成。原始文件保留，每次导入生成独立目录，位于 Bandoribot/data/live2dviewerex/unpacked。
3. 从“解包模型 / 服装”选择模型；默认优先选择带表情的服装。主入口也会标出，但其动作表情可能由子模型承载。
4. JSON 路径自动更新，右侧显示所选模型资源，后续测试、心情映射、随机候选和自然语言配置与直接使用 JSON 相同。
5. 根据新模型调整映射后保存设置并应用。导入保留现有映射，不会自动把旧模型动作名替换成新模型名称。

解包不会自动更换 EX 中已加载的模型，测试时须保证 EX 槽位与所选模型一致。首次使用此更新需重启核心并刷新页面，后续无需单独运行解包命令。路径按核心进程工作目录解析，推荐填写绝对路径。解包失败时不修改 JSON 模型路径；原包不会被删除或覆盖。


## LLM 工作流与含义说明（更新）

运行时 selection_mode=llm 已改为独立判断：主 LLM 正常生成回复 → 核心校验和原通道发送成功 → 后台判断 LLM 收到最终 AcceptedOutput.text、emotion、可用动作/表情名称、所选方案的 mappings JSON 和 resource_meanings → 返回 motion/expression 名称 → 校验名称 → 与文本、可选语音发送至 EX。不再往聊天主模型提示词中塞动作列表，也不要求主回复携带 l2d 标签。使用核心已配置的模型提供商；判断失败回退心情映射，单次最多等待 120 秒。

每个方案新增“给 LLM 的动作与表情含义”文本框。读取模型后自动为全部资源补齐 `完整名称:`，一行一个，用户在冒号后填写含义，例如 `ui_motion_body:motion_000:生气时抱臂`。动作键本身含冒号，完整键必须保留。重复刷新保留已填写内容，补充缺失名称。切换模型后保留旧说明避免误删，LLM 只能从当前候选中选择；可手动清理旧行。保存设置并应用后运行时生效。配置生成直接使用当前编辑框中尚未保存的含义和映射。

“用 LLM 生成 JSON 预览”现在有局部请求进度、成功和失败提示；缺少描述、无真实模型、模型请求失败、无效 JSON 或未知资源名称均明确提示。配置生成可在镜像插件停用时使用，不启动后台宿主。首次升级需重启核心，以加载 editor_entry 配置编辑入口及新的宿主判断流程。


## LPK 自适应转发（更新）

LPK 是容器，既可能是单个主模型，也可能包含主入口、服装和辅助子模型。本插件按解包内容识别，不假定所有 LPK 都需要转发：

- 普通 JSON 与没有子模型的 LPK 入口保留原动作和表情调用方式。
- 对 LPK 中从入口 Command/PostCommand 的 add_submodel/change_model/change_cos 可达的子模型，生成主入口动作转发。动作使用 start_mtn 子模型ID 分组:名称；表情在子模型中生成 clear_exp/set_exp 包装动作，再由主入口 start_mtn 转发。不会对不相关文件生成转发。
- 缺失子模型 ID 时在解包副本中生成 ID；重复 ID 的子模型跳过并报告警告，不冒险修改现有指令指向。
- 原生主入口动作、表情仍可使用，转发名称以“子模型ID/原分组:原动作名”或“子模型ID/原表情名”区分，映射、LLM、测试按钮共用同一目录。转发表情通过 13200 执行，不使用主入口 expId。
- 解包后默认选主入口。也可在“解包模型 / 服装”选择具体服装缩小列表（大型包建议如此选择，减少 LLM 上下文），此时仍通过主入口调用，而不是改为直接对子模型发 ExAPI。

关键步骤：重新解包 → 选择主入口或具体服装 → 点击“将所选 JSON 加载到 EX（替换当前槽位）” → 测试 → 调整映射名称并保存。加载按钮会自动解析到解包主入口，只替换已配置槽位，EX #3 对应 model_id=2。EX 原工坊 LPK 不包含生成的转发动作，必须加载新的解包入口，单独重载插件无效。旧解包目录不会原地修改，请重新导入生成。

子模型必须当前已加载；转发不会强制换装。切换到对应服装后再播放该服装的动作表情。生成的 .bandori.json 保存可供插件读取的路由，须与模型放在一起；修改主入口后校验会提示重新解包。本实现已验证生成结构和指令，但尚未完成真实 EX 播放联调。


## 独立模型事件监听测试

双击 `watch_events.cmd`，默认直连 EX 10086；无需启动核心或启用插件。也可从 EX 托盘“运行”启动该 CMD，接收 EX 传入的端口。与 connect.cmd 可同时运行。若需要经过中继，从 Bandoribot 目录执行：

```powershell
plugins/live2dviewerex/watch_events.cmd --url ws://127.0.0.1:10087/api
```

只发送 10000 注册监听、退出前尽力发送 10001 取消注册，不改变模型动作或服装。收到的每条文本报文保留原文与解析字段（包括未知消息和未知事件类型），二进制报文保存十六进制。连接、注册回应、断线重连、手动标记和停止计数都会记录；每 10 秒写入状态，即使没有通知也有记录。断线自动重连重新注册，断线期间事件无法补回；5 秒没有 10000 回应会明确提示注册未确认。

测试步骤：启动并确认收到 10000 回应 → 控制台输入“准备换装”并回车 → 在 EX 切换衣装后等待十秒 → 输入“已换装，尚未点击角色”并回车 → 点击角色身体 → 输入“已点击角色”并回车 → Ctrl+C 结束。这样可区分换装本身与点击产生的 10002 通知。程序不把 modelId 变化自动解释为衣装变化。

日志默认保存在 `data/live2dviewerex/event-logs`，同名 .log 便于查看，.jsonl 便于程序分析，均 UTF-8 且每行立即刷新；控制台会打印绝对路径。时间明确使用 UTC+8。可使用 `--log-dir` 指定目录、`--duration 120` 自动监听 120 秒。请保留整份日志中的连接和注册记录，以免把“没连上”误认为“换装没有通知”。


## 已解包模型列表恢复

设置页打开时会根据方案保存的 model_path 查找所属解包目录中的 unpack-report.json，恢复“解包模型 / 服装”列表并选中已保存的 JSON；刷新页面或重启后无需重新解包，旧解包目录也兼容。每个方案分别恢复自己的列表。修改或切换服装后仍需保存设置并应用，才能保留新选择。

若资源被手动删除，会提示缺失并保留原路径，不自动切换到其他服装。普通 JSON 没有解包清单时不填充服装列表，动作表情读取照常工作。


## EX 动态端口与测试错误提示（更新）

默认开启 ex_auto_port：当 ex_url 保持默认本机 10086 地址时，每次连接前优先从 EX 安装目录 bin/app_port 读取实际端口（可为 34644 等动态端口）。可在 ex_install_path 填写 EX 安装目录或 bin 目录；留空从 Steam 注册表与库目录发现。填写自定义端口或 connect.cmd 中继 10087 时遵循填写地址；使用 LuvPet 等其他服务时可关闭自动端口。若发现的端口文件已过期，仍会明确报告目标地址连接失败，不把传输当作播放确认。

网络连接失败、超时、握手失败现在显示 EX 地址与异常类别；文件不存在和文件权限问题分别提示，网络错误不再显示“文件读写失败”。测试仍使用已保存应用的槽位编号，EX 第 3 槽对应 model_id=2。


## 大型 LPK 的保存行为

含义框仍完整显示全部动作表情名称，但保存及 LLM 配置生成只提交填写了含义的行，空白的“名称:”行会在下次读取模型时自动补齐。因此大型包无需将数千条空白名称重复存入配置。保存按钮旁显示校验、保存、成功或失败状态，失败保留当前编辑内容；成功也保持卡片展开和新增方案的编辑位置。含义配置上限提高到 1,000,000 字符，超限时接口返回具体字段提示。


WebUI 设置通过 manifest 的 `web_ui` 扩展挂载，界面与样式位于 `web/ui.js`、`web/style.css`。停用时仍可编辑、解包和测试；保存与启停使用通用插件接口，无需向核心 app.js 添加 EX 专用代码。
