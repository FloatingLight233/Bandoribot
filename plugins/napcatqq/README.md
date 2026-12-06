# NapCatQQ WebSocket 插件

包含 SDK 插件 `plugin.py` 与独立输入适配器宿主 `host.py`。插件入口只导入 `core.contracts`；宿主作为应用组合入口使用 `Application`、`create_app`，不由插件加载器执行。没有修改核心、数据库结构或现有配置文件。

## 启动

1. NapCat 中开启 **OneBot 11 正向 WebSocket 服务端**，使用同时提供事件和 API 的连接地址，例如 `ws://127.0.0.1:3001`。事件消息格式推荐 array。支持 CQ 字符串兼容解析。
2. 保持目录为 `Bandoribot/plugins/napcatqq`。在现有 WebUI 的插件页启用 `napcatqq`，填写 WebSocket 地址及 Token 的环境变量名，选择 `vision_provider`（核心模型配置中支持视觉输入的提供商 ID）。模型密钥沿用核心配置，不另存副本。
3. 停止原来的 Bandoribot HTTP/CLI 进程，从 Bandoribot 根目录启动此宿主。它运行完整核心和 WebUI，不要让两个进程同时使用同一个聊天数据库。

```powershell
$env:NAPCAT_TOKEN = '你的 NapCat Token'
.\.venv\Scripts\python.exe plugins/napcatqq/host.py --port 8080
```

WebUI 地址为 `http://127.0.0.1:8080`。可通过 `--root`、`--config`、`--port` 指定应用根目录、配置和端口。仅启用插件而仍使用原来的 HTTP 入口不会建立 QQ 输入连接，这是当前 SDK 没有输入注册与生命周期接口所决定的。

也可手动合并以下配置至现有 `config.yaml` 的 `plugins` 字段（请保留其他插件）：

```yaml
plugins:
  napcatqq:
    enabled: true
    config:
      ws_url: ws://127.0.0.1:3001
      token_env: NAPCAT_TOKEN
      trigger_words: [真白]
      at_wake: true
      poke_wake: true
      poke_cooldown: 8
      quote_reply: true
      at_reply: false
      poke_reply: false
      image_limit: 1
      vision_provider: your-vision-provider-id
      persona: 默认人格
      groups: |
        123456789
        987654321
      users: ''
```

本次交付没有自动写入上述配置或连接你的 QQ。大部分开关保存后下一条事件生效；地址和 Token 更新在下一次重连时生效，重启可立即应用。

## 行为

- 群聊沿用核心人格触发词、前缀等规则，也支持额外 `trigger_words`、@机器人和戳机器人。私聊沿用直接响应规则。核心 `trigger.silent` 仍有最高优先级。
- 戳一戳仅响应目标为机器人本人的通知，默认同一会话同一用户冷却 8 秒。机器人自身消息被忽略；缓存最近 4096 条消息去重。
- 文本回复经过完整 S0–S10、人格、模型、SafetyGate、发送与提交。QQ 用户以真实 QQ 号进入核心身份体系，群与私聊会话隔离；远端调用不获得本地管理员或自动批准工具的权限。
- 默认引用触发消息；可开启回复时 @发言者、回复时戳发言者。模型输出的 CQ 字符串始终作为普通文本发送，不隐式执行动作。
- 图片窗口从最近一次显式唤醒的消息起，按接收顺序累计（最多 20 张），默认仅选择第 1 张。新唤醒重置窗口；窗口按群/私聊隔离，仅保存在内存中。人格名或前缀唤醒在核心作出决定时重置窗口。
- 图片在核心决定回复后才调用所选视觉模型，描述以带来源和可见范围的上下文传入聊天模型。视觉模型与聊天模型可分别选择；未配置视觉模型或解析失败时保留正常文字回复，并在控制台记录错误类型。应选用能访问 QQ 图片 URL 的视觉服务；无 URL 时尝试 `get_image` 获取，不读取 NapCat 本地文件。
- 图片窗口为当前启动后的实时消息；不会下载启动前的群历史、展开转发消息或追溯引用消息中的图片。图片到达后仍需满足核心唤醒规则才会回复。
- 有界事件队列串行处理 QQ 消息，避免同一会话回复乱序；模型较慢时其他会话也会排队。断线自动重连，发送超时或结果不确定返回 `unknown`，不自动重复发消息。
- `groups` 和 `users` 在设置页为普通多行文本框，每行一个群号或私聊对象 QQ 号，留空表示不限制。兼容旧版 JSON 数组配置，打开设置页会转为换行文本，保存后使用新格式。
- `persona` 下拉框实时列出当前人格 ID；默认的“默认人格”直接跟随核心默认人格设置。指定人格只作用于 QQ 通道，不修改全局默认、其他通道或已有会话绑定；QQ 通道以此插件选择为准。
- 控制台记录收到的群号、群名（事件提供时）、发言者群名片或昵称、QQ 号、消息 ID 和正文。未提供名称时显示“未知”，号码仍然显示。收到的消息在白名单过滤和去重之前记录，便于排查未触发原因。发送日志包含目标会话、消息 ID、引用、@及正文，戳一戳单独记录；发送未确认时明确标记。图片、音频只显示类型，不打印 URL 或 base64；消息中的换行转义为 `\n`。

## 后续发送插件接口

宿主持有的 `NapCat` 实例提供以下异步接口，可供后续宿主集成或依赖注入使用；当前没有向模型暴露任意 OneBot API 工具：

```python
await adapter.send_segments('group', '群号', [
    {'type': 'reply', 'data': {'id': '消息ID'}},
    {'type': 'at', 'data': {'qq': 'QQ号'}},
    {'type': 'text', 'data': {'text': '你好'}},
])
await adapter.poke('group', '群号', '目标QQ号')
await adapter.send_media('private', 'QQ号', 'base64://...', kind='record')
await adapter.send_media('group', '群号', 'https://example.com/a.png')
await adapter.send_media('group', '群号', 'https://example.com/a.gif', emoji=True)
```

`file` 支持 NapCat 接受的 URL、base64 或 NapCat 可访问路径。`record` 只负责发送已经生成的音频，不负责 TTS。表情图片使用 image 段 `sub_type=1`；实际显示受 QQ/NapCat 版本影响。

协议参考：[NapCat API 文档](https://napneko.pages.dev/develop/api/doc)。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest plugins/napcatqq/test_napcatqq.py -q
```

覆盖触发词、@、CQ/array 输入、目标戳一戳、冷却、消息去重、引用/@/戳回复、音频与表情接口、API echo、发送超时不重发，以及模拟聊天模型和视觉模型下的核心完整回合。测试使用临时数据库和配置，不连接真实 QQ 或真实模型。
