# GPT-SoVITS 语音生成插件

## 原生 GSV 接口

本插件直接使用纯净 GPT-SoVITS 自带的 api_v2.py，不携带服务包装器，不修改 GSV 源码。所有语音请求使用 POST /tts。

配置填写一对模型路径时，先依次调用 GET /set_sovits_weights?weights_path=...、GET /set_gpt_weights?weights_path=...，成功后才合成；任一步失败则不发布音频。两个模型路径都留空表示使用服务当前已加载的模型，不能只填写一个。插件用本实例的合成锁串行执行模型选择和整段合成。原生接口切换的是全局模型状态，不提供跨客户端事务隔离；建议为机器人单独运行一个 GSV 实例。切换失败可能留下部分已切换状态，修正模型配置后重试。

## 安装与本机启动

V2 加载本目录插件，不与旧项目或工作区共享副本同步。相对路径按 BandoriBotV2 根目录解析；可用 BANDORIBOTV2_ROOT 显式覆盖。

迁移保留本地/远程服务、语音配置管理、同轮翻译、音频索引及 expression:gsv_audio 能力。默认频道包含 web、cli；WebUI 私聊测试还需填写用户白名单或打开“允许所有私聊”。旧项目配置、数据库和音频不会自动导入，请在 V2 插件页配置并启用。

当前 V2 没有 QQ/L2D 音频消费插件；本插件负责生成 WAV，Web 聊天不会因此自动播放。消费端可按下文能力接口等待音频。

目录包含 manifest.yaml、plugin.py、host.py、config.schema.json、README.md 和 tests。在 WebUI 启用插件，填写 gsv_path（GSV 安装根目录）、gsv_python（默认 runtime/python.exe）与 api_url（默认 http://127.0.0.1:9880/tts）。

本机自动启动由 host_entry 生命周期管理，执行：

```text
<GSV Python> <GSV根目录>/api_v2.py -a 127.0.0.1 -p 9880 -c <插件输出目录>/server/tts_infer.yaml
```

推理配置优先使用明确填写的 gsv_config_path，否则查找 GSV 根目录的 tts_infer.yaml 或 GPT_SoVITS/configs/tts_infer.yaml。启动时复制到插件数据目录，原生服务的配置保存写入该副本。Windows 显示独立 GSV 控制台，并将 Python 输出同步写入 gsv_service.log；其他平台输出写入同一日志。已有监听端口或存活的启动进程会复用，不重复启动。关闭 auto_start_gsv 可连接手动启动的服务。

停用或重载插件会取消旧合成任务和清理定时任务，已运行的 GSV 进程保留。升级后请关闭旧服务，再启动原生 api_v2.py 或让插件自动启动。现有配置里的 API 地址应改为 /tts 或 API 根地址，推理配置应指向原生有效配置。

## IP 连接与跨机生成

API 地址示例：http://192.168.1.100:9880/tts。非回环地址自动使用远程模式，不会启动本机 GSV，gsv_path/gsv_python/gsv_config_path 不用于远程启动。

服务机器在 GSV 安装根目录运行：

```powershell
.\runtime\python.exe api_v2.py -a 0.0.0.0 -p 9880 -c GPT_SoVITS/configs/tts_infer.yaml
```

放行可信内网/VPN 的 TCP 9880。客户端地址填写服务器实际 IP，不能填写 0.0.0.0。GSV HTTP 请求直接连接目标，不读取系统代理。

远程模式的模型和模板音频路径属于 GSV 服务机器，按原样发送，不上传文件，不拼接机器人本机路径。模型可填 GPT_weights/voice.ckpt、SoVITS_weights/voice.pth；模板可填 reference/voice.wav、D:/GSV/reference/voice.wav 或 /srv/gsv/reference/voice.wav。文件必须事先放在服务端。返回 WAV 下载并保存到机器人本机 output_dir。

本机模式下，gsv_path/output_dir 相对 BandoriBotV2 根目录解析；gsv_python/gsv_config_path/模型路径相对 GSV 根目录；模板音频按 BandoriBotV2 根目录解析。绝对路径亦可用。

## 语音配置与会话过滤

WebUI 的“语音配置管理”集中提供 GPT 模型、SoVITS 模型、模板音频、模板文字和语种五项输入，不再在通用设置里重复显示。展开配置可修改名称和参数，支持新增和删除；“当前启用的配置”下拉框选择实际使用的一条。通过“当前使用的配置”选择，保存设置后下一轮生效。名称不能为空或重复，至少保留一条。active_profile/voice_profiles 是对应存储字段；active_profile 必须选择 voice_profiles 中存在的配置；只支持命名配置。

channels 填 RawInput.channel 标识，以逗号分隔，例如 napcatqq,l2dviewerex,web,cli；星号允许所有频道。群聊仍需 whitelist_groups，空白代表不允许任何群。私聊由 allow_all_private 或 whitelist_users 决定。服务运行不代表当前会话允许生成语音；日志会记录过滤和排队原因。

## 主回复与语音翻译

启用 translate_enabled 后，插件通过 prompt.compile 的后置 Hook，在 system 末尾追加输出协议，在最后一条 user 消息末尾追加格式提醒。通过通用 PromptPacket.generation_params 将 response_format={"type":"json_object"} 传给主模型 API。字数预算处理先于协议拼接；后置预算检查超限会报错，不静默裁切。

模型预期同次返回：

```json
{"reply":"你好","voice_translation":"こんにちは"}
```

llm.invoke 返回时拆分，只有原文进入校验、Web/QQ 正文和聊天历史，译文按 turn_id 暂存供当前语音任务使用。目标语种由 translate_language 决定。翻译只使用同轮主回复，配置中没有独立翻译 API 字段。

JSON 模式不保证译文字段有效。无译文时回退原文；JSON 字符串会解包；损坏结构尝试恢复完整 reply，无法恢复时显示错误提示并跳过语音。校验或其他插件改变正文后，不使用不匹配的译文。命令回复绕过翻译协议。

如需设置回复字数限制，请注明“仅限制原文”，以免影响附加输出。WebUI 的 user.md 编辑处也显示此提示。协议本身不自动改写字数限制。

诊断日志包含协议位置、长度、目标语种、模型请求的结构化参数和译文提取情况，不记录完整人设或完整模型响应。修改核心 generation_params 接口后须重启核心。

## 音频保存与交接

多段文本按换行逐段请求非流式 WAV，关闭分桶并使用 batch_size=1，顺序合并 PCM，重新写入单一 WAV 头。任意一段失败时不发布半成品。合成前可清理 Markdown、音乐符号等非朗读内容。

默认 output_dir 为 data/gptsovits_voice，包含 audio/*.wav 和同名 JSON、latest.json、latest.txt、latest-absolute.txt、latest-relative.txt、by_conversation 索引、conversations.json、index.jsonl，以及插件/服务日志和 PID。生成记录保留原文、语音文字、翻译状态、模型和配置名、音频时长、本机路径及服务信息。远程模板路径不会伪装成本机绝对路径。

插件提供 expression:gsv_audio 能力，工厂返回当前实例：

```python
provider = ctx.capability('expression:gsv_audio')()
try:
    record = await provider.wait_audio(turn_id, timeout=600)
except Exception as exc:
    if getattr(exc, 'code', None) == 'service_not_started':
        # 消费者记录“GSV 服务未启动”，或继续发送文字。
        record = None
    else:
        raise
```

wait_audio：服务端口不可连接时立即抛出 ServiceNotStartedError，code=service_not_started，消息为“GSV 服务未启动”；可连接但该回合未排队或被过滤时返回 None；成功返回音频记录。等待超时抛出 TimeoutError，不取消合成。TCP 可连接不保证模型已就绪。

release_audio(record) 删除验证通过的音频、配套记录和仍匹配的索引；discard_audio(turn_id) 可清理晚到结果。NapCatQQ/LuvPet 等消费者读取音频并发送后可释放；其他消费者需要保留时应另存副本。index.jsonl 是历史审计，不是实时文件队列。能力不存在表示插件整体未加载/启用，区别于服务未启动。

## 自动清理

开关 auto_cleanup_audio 默认关闭；audio_retention_minutes 默认60，范围1–43200分钟。开启后宿主启动时及每分钟检查本机生成目录。按生成或最近使用时间计算；wait_audio 成功或 touch_audio(record) 刷新最近使用时间，并提供10分钟消费保护期，长时间使用可续期。

直接读 WAV/latest 的消费者需主动调用 touch_audio 才能记录使用，不依赖文件访问时间。仅清理有有效插件记录的过期 WAV 和 sidecar，跳过符号链接和无效/外来文件，保留较新索引，不操作远程模型和模板。关闭定时清理不影响消费者主动 release_audio。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest plugins/gptsovits_voice/tests -q -p no:cacheprovider
```

先确认原生服务可达、模型配套、模板实际可读，再在允许频道/白名单会话测试。HTTP 404 检查原生路由和代理前缀，模型切换错误检查 gsv_service.log，缺少译文检查核心结构化请求日志。

## 插件内 WebUI 扩展

配置界面由 manifest 的 web_ui 声明挂载到 settings，前端和样式均位于本插件 web/，不修改核心 WebUI。停用时也可管理配置。界面提供语音配置新增、编辑、重命名、删除和启用选择，其他语音设置在同一界面保存。挂载时临时隐藏本插件卡片的默认表单，卸载时恢复；保存使用核心通用 /plugins 配置接口。配置与资源变化会按核心机制重新挂载。

原生 API 返回失败时，插件日志保留 message/Exception/detail 的有限长度信息。例如 `tts failed; ...wav not exists` 表示模板路径在 GSV 服务机器上不存在，需修正当前语音配置的模板路径；不是所有 HTTP 400 都是模型加载失败。


### 核心翻译结构恢复

核心回复使用 reply/voice_translation 对象。解析兼容正文字符串内未转义换行、对象外围说明/代码围栏，以及单元素对象数组；译文损坏时仍可提取完整 reply 并回退原文合成。无法取得完整 reply 时，不猜测或发送截断内容，也不再发送「回复生成失败，请重试。」占位消息；返回空正文，由核心校验终止回合，避免主动调度把错误提示当作成功回复。日志记录回合 ID、正文字符数、finish_reason、completion_tokens，不记录原始正文。可依据 finish_reason=length 排查模型输出截断；普通非结构文本继续保留。

## 与其他 JSON 输出插件协作

启用的插件提供 `expression:reply_json` 时，GSV 在本轮允许翻译后通过 request_field 请求 voice_translation，交由共享协议统一拼接和解包；原文仍走核心校验，译文仅在原文匹配时使用。NapCatQQ 已实现该通用协议，QQ 动作与翻译可并列输出。该能力不存在时（例如 NapCatQQ 停用），GSV 保留原有独立 JSON 翻译流程；GSV 停用或本轮不需要翻译时不贡献任何字段。其他插件需主动接入该接口，不自动兼容未知私有 JSON 格式。启用 QQ JSON 动作会要求 JSON 输出，即使 GSV 自身 force_json_output 关闭。

## 当前配置约束

仅支持 voice_profiles 命名语音配置及非空 active_profile。顶层模型、模板字段及独立翻译 API 字段均已删除，加载器会拒绝这些字段。所有本机相对路径仅按说明中的单一根目录解析，不再尝试插件目录或工作目录。插件间的共享 JSON、GSV 音频和 ASR 接口保持当前版本契约。

自动启动使用内置 Python 的 -I -u 参数，按整合包方式为子进程添加 runtime 到 PATH。Numba 缓存固定放在本插件 server/numba-cache，避免在 GSV 安装目录写缓存。宿主检测服务退出并记录十进制/十六进制退出码，清理失效 PID；不会只留下闪退窗口。

服务子进程的 TEMP、TMP、TMPDIR 固定指向 server/tmp，启动前检查可写性，不继承宿主不可用的系统临时目录；不修改系统或机器人进程的环境变量。


启用 `follow_persona_profile` 后，使用核心解析后的具体人设名称匹配同名 GSV 配置（包括默认人设）。没有同名配置时，沿用本核心上次成功合成的配置；本次运行尚未成功合成时使用 `active_profile`。匹配结果随回合记录，回退配置在任务实际执行时确定。各核心分别维护合成配置历史，共享服务的模型切换与整段合成通过共享锁串行执行，避免其他核心中途切换模型。
