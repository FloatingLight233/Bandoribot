"""V2 NapCat transport host. Media is downloaded, never interpreted here."""
from __future__ import annotations
from dataclasses import replace
import asyncio
import base64
from collections import OrderedDict, deque
import html
import json
import logging
import os
from pathlib import Path
import re
import time
import uuid
import aiohttp
from core.sdk.whitelist import permits, session_id
from core.contracts import Attachment, RawInput, Receipt, TrustedInvocation, conversation_of
from core.observability import register_secrets, redact
LOG=logging.getLogger('napcatqq')

def whitelist(value):
    """Parse newline-separated trigger words."""
    if not isinstance(value, str):
        raise ValueError('Whitelist must be newline-separated text')
    return [line.strip() for line in value.splitlines() if line.strip()]


def message_log(parts):
    rendered = []
    for part in segments(parts):
        kind, data = part.get('type'), part['data']
        if kind == 'text':
            rendered.append(str(data.get('text', '')))
        elif kind == 'at':
            rendered.append('@' + str(data.get('qq', '')))
        elif kind == 'reply':
            rendered.append('[引用:' + str(data.get('id', '')) + ']')
        else:
            rendered.append('[' + str(kind) + ']')
    # Keep every event on one console line; never print image URLs/base64.
    return json.dumps(''.join(rendered), ensure_ascii=False)


def segments(message):
    """Accept OneBot array and CQ-string messages; decode CQ entities once."""
    if isinstance(message, list):
        return [s for s in message if isinstance(s, dict) and isinstance(s.get('data'), dict)]
    result, offset = [], 0
    for m in re.finditer(r'\[CQ:([a-zA-Z_]+)((?:,[^\]]*)?)\]', str(message)):
        if m.start() > offset:
            result.append({'type': 'text', 'data': {'text': html.unescape(str(message)[offset:m.start()])}})
        data = {}
        for pair in m[2].lstrip(',').split(','):
            if '=' in pair:
                key, value = pair.split('=', 1)
                data[key] = html.unescape(value)
        result.append({'type': m[1], 'data': data})
        offset = m.end()
    if offset < len(str(message)):
        result.append({'type': 'text', 'data': {'text': html.unescape(str(message)[offset:])}})
    return result


class NapCat:
    def __init__(self, app):
        self.app=app
        self.ws=None
        self.session=None
        self.pending={}
        self.seen=OrderedDict()
        self.cooldowns=OrderedDict()
        if not hasattr(app, '_napcat_poke_windows'):
            app._napcat_poke_windows=OrderedDict()
        self.poke_windows=app._napcat_poke_windows
        self.queue=asyncio.Queue(maxsize=512)
        self.self_id=getattr(app,'_napcat_self_id','')
        self.bot_ids={self.self_id} if self.self_id else set()
        self.sent_voice_ids=OrderedDict()
        self.profiles=OrderedDict()
        self.group_names=OrderedDict()
        self.audio_tasks=set()
        self.audio_turns=set()



    @staticmethod
    def audio_factory(capabilities):
        return capabilities.get('expression:irodori_audio') or capabilities.get('expression:gsv_audio')

    async def check_gsv_audio(self):
        if not self.cfg('send_gsv_audio', False):
            return
        factory = self.audio_factory(self.app.plugins.capabilities)
        if factory is None:
            LOG.warning('NapCatQQ 已开启音频发送，但 Irodori-TTS / GSV 未启用或音频接口不可用 code="gsv_plugin_unavailable"；文本回复正常')
            return
        try:
            # A nonexistent turn probes availability via GSV's own public API.
            # NapCat does not inspect GSV ports or start the service itself.
            async with asyncio.timeout(2):
                await factory().wait_audio('', timeout=1)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if getattr(exc, 'code', None) == 'service_not_started':
                LOG.warning('NapCatQQ 已开启音频发送，但 语音服务未启动 code="service_not_started"；文本回复正常，请检查语音插件服务设置')
            else:
                LOG.warning('NapCatQQ 语音状态检查失败 error=%s；文本回复正常', type(exc).__name__)


    def queue_gsv_audio(self, ctx, index, text_message_id):
        if not self.cfg('send_gsv_audio', False) or not getattr(ctx, 'plan', None):
            return
        if index != len(ctx.plan.parts) - 1 or ctx.turn_id in self.audio_turns:
            return
        factory = self.audio_factory(ctx.state.get('capabilities', {}))
        if not factory:
            LOG.warning('NapCatQQ 音频未发送：Irodori-TTS / GSV 未启用或音频接口不可用 code="gsv_plugin_unavailable" turn=%s；文本回复正常', ctx.turn_id)
            return
        provider = factory()
        # Voice describes the whole reply. Never send it after a partial text failure.
        if any(r.status != 'delivered' for r in getattr(ctx, 'receipts', ())):
            provider.discard_audio(ctx.turn_id)
            return
        if len(self.audio_tasks) >= 64:
            provider.discard_audio(ctx.turn_id)
            LOG.warning('NapCatQQ 音频等待队列已满')
            return
        self.audio_turns.add(ctx.turn_id)
        expected = {'turn_id': ctx.turn_id, 'conversation_key': ctx.conversation.key,
                    'conversation_type': ctx.raw.conversation_type, 'conversation_id': ctx.raw.conversation_id,
                    'user_id': ctx.raw.user_id,
                    'text': '\n'.join(p.text.strip() for p in ctx.plan.parts if p.text.strip())}
        task = asyncio.create_task(self.deliver_gsv_audio(provider, expected, str(text_message_id)),
                                   name='napcat-voice-' + ctx.turn_id)
        self.audio_tasks.add(task)
        def finished(done):
            self.audio_tasks.discard(done)
            self.audio_turns.discard(ctx.turn_id)
            if done.cancelled():
                try:
                    provider.discard_audio(ctx.turn_id)
                except Exception as exc:
                    LOG.warning('NapCatQQ 已取消音频任务清理失败 error=%s', type(exc).__name__)
        task.add_done_callback(finished)


    async def deliver_gsv_audio(self, provider, expected, text_message_id):
        record = None
        try:
            record = await provider.wait_audio(expected['turn_id'], self.cfg('gsv_audio_timeout', 600))
            if not record:
                LOG.info('NapCatQQ 本回合无 语音（请检查 语音插件的通道及白名单）turn=%s', expected['turn_id'])
                return
            if (record.get('turn_id') != expected['turn_id']
                    or record.get('core_conversation_key') != expected['conversation_key']
                    or record.get('channel') != 'napcatqq'
                    or record.get('user_id') != expected['user_id']
                    or record.get('text') != expected['text']):
                record = None
                raise ValueError('voice audio does not match this reply')
            if not self.enabled() or not self.cfg('send_gsv_audio', False):
                return
            # Use bytes, avoiding any dependency on a shared filesystem with NapCat.
            path = Path(record['absolute_file']).resolve()
            if path.parent != provider.settings.audio_dir.resolve() or path.suffix != '.wav':
                raise ValueError('Invalid voice audio path')
            if path.stat().st_size > 32 * 1024 * 1024:
                raise ValueError('voice audio exceeds 32 MiB')
            audio = base64.b64encode(await asyncio.to_thread(path.read_bytes)).decode('ascii')
            parts = []
            if self.cfg('quote_reply', True):
                parts.append({'type':'reply','data':{'id':text_message_id}})
            parts.append({'type':'record','data':{'file':'base64://' + audio}})
            result = await self.send_segments(expected['conversation_type'], expected['conversation_id'], parts)
            LOG.log(logging.INFO if result.get('message_id') else logging.WARNING,
                    'NapCatQQ 语音%s turn=%s text_message=%s audio_message=%s',
                    '已发送' if result.get('message_id') else '未确认', expected['turn_id'], text_message_id, result.get('message_id', '未知'))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if getattr(exc, 'code', None) == 'service_not_started':
                LOG.warning('NapCatQQ 音频未发送：语音服务未启动 code="service_not_started" turn=%s；文本已发送', expected['turn_id'])
            else:
                LOG.warning('NapCatQQ 语音发送未确认，不重发 turn=%s error=%s', expected['turn_id'], type(exc).__name__)
        finally:
            try:
                if record:
                    provider.release_audio(record)
                else:
                    provider.discard_audio(expected['turn_id'])
            except Exception as exc:
                LOG.warning('NapCatQQ 语音清理失败 turn=%s error=%s', expected['turn_id'], type(exc).__name__)


    async def stop_audio(self):
        tasks = list(self.audio_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.audio_tasks.clear()
        self.audio_turns.clear()


    def identity(self, event):
        uid, gid = str(event.get('user_id', '')), str(event.get('group_id') or '')
        key = (gid, uid)
        sender = event.get('sender') or {}
        previous = self.profiles.get(key, {})
        nickname = str(sender.get('nickname', previous.get('nickname')) or '')[:120]
        card = str(sender.get('card', previous.get('card')) or '')[:120] if gid else ''
        profile = {'user_id': uid, 'nickname': nickname, 'card': card,
                   'display_name': card or nickname or '未知昵称'}
        self.profiles[key] = profile
        self.profiles.move_to_end(key)
        if len(self.profiles) > 4096:
            self.profiles.popitem(last=False)
        if gid and event.get('group_name'):
            self.group_names[gid] = str(event['group_name'])[:120]
            if len(self.group_names) > 512:
                self.group_names.popitem(last=False)
        return {**profile, 'group_id': gid, 'group_name': self.group_names.get(gid, '')}


    async def enrich_poke(self, event):
        if (event.get('sub_type') != 'poke' or not self.cfg('poke_wake', True)
                or str(event.get('target_id')) != str(event.get('self_id', self.self_id))):
            return
        profile = self.identity(event)
        if profile['nickname'] or profile['card']:
            return
        try:
            params = {'user_id': int(event['user_id'])}
            if event.get('group_id'):
                params['group_id'] = int(event['group_id'])
            data = await self.call('get_group_member_info' if event.get('group_id') else 'get_stranger_info', params)
            event['sender'] = {'nickname': data.get('nickname', ''), 'card': data.get('card', '')}
            self.identity(event)
        except asyncio.CancelledError:
            raise
        except (ConnectionError, TimeoutError, ValueError, aiohttp.ClientError):
            LOG.warning('NapCatQQ 无法补充戳一戳用户昵称，将保留 QQ 号')


    def cfg(self, key, default=None):
        state = self.app.config.values['plugins'].get('napcatqq', {})
        return state.get('config', {}).get(key, default)


    def enabled(self):
        return self.app.config.values['plugins'].get('napcatqq', {}).get('enabled', False)


    def token(self):
        direct = self.cfg('access_token', '')
        variable = self.cfg('token_env', 'NAPCAT_TOKEN')
        if direct:
            token = direct
        elif variable and not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', variable):
            raise ValueError('Token environment variable name is invalid')
        else:
            token = os.environ.get(variable, '')
            if variable and not token:
                LOG.warning('NapCatQQ Token 环境变量未设置；若服务端启用鉴权，连接会被拒绝')
        register_secrets([token])
        return token


    async def call(self, action, params):
        if self.ws is None or self.ws.closed:
            raise ConnectionError('NapCat disconnected')
        echo = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[echo] = future
        try:
            await self.ws.send_json({'action': action, 'params': params, 'echo': echo})
            result = await asyncio.wait_for(future, self.cfg('api_timeout', 15))
            if result.get('status') != 'ok' or result.get('retcode', 0) != 0:
                raise ValueError('NapCat API rejected action')
            return result.get('data') or {}
        finally:
            self.pending.pop(echo, None)


    async def send_segments(self, conversation_type, conversation_id, parts):
        """Public extension interface for future audio/image/emoji plugins."""
        self.require_allowed(conversation_type, conversation_id)
        group = conversation_type == 'group'
        target = str(conversation_id).split(':')[-1]
        try:
            data = await self.call('send_group_msg' if group else 'send_private_msg', {
            'group_id' if group else 'user_id': int(str(conversation_id).split(':')[-1]),
            'message': parts})
        except Exception:
            LOG.warning('NapCatQQ 发送未确认 | %s=%s | 消息=%s', '群' if group else '私聊QQ', target, message_log(parts))
            raise
        LOG.info('NapCatQQ 发送 | %s=%s | 消息ID=%s | 消息=%s',
                 '群' if group else '私聊QQ', target, data.get('message_id', '未知'), message_log(parts))
        if data.get('message_id') and any(p.get('type') == 'record' for p in parts):
            self.sent_voice_ids[str(data['message_id'])] = None
            if len(self.sent_voice_ids) > 2048:
                self.sent_voice_ids.popitem(last=False)
        return data


    async def send_media(self, conversation_type, conversation_id, file, *, kind='image', emoji=False):
        if kind not in ('image', 'record'):
            raise ValueError('Use image or record')
        data = {'file': file}
        if kind == 'image' and emoji:
            data['sub_type'] = 1
        return await self.send_segments(conversation_type, conversation_id, [{'type': kind, 'data': data}])


    async def poke(self, conversation_type, conversation_id, user_id):
        if not self.cfg('send_poke', False):
            raise ValueError('Outgoing poke is disabled')
        self.require_allowed(conversation_type, conversation_id)
        if type(user_id) not in (str, int) or not re.fullmatch(r'[1-9][0-9]{0,19}', str(user_id)):
            raise ValueError('Invalid poke target QQ ID')
        params = {'user_id': int(user_id)}
        if conversation_type == 'group':
            params['group_id'] = int(str(conversation_id).split(':')[-1])
        result = await self.call('group_poke' if conversation_type == 'group' else 'friend_poke', params)
        LOG.info('NapCatQQ 发送戳一戳 | 会话=%s:%s | 目标QQ=%s', conversation_type, conversation_id, user_id)
        return result


    def log_received(self, event):
        poke = event.get('post_type') == 'notice' and event.get('sub_type') == 'poke'
        if event.get('post_type') != 'message' and not poke:
            return
        profile = self.identity(event)
        name = profile['display_name']
        group = event.get('group_id')
        location = ('群=' + str(group) + ' 群名=' + (profile['group_name'] or '未知')) if group else '私聊'
        content = ('[戳一戳目标QQ=' + str(event.get('target_id')) + ']') if poke else message_log(event.get('message', []))
        LOG.info('NapCatQQ 接收 | %s | 用户=%s QQ=%s | 消息ID=%s | 消息=%s',
                 json.dumps(location, ensure_ascii=False), json.dumps(name, ensure_ascii=False),
                 event.get('user_id'), event.get('message_id', '-'), content)


    async def sender(self, part, ctx, index):
        # Text is always sent as a text segment. Never execute model-generated CQ.
        actions = self.reply_actions(ctx)
        if index == 0:
            LOG.info('QQ action dispatch turn=%s poke_requested=%s poke_enabled=%s',
                     ctx.turn_id, actions.get('poke', False), self.cfg('send_poke', False))
        parts = []
        source=getattr(ctx.raw,'source','user')
        quotable = not (ctx.raw.raw_meta.get('poke') or ctx.raw.raw_meta.get('group_increase'))
        if index == 0 and quotable and self.cfg('quote_reply',True) and actions.get('quote', True) and (source not in ('proactive','scheduled') or part.quote):
            parts.append({'type': 'reply', 'data': {'id': self.platform_quote(part.quote, ctx)}})
        if index == 0 and self.cfg('at_reply',False) and ctx.raw.conversation_type == 'group' and actions.get('at', True) and (source=='user' or actions.get('at',False)):
            parts.append({'type': 'at', 'data': {'qq': actions.get('at_user_id',ctx.raw.user_id)}})
        if part.text:
            parts.append({'type': 'text', 'data': {'text': part.text}})
        for attachment in getattr(part,'attachments',()):
            data=self.app.media.read(attachment.id)
            parts.append({'type':'image' if attachment.type=='image' else 'record',
                          'data':{'file':'base64://'+base64.b64encode(data).decode()}})
        try:
            data = await self.send_segments(ctx.raw.conversation_type, ctx.raw.conversation_id, parts)
            mid = data.get('message_id')
            if mid:
                if hasattr(ctx, 'state'):
                    ctx.state.setdefault('delivery_metadata', {})[index] = {
                        'speaker_id':self.self_id or 'bot', 'speaker_name':'机器人', 'time':time.time(),
                        'types':[p['type'] for p in parts],
                        'reply_to':next((str(p['data']['id']) for p in parts if p['type']=='reply'),None)}
                self.queue_gsv_audio(ctx, index, mid)
            if index == 0 and mid and self.cfg('send_poke', False) and actions.get('poke', False):
                try:
                    await self.poke(ctx.raw.conversation_type, ctx.raw.conversation_id, actions['poke_user_id'])
                    LOG.info('QQ poke API accepted turn=%s',ctx.turn_id)
                except (TimeoutError, ConnectionError, aiohttp.ClientError, ValueError):
                    LOG.warning('Reply poke failed turn=%s; text already delivered',ctx.turn_id)
            return Receipt('napcatqq', str(mid or ''), 'delivered' if mid else 'unknown', time.time())
        except (TimeoutError, ConnectionError, aiohttp.ClientError):
            # The request may already have been sent: never retry an ambiguous send.
            return Receipt('napcatqq', '', 'unknown', time.time(), 'connection_or_timeout')
        except ValueError:
            return Receipt('napcatqq', '', 'failed', time.time(), 'api_rejected')


    async def connect(self):
        async with aiohttp.ClientSession() as session:
            self.session = session
            while True:
                try:
                    if not self.enabled():
                        await asyncio.sleep(1)
                        continue
                    token = self.token()
                    headers = {'Authorization': 'Bearer ' + token} if token else {}
                    LOG.info('NapCatQQ 正在连接 WebSocket')
                    async with session.ws_connect(self.cfg('ws_url', 'ws://127.0.0.1:3001'),
                                                  headers=headers, heartbeat=30, max_msg_size=8*1024*1024) as ws:
                        self.ws = ws
                        LOG.info('NapCatQQ WebSocket 已连接，开始接收事件')
                        while True:
                            msg = await ws.receive()
                            if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING):
                                LOG.warning('NapCatQQ WebSocket 已关闭 code=%s reason=%s', ws.close_code or msg.data, redact(msg.extra or '服务端关闭连接'))
                                break
                            if msg.type == aiohttp.WSMsgType.ERROR:
                                LOG.warning('NapCatQQ WebSocket 接收错误 type=%s', type(ws.exception()).__name__)
                                break
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                continue
                            try:
                                data = json.loads(msg.data)
                                if not isinstance(data, dict):
                                    continue
                                if data.get('status') == 'failed' and 'echo' not in data:
                                    LOG.error('NapCatQQ 连接被拒绝 retcode=%s reason=%s；请检查访问 Token',
                                              data.get('retcode'), redact(str(data.get('message') or data.get('wording') or '鉴权或协议错误')))
                                    break
                                if 'echo' in data:
                                    future = self.pending.get(str(data['echo']))
                                    if future and not future.done():
                                        future.set_result(data)
                                else:
                                    self.self_id = str(data.get('self_id', self.self_id))
                                    self.queue.put_nowait(data)
                            except (ValueError, asyncio.QueueFull):
                                LOG.warning('Invalid event or full queue; event dropped')
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    LOG.warning('WebSocket disconnected: %s', type(exc).__name__)
                finally:
                    self.ws = None
                    for future in list(self.pending.values()):
                        if not future.done():
                            future.set_exception(ConnectionError('NapCat disconnected'))
                await asyncio.sleep(self.cfg('reconnect_seconds', 3))


    def allowed(self, conversation_type, conversation_id):
        if conversation_type not in ('group', 'private') or not self.enabled():
            return False
        cid = str(conversation_id).removeprefix(conversation_type + ':')
        if not cid.isdigit():
            return False
        private = conversation_type == 'private'
        entries = self.cfg('users' if private else 'groups', '')
        return permits(entries, session_id('napcatqq', conversation_type, cid),
                       prefix=f'napcatqq:{conversation_type}:',
                       included=private and self.cfg('allow_all_private', False))

    def require_allowed(self, conversation_type, conversation_id):
        if not self.allowed(conversation_type, conversation_id):
            raise ValueError('Conversation is not whitelisted')

    def platform_quote(self, quote, ctx):
        if not quote or quote == ctx.raw.message_id:
            return ctx.raw.message_id
        for message in self.app.store.messages(ctx.conversation.key):
            if message['id'] == quote:
                return str((message.get('receipt') or {}).get('message_id') or ctx.raw.message_id)
        return ctx.raw.message_id

    def reply_actions(self, ctx):
        disabled={'poke':False,'at':False,'quote':False}
        if not self.cfg('json_actions', True):
            return {}
        protocol = ctx.state.get('capabilities', {}).get('core:reply')
        if not protocol:
            return disabled
        result = protocol().result(ctx.turn_id) or {}
        expected = '\n'.join(p.text.strip() for p in ctx.plan.parts if p.text.strip())
        normalize = lambda text: re.sub(r'<split>|\s', '', text)
        if normalize(result.get('reply', '')) != normalize(expected):
            LOG.info('QQ actions suppressed turn=%s reason=reply_mismatch_or_missing_json',ctx.turn_id)
            return disabled
        actions = result.get('napcat', {})
        if not isinstance(actions, dict):
            return disabled
        selected = {**disabled,**{k:v for k,v in actions.items() if k in ('quote','at','poke') and type(v) is bool}}
        if getattr(ctx,'state',{}).get('command_executed'):selected['poke']=False
        members = ctx.state.get('reply_members',{})
        for action in ('at','poke'):
            if not selected.get(action):
                continue
            key = action+'_user_id'
            ref = actions.get(key)
            target = members.get(ref) if isinstance(ref,str) else None
            if key not in actions and getattr(ctx.raw,'source','user')!='proactive':
                target = ctx.raw.user_id
            if not target or not re.fullmatch(r'[1-9][0-9]{0,19}',str(target)):
                selected[action]=False
            else:
                selected[key]=str(target)
        return selected

    def decode(self, event):
        uid = str(event.get('user_id', ''))
        self_id = str(event.get('self_id') or self.self_id)
        if self_id.isdigit():
            self.self_id = self_id
            self.app._napcat_self_id = self_id
            self.bot_ids.add(self_id)
        sender_id = str((event.get('sender') or {}).get('user_id', ''))
        if (not uid.isdigit() or uid in self.bot_ids or sender_id in self.bot_ids
                or event.get('post_type') == 'message_sent'
                or str(event.get('message_id', '')) in self.sent_voice_ids):
            return None
        group = bool(event.get('group_id'))
        kind = 'group' if group else 'private'
        cid = str(event.get('group_id') if group else uid)
        if not self.allowed(kind, cid):
            return None
        profile = self.identity(event)
        name = profile['group_name'] if group else profile['display_name']
        title = f'QQ · {"群聊" if group else "私聊"} {name}（{cid}）'
        poke = event.get('post_type') == 'notice' and event.get('sub_type') == 'poke'
        if group and event.get('post_type') == 'notice' and event.get('notice_type') == 'group_increase':
            if self.cfg('welcome_mode') not in ('固定文案', '主回复'):
                return None
            stamp = event.get('time') or event.get('message_id') or uuid.uuid4().hex
            mid = f'join:{cid}:{uid}:{stamp}'
            key = (self_id, kind, cid, mid)
            if key in self.seen:
                return None
            self.seen[key] = None
            if len(self.seen) > 4096:
                self.seen.popitem(last=False)
            return RawInput('napcatqq', mid, kind, cid, uid, '【入群通知】当前用户刚刚加入群聊，请欢迎这位新成员。',
                received_at=time.time(), raw_meta={'napcat_wake':True, 'group_increase':True,
                    'self_id':self_id, 'conversation_title':title,
                    'message_context':{'speaker_id':uid, 'speaker_name':profile['nickname'] or profile['card'] or uid,
                                       'types':['group_increase']}})
        if poke:
            if str(event.get('target_id')) != self_id:
                return None
            now = time.monotonic()
            window_key = (self_id, kind, cid)
            window = self.poke_windows.setdefault(window_key, deque())
            while window and window[0] <= now - self.cfg('poke_wake_window_seconds', 60):
                window.popleft()
            # Every incoming poke counts, including cooldown/limit-suppressed events.
            window.append(now)
            limit = self.cfg('poke_wake_limit', 3)
            limited = len(window) >= limit
            # Only the last limit timestamps are needed to test the threshold.
            while len(window) > limit:
                window.popleft()
            self.poke_windows.move_to_end(window_key)
            while len(self.poke_windows) > 2048:
                self.poke_windows.popitem(last=False)
            key = (kind, cid, uid)
            cooldown = now - self.cooldowns.get(key, -1e9) < self.cfg('poke_cooldown', 8)
            wake = self.cfg('poke_wake', True) and not limited and not cooldown
            reason = ('disabled' if not self.cfg('poke_wake', True) else 'rate_limit' if limited else 'cooldown' if cooldown else '')
            if wake:
                self.cooldowns[key] = now
                if len(self.cooldowns) > 2048:self.cooldowns.popitem(last=False)
            return RawInput('napcatqq', 'poke:'+uuid.uuid4().hex, kind, cid, uid,
                '用户戳了戳机器人。', received_at=time.time(),
                raw_meta={'napcat_wake':wake, 'napcat_poke_suppressed':not wake,
                          'poke':True, 'self_id':self_id, 'conversation_title':title,
                          'message_context':{'speaker_id':uid, 'speaker_name':profile['display_name'],
                                             'types':['poke'], 'poke_suppressed':not wake,
                                             'poke_suppression_reason':reason}})
        if event.get('post_type') != 'message':
            return None
        mid = str(event.get('message_id', ''))
        key = (self_id, kind, cid, mid)
        if not mid or key in self.seen:return None
        self.seen[key] = None
        if len(self.seen)>4096:self.seen.popitem(last=False)
        parts = segments(event.get('message', []))
        text = ''.join(str(p['data'].get('text','')) for p in parts if p.get('type')=='text')
        mentions = tuple(str(p['data'].get('qq','')) for p in parts if p.get('type')=='at')
        bot_mention_offsets=[]
        text_offset=0
        for part in parts:
            if part.get('type')=='text':text_offset+=len(str(part['data'].get('text','')))
            elif part.get('type')=='at' and str(part['data'].get('qq',''))==self_id:bot_mention_offsets.append(text_offset)
        wake = not group or (self.cfg('at_wake',True) and self_id in mentions) or any(w in text for w in whitelist(self.cfg('trigger_words','')))
        attachments = []
        for part in parts:
            kind_media = {'image':'image','record':'audio','video':'video','file':'file'}.get(part.get('type'))
            if kind_media:
                data = part['data']
                attachments.append(Attachment(kind_media, url=str((data.get('file') or data.get('url') or '') if kind_media == 'audio' else (data.get('url') or data.get('file') or '')),
                                              summary=str(data.get('name',''))[:200]))
        platform_reply = next((str(p['data'].get('id')) for p in parts if p.get('type')=='reply'), None)
        reply = platform_reply
        conv = conversation_of(RawInput('napcatqq',mid,kind,cid,uid,''))
        if reply and hasattr(self.app, 'store'):
            for message in self.app.store.messages(conv.key):
                if str((message.get('receipt') or {}).get('message_id','')) == reply:
                    reply = message['id'];break
        stamp = event.get('time')
        stamp = float(stamp) if isinstance(stamp,(int,float)) and stamp>0 else time.time()
        meta = {'message_id':mid,'speaker_id':uid,'speaker_name':profile['display_name'],
                'time':stamp,'types':[p['type'] for p in parts],'reply_to':platform_reply}
        return RawInput('napcatqq',mid,kind,cid,uid,text or ('[多媒体消息]' if attachments else '[提及]'),
            tuple(attachments[:20]),reply,stamp,{'napcat_wake':wake,'mentions':mentions,'self_id':self_id,
                'bot_mention_offsets':bot_mention_offsets,
                'conversation_title':title,'message_context':meta})

    async def materialize(self, raw):
        """Only transfer originals into the core media store. No ASR/vision calls."""
        attachments=[]
        for attachment in raw.attachments:
            if attachment.type not in ('image','audio'):
                attachments.append(attachment);continue
            try:
                source = attachment.url
                if not source.startswith(('http://','https://','base64://','data:')):
                    value = await self.call('get_image' if attachment.type=='image' else 'get_record',
                                            {'file':source, **({'out_format':'wav'} if attachment.type=='audio' else {})})
                    source = 'base64://'+value['base64'] if value.get('base64') else str(value.get('url') or value.get('file') or '')
                mime = ''
                limit=20*1024*1024
                if source.startswith(('base64://','data:')):
                    encoded=source[9:] if source.startswith('base64://') else source.split(',',1)[1]
                    if len(encoded)>limit*4//3+8:raise ValueError('Media too large')
                    data=base64.b64decode(encoded,validate=True)
                    if source.startswith('data:'):mime=source[5:].split(';',1)[0]
                elif source.startswith(('http://','https://')):
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                        async with session.get(source,allow_redirects=False) as response:
                            if response.status!=200:raise ValueError('Media download failed')
                            mime=response.headers.get('Content-Type','').split(';',1)[0]
                            data=bytearray()
                            async for chunk in response.content.iter_chunked(65536):
                                data.extend(chunk)
                                if len(data)>limit:raise ValueError('Media too large')
                            data=bytes(data)
                else:
                    raise ValueError('NapCat must provide a downloadable URL or base64')
                # Mime detection is transport metadata, not content interpretation.
                if data.startswith(b'\x89PNG'):mime='image/png'
                elif data.startswith(b'\xff\xd8'):mime='image/jpeg'
                elif data.startswith((b'GIF87a',b'GIF89a')):mime='image/gif'
                elif data.startswith(b'RIFF'):mime='image/webp' if data[8:12]==b'WEBP' else 'audio/wav'
                elif data.startswith(b'OggS'):mime='audio/ogg'
                elif data.startswith(b'fLaC'):mime='audio/flac'
                elif data.startswith(b'ID3') or data[:2] in (b'\xff\xfb',b'\xff\xf3',b'\xff\xf2'):mime='audio/mpeg'
                if not mime.startswith(attachment.type+'/'):raise ValueError('Media MIME mismatch')
                info=self.app.media.save(data,mime)
                attachments.append(replace(attachment,id=info['id'],mime=mime,size=info['size']))
            except asyncio.CancelledError:raise
            except Exception as exc:
                LOG.warning('NapCat media transfer failed type=%s error=%s',attachment.type,type(exc).__name__)
                attachments.append(replace(attachment,summary='原始媒体暂不可下载'))
        return replace(raw,attachments=tuple(attachments))

    async def welcome(self, event, raw):
        cid, uid = raw.conversation_id, raw.user_id
        name = raw.raw_meta['message_context']['speaker_name']
        if not (event.get('sender') or {}).get('nickname'):
            try:
                member = await self.call('get_group_member_info', {'group_id':int(cid), 'user_id':int(uid)})
                profile = self.identity({**event, 'sender':member})
                name = profile['nickname'] or profile['card'] or name
            except (ConnectionError, TimeoutError, ValueError, aiohttp.ClientError):
                LOG.warning('NapCatQQ 入群昵称查询失败，使用已有资料或 QQ 号')
        if not self.allowed('group', cid):
            return None
        mode = self.cfg('welcome_mode')
        if mode == '固定文案':
            text = self.cfg('welcome_text', '[nickname]，欢迎入群！').replace('[nickname]', name)
            if text.strip():
                await self.send_segments('group', cid, [{'type':'text','data':{'text':text}}])
        elif mode == '主回复':
            context = {**raw.raw_meta['message_context'], 'speaker_name':name}
            return replace(raw, raw_meta={**raw.raw_meta, 'message_context':context})
        return None

    async def consume(self):
        while True:
            event=await self.queue.get()
            try:
                raw=self.decode(event)
                if raw and raw.raw_meta.get('group_increase'):
                    raw=await self.welcome(event, raw)
                if raw:
                    raw=await self.materialize(raw)
                    # Recheck after IO so removing a whitelist entry stops ingestion.
                    if self.allowed(raw.conversation_type,raw.conversation_id):
                        await self.app.kernel.handle(raw,invocation=TrustedInvocation('user','deny'))
            except asyncio.CancelledError:raise
            except Exception as exc:LOG.warning('QQ event failed: %s',type(exc).__name__)
            finally:self.queue.task_done()


class RuntimeAdapter:
    def __init__(self,app):
        self.app=app
        self.adapter=NapCat(app)
        self.tasks=[]
        self.channel=None

    async def start(self):
        self.channel=self.app.plugins.capabilities['channel:napcatqq']()
        self.channel.adapter=self.adapter
        self.tasks=[asyncio.create_task(self.adapter.connect()),asyncio.create_task(self.adapter.consume())]

    async def stop(self):
        for task in self.tasks:task.cancel()
        await asyncio.gather(*self.tasks,return_exceptions=True)
        self.tasks=[]
        await self.adapter.stop_audio()
        if self.channel:self.channel.adapter=None


def create_adapter(app):
    return RuntimeAdapter(app)
