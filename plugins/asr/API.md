# ASR 接口

## HTTP 编辑器接口

`POST /api/v1/plugins/asr/editor`，`Content-Type: application/json`。

沿用 Bandoribot 现有同源、localhost Host 限制；本插件不新增匿名局域网入口。另一台设备应通过受保护的同源反向代理／隧道访问现有服务，正确保留受信 Host；不要为了音频输入放开核心边界。远程麦克风录制和设备选择由客户端负责。

响应成功返回 JSON 对象；操作失败返回 `{ "status": "error", "code": "…", "error": "可读提示" }`，HTTP 可能仍是 200，因此调用方必须检查 `status`。核心同源、格式或请求体限制还可能返回非 200。

| operation | 参数 | 返回/用途 |
| --- | --- | --- |
| status | 无 | active、dependencies、model_loaded、device、fallback_reason、mode、paused、pause_sources、playbacks、pending、job、error、last_text |
| install | 无 | 后台安装当前 Python 环境依赖；停用时也可调用 |
| download | 无 | 下载已保存配置所选模型；停用时也可调用 |
| devices | 无 | `{devices:[{id,name,channels}]}`，主机音频输入设备 |
| start | mode: manual/continuous；owner: 非空控制标识；test: true/false | 开始主机录音，需启用插件、依赖就绪；test=true 无需目标会话，只记录转写结果，绝不提交聊天 |
| heartbeat | owner | 对本控制方录音续期，建议每 2 秒调用 |
| stop | owner；submit: true/false | 停止本控制方录音；manual + true 提交录音，其余默认丢弃当前录音片段 |
| transcribe | audio_base64；request_id 可选；language 可选 | `{request_id,text,status:ok/empty,device}`，**只返回文字，不提交聊天** |
| pause | owner；reason 可选 | `{token}`，只暂停持续监听 |
| resume | token | `{released,paused}`，仅释放该令牌，不主动开启任何模式 |

安装／下载返回后轮询 `status.job`：idle、running、done、failed。配置字段在插件 schema 中，先用现有 `/api/v1/plugins` 保存配置再运行操作。运行时不接受任意安装命令、下载 URL 或远程文件路径。

测试模式通过 `status.capture_test` 标识，`status.test_results` 返回最近 50 段 `{text,status,time}`。开始新测试清空旧结果；两种测试模式与正式录音互斥。测试同样需要 owner 心跳，离开页面或超时停止。手动测试停止时指定 submit=true 表示转写到测试结果，不表示发送聊天。

聊天室启动录音可传 `target_key`（完整会话键）覆盖插件配置，只影响本次录音，不写配置。`operation=route` 携带 owner、target_key 可切换本控制方正在运行的正式录音目标，保持录音模式并丢弃旧片段及迟到结果；不抢占其他控制方，不影响测试录音。「跟随聊天室」由前端在打开会话时调用 route 实现。status.capture_owner 用于识别控制方。

## 远程音频转写示例

支持 PyAV 可解码的音频容器，如 WAV、MP3、OGG；优先使用单声道 16kHz PCM WAV。原始二进制最大 1 MiB（Base64 后约 1.4 MB），整个请求还受核心 2 MiB 限制。主机和远程音频每段最多 30 秒，解码超过上限返回 audio_too_long；客户端应先切成短段。暂不提供流式 WebSocket 或部分识别结果。

```python
import base64
import requests

audio = open('speech.wav', 'rb').read()
response = requests.post('http://127.0.0.1:8765/api/v1/plugins/asr/editor',
    json={'operation': 'transcribe', 'request_id': 'message-42:segment-1',
          'language': 'zh', 'audio_base64': base64.b64encode(audio).decode('ascii')},
    timeout=180)
response.raise_for_status()
result = response.json()
if result.get('status') == 'error':
    raise RuntimeError(result['code'] + ': ' + result['error'])
print(result['text'])
```

端口请替换为实际 Web 服务端口；示例 requests 仅是客户端选择，不是插件依赖。`request_id` 原样返回用于关联，最长 128 字符，**不提供幂等缓存**；调用方负责去重和维持原消息分段顺序。最多四个已接收转写请求（包含正在识别的一个），串行推理；队列满返回 busy。请求取消不意味着底层模型推理已经停止，模型锁会保持到推理完成。客户端可设超时，超时重试须防止重复提交聊天。

常见错误码：disabled、dependency_missing、model_missing、invalid_audio、invalid_language、invalid_request、busy、transcription_failed、device_unavailable、target_required、invalid_target、channel_unavailable、not_owner。空识别返回 status=empty、text=""，调用方不得自动提交空消息。

## NapCatQQ：进程内转写

在可信宿主或可访问当前 capability 注册表的入口获取能力，不跨代长期缓存：

```python
factory = application.plugins.capabilities.get('expression:asr')
if factory is None:
    # 由调用方选择保留原语音占位符或报告插件不可用。
    raise ValueError('语音输入插件未启用')
voice = factory()
result = await voice.transcribe(audio_bytes,
    request_id=f'{message_id}:{segment_index}', language='zh')
text = result['text']
```

能力异常为 ValueError 子类，带 `code` 和 `public_message`；宿主未启动／已停用可能抛出普通 ValueError。调用方捕获并实施自己的失败策略。NapCatQQ 负责下载原始语音、筛选片段、去重、按原顺序替换文字和最终提交消息。本插件不改动 QQ 转发流程，也不直接发送 QQ 消息。

## 桌宠暂停与恢复

```python
factory = application.plugins.capabilities.get('expression:asr')
voice = factory() if factory else None
token = await voice.pause('luvpet', '播放回合 ' + turn_id) if voice else None
try:
    await player.play(audio, text)
    await player.wait_actual_playback_finished()  # 必须是真实播放结束事件
finally:
    # 只有确认正常结束或已经停止播放，才释放 token。
    if voice and token and player.confirmed_stopped:
        await voice.resume(token)
```

这是播放器适配示例，player 方法需要播放方实现，不能把网络发送完成当成 wait_actual_playback_finished。现有 luvpet／live2dviewerex 桥接已在发送音频前暂停，返回令牌记录于语音服务 `status.playbacks`（含 owner 和回合 reason）及核心日志。接入播放器结束事件时，以该播放令牌调用 resume，成功、失败确认停止、中断确认停止及卸载均须清理。若发送失败但不确定播放器是否已开始，保持令牌直到确认停止。

每个播放独立持有 token：A、B 同时暂停，A 结束只释放 A，B 结束后持续监听才恢复。未知 token／重复 resume 无副作用。暂停期间仍允许手动录音；切回持续模式若有令牌则等待。用户关闭监听后释放 token 不会重新开启；停用或重载清理旧令牌，旧通知不能启动新录音。持续监听的未完成片段跨越播放开始边界会丢弃，避免夹入桌宠声音；已经完整采集的语音仍可完成转写。

其他进程通过同源 HTTP 控制：先读取 status.playbacks 找到对应 owner/reason 的 token，再在真实播放结束后提交 `{"operation":"resume","token":"…"}`。生产接入宜在发送阶段直接传递播放关联令牌，而非猜测最近一个令牌。未接入可靠结束通知时只能在 Web 手动确认释放，自动恢复尚不可用。


### LuvPet 可选时长兜底

LuvPet 的「使用 ASR」开启后仍使用上述 pause/resume 公共能力。当前 ExAPI 没有真实音频结束事件；按用户指定，以实际音频时长加可配置的启动／传输等待和尾部等待估计恢复时间。命令 ACK 不当成结束事件。发送失败仍估算完整播放窗口，停用／重载取消计时但不擅自解除未知播放状态的令牌。此行为不改变 ASR 令牌作用域，也不改变 Live2DViewerEX 的原有人工释放策略。
