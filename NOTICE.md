# NOTICE / 许可、版权与出处

## 1. 项目与代码许可

本项目代码以 **GNU General Public License v3.0（GPL-3.0）** 发布，完整条款见 [LICENSE](LICENSE)。

## 2. 人设文本来源

| 内容 | 来源 | 本项目中的使用 |
|---|---|---|
| `personas/hoka/` 下的人设文本 | [MashiroPet](https://github.com/mashirok015-eng/MashiroPet) | 和泉朋花人设；整理为正文、soul 文本、结构化单元及加载配置 |

人设来源依据本项目维护者提供的信息。MashiroPet 采用 GPL-3.0，其版权与来源说明见上游 [NOTICE.md](https://github.com/mashirok015-eng/MashiroPet/blob/main/NOTICE.md) 和 [LICENSE](https://github.com/mashirok015-eng/MashiroPet/blob/main/LICENSE)。原始文本的版权归原作者及相关权利人所有；本项目对文本的整理和适配不改变原始内容的权利归属。

MashiroPet 的 NOTICE 将其角色档案文本来源标注为 [BandoriPet](https://github.com/HELPMEEADICE/BANDORI-PET-REV)。本项目未将所有人设文件逐一对应到上游具体版本或提交。

## 3. 第三方软件与外部服务

核心 Python 依赖以 `pyproject.toml` 为准，插件的依赖与运行方式以各插件目录为准。

| 项目 | 许可 | 用途 |
|---|---|---|
| [LuvPet](https://github.com/jiangyunxi222/LuvPet-Windows) | - | `luvpet` 插件的桌宠联动对象 |
| [NapCatQQ](https://github.com/NapNeko/NapCatQQ) | - | `napcatqq` 插件通过 OneBot 接口连接的 QQ 服务 |
| [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) | [MIT](https://github.com/RVC-Boss/GPT-SoVITS/blob/HEAD/LICENSE) | `gptsovits_voice` 插件调用的语音合成服务 |
| [Irodori-TTS](https://github.com/Aratako/Irodori-TTS) | [MIT](https://github.com/Aratako/Irodori-TTS/blob/HEAD/LICENSE) | `irodori_tts` 插件对接的语音合成服务 |
| [Irodori-Rust](https://github.com/HELPMEEADICE/Irodori-Rust) | [GPL-3.0](https://github.com/HELPMEEADICE/Irodori-Rust/blob/HEAD/LICENSE) | `irodori_tts` 插件对接的 Rust 语音合成服务 |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | [MIT](https://github.com/SYSTRAN/faster-whisper/blob/HEAD/LICENSE) | `asr` 插件使用的语音识别组件 |
| [XcBot](https://github.com/Qzy327422/XcBot) | - | 主动回复设计参考

以实际使用版本的上游声明为准。

上述软件、依赖、模型权重及其附带素材分别适用各自许可证或使用条款。本项目的 GPL-3.0 声明不替代其条款，也不授予第三方资产的额外使用权。

## 4. 角色与素材版权

BanG Dream! 相关角色及乐队设计、立绘、Live2D 模型、贴图、动作数据及语音的版权归 Bushiroad、Craft Egg、BanG Dream! Project 等相应权利方所有。本项目以同人交流与技术研究为目的，与这些官方实体无任何关联。

所需角色模型、参考音频和模型权重由使用者自行准备，并确认各项素材的授权范围；不得将代码的 GPL-3.0 许可理解为对角色素材或音色的授权。素材可能附带个人同人使用、禁止商用或禁止再分发等独立限制，这些限制不构成对 GPL 代码的额外限制。

## 5. AI 生成内容

对话由使用者配置的模型生成，不代表本项目作者、上游作者或角色官方的观点。语音合成所用音色、输入素材及生成内容的使用应遵守相应授权和适用规则。

感谢 MashiroPet、BandoriPet、XcBot、LuvPet、NapCatQQ、GPT-SoVITS、Irodori-TTS、Irodori-Rust 及其他依赖项目的作者与贡献者。
