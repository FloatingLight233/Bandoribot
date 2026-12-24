# Irodori-TTS 使用与开发指南

所有核心共用插件设置。先在 WebUI 配置服务和音色，保存并启用插件。仅使用可信的本机 Python 环境、项目和权重。

## 服务

选择 [原版](https://github.com/Aratako/Irodori-TTS)，填写项目根目录。服务固定使用 BandoriBot 本体的 Python，旧版 Python 路径配置不再生效。选择设备后点击“补全环境”，后台使用本体虚拟环境的 pip 安装推理依赖并检查导入。CUDA 模式缺少匹配的 PyTorch 时安装 cu128 版本，CPU 模式可复用 CUDA 版。各核心共用安装任务，日志见 data/irodori_tts/install.log。浏览器 webkitdirectory 仅提供相对路径，选择时在机器人项目的上级目录或已填路径的同级目录查找同名项目。其他位置请填写绝对路径。无需上传模型。

插件随包携带 G:\Repository\irodori\api\api.py 的副本，启动时用 IRODORI_ROOT 注入原版项目，限定本机回环地址。首次合成按需加载。加载优化对应 fast_load，CUDA Graph 仅 CUDA 且至少 8 步生效。设备、精度、步数、随机种子、Codec 路径和优化开关在公共设置。 [RSVK](https://github.com/HELPMEEADICE/Irodori-RSVK-TTS-v5-Small) 直接使用编译版服务。

## 音色

新增、编辑或删除配置，选择默认配置。跟随人设时按当前回合的人设名匹配同名配置，未匹配使用默认配置。每个请求独立选择权重和音色。以下是本机路径示例。

- 项目 G:\Repository\chatbot\Irodori-TTS-main
- v5 模型 models/Irodori-TTS-v5-Small/model.safetensors
- LoRA 目录 G:\Repository\chatbot\irodori\checkpoint_0003000
- 合并模型 G:\Repository\chatbot\irodori\hoka-natsume-1000\model.safetensors
- Codec models/Semantic-DACVAE-Japanese-32dim/weights.pth

相对模型路径以原版项目为基准。LoRA 模式使用 v5 与适配器目录，合并模式仅用合并权重。音色选择 voice_caption（日文声音描述）或 ref_voice（参考音频路径），二选一。

## 回复与调度

公共设置中的翻译开关默认开启。关闭时仅朗读通过日文检查的原文。翻译选择主回复结构化日译或独立模型后翻译。情绪选择主回复日文描述、原有情绪标签、自定义日文或独立模型后判断。两个后处理模型在公共设置选择。启用翻译时只朗读日译，日译缺失或未通过日文检查时跳过音频，保留聊天正文。纯汉字短句也可能被跳过。

同一工作区各核心共用服务，串行提交完整的权重与推理参数。用核心和回合隔离 WAV，按回合等待音频。发送端优先使用 Irodori，避免同时启用多个语音生成插件。排查时先检查 Python、模型文件、端口、服务日志和日译结果。

## 本机运行

LoRA 目录需要包含 adapter_config.json 和 adapter_model.safetensors。也可粘贴该 safetensors 文件的路径，插件会读取其父目录。LoRA 路径留空时单独使用 v5。翻译与情绪模型可分别选择各核心路由的主回复或辅助角色。无情绪标签时采用平静语气。日文检查使用假名、字符范围和常见简体字过滤，无法识别所有混合语言或判断译文语义。

服务在第一次合成时启动，最后一个核心停止时关闭。工作区进程内共享队列，独立进程占用同一端口时拒绝连接。日志位于 data/irodori_tts/service.log，多核心音频位于 data/irodori_tts/cores/<核心ID>/audio，最新索引在同级 latest.json。NapCatQQ 开启“发送语音（Irodori-TTS / GSV）”，并在双方放行目标会话。NapCatQQ 仅填号码，语音插件填写完整会话 ID。通道和会话须同时匹配。通道填 `web`、`napcatqq` 等，会话填 `web:xxx`、`napcatqq:group:123`、`napcatqq:private:456` 等。用逗号或空格分隔，留空禁用，`*` 全部启用，`!` 排除优先。例如 `*, !web:xxx` 允许除该聊天室外的所有会话。开启「允许所有私聊」时，私聊无需单独列出，仍受通道和排除项限制。只填指定群会话即可同时允许全部私聊和这些群。LuvPet 沿用其语音发送开关。
默认服务端口为 18765。旧配置与管理端口冲突时，插件运行期间自动改用 18765，若管理端口为 18765 则使用 18766。
补全环境时，进度条显示当前安装包的下载量和百分比。解析、构建、安装、验证及下载总量未知时显示活动进度条。切换核心或重新打开设置后会继续显示同一后台任务。
含假名的日语可保留拉丁字母与数字。主回复日译缺失或不合格时，额外调用后翻译模型一次，仍不合格则跳过。补译时可同时补齐缺失或无效的主回复情绪描述，仍无效时改用情绪标签。

公共设置中的 Seed 留空时，每次合成随机选择种子。填入 0 至 2147483647 的整数可固定初始种子。原版和 RSVK 共用此设置，已有的固定值会保留。

“检测音高并在过低时重试一次”默认关闭。开启后仅在参考音频模式下生效。插件缓存参考音频的中位音高，文件更新后重新分析。生成音频的中位音高不足参考的一半时，种子加一重试一次，仍异常则跳过语音。
Windows 自动启动服务时打开独立的 Irodori-TTS 终端，同步写入 service.log。手动关闭终端后，下次合成会重新启动服务。

## RSVK 模式

- Rust 编译路径填写 G:\Repository\irodori-both 或其中的 irodori.exe。资源目录填写 G:\Repository\chatbot\Irodori-TTS-main，作为模型、Codec 和参考音频相对路径的基准。两项也可填写绝对路径。
- 后端选择 CUDA 或 Vulkan。设备编号从 0 开始。在编译目录运行 .\irodori.exe devices 查看各后端的设备顺序。本机 CUDA 0 和 Vulkan 0 都是 RTX 5070 Ti，Vulkan 1 是 AMD Radeon 610M。Vulkan 仍使用显卡。
- 每个音色单独选择 v5 或合并。两者均需 model.safetensors 及同目录的 tokenizer/tokenizer.json 和 tokenizer/tokenizer_config.json。Codec 使用 weights.pth。可填写文件或所在目录。原版的独立 LoRA 不会在 RSVK 中应用，需要先合并权重。
- 首次合成自动打开独立终端。工作区共享进程及队列，切换模型、Codec、程序、设备、后端、精度或端口时重启。仅更换音色参考、情绪、步数和种子时复用进程。运行配置写入 data/irodori_tts/rsvk.yaml，不改编译目录的 config.yaml。
- 服务监听本机，使用 /healthz 和 /v1/irodori/synthesize。RSVK 输出显示在终端，原版的 Python 补全环境、加载优化、CUDA Graph 和 Codec 精度不适用。
