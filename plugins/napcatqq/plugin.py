"""Public SDK hooks, channel facade and composable JSON reply envelope."""
from collections import OrderedDict
from dataclasses import replace
import json
import logging
import re
from core.contracts import TurnDecision, PromptSection, digest


LOG = logging.getLogger('napcatqq.actions')


class Channel:
    supports_attachments = True
    adapter=None

    def ready(self):
        if self.adapter is None:raise ConnectionError('NapCat host unavailable')
        return self.adapter

    async def __call__(self,part,ctx,index):
        return await self.ready().sender(part,ctx,index)

    async def send_conversation(self,conversation_type,conversation_id,text):
        return await self.ready().send_segments(conversation_type,conversation_id,[{'type':'text','data':{'text':text}}])

    async def send_user(self,user_id,text):
        return await self.send_conversation('private',user_id,text)

    async def poke(self,conversation_type,conversation_id,user_id):
        return await self.ready().poke(conversation_type,conversation_id,user_id)

    async def send_media(self,*args,**kwargs):
        return await self.ready().send_media(*args,**kwargs)


def register(ctx):
    protocol=ctx.capability('core:reply')()
    channel=Channel()
    ctx.provide('channel:napcatqq',lambda:channel)
    async def scheduled_poke(request):
        if not ctx.get_plugin_config('send_poke', False):
            return {'state':'failed','error':'poke_disabled'}
        target=request['target']
        try:
            await channel.poke(target['conversation_type'],target['conversation_id'],request['arguments']['user_id'])
            return {'state':'success'}
        except ValueError:
            return {'state':'failed','error':'poke_rejected'}
        except Exception:
            return {'state':'unknown','error':'poke_unconfirmed'}
    ctx.provide('action:napcatqq:poke',lambda:({
        'description':'在目标 QQ 会话戳指定用户一次；不发送聊天正文',
        'channels':['napcatqq'],'timeout_s':30,
        'parameters':{'type':'object','properties':{'user_id':{'type':'string','pattern':'^[1-9][0-9]{0,19}$'}},
                      'required':['user_id'],'additionalProperties':False}},scheduled_poke))
    pending=OrderedDict()

    @ctx.hook('ingress','observe',phase='post',priority=100)
    async def remember(raw,frame):
        if raw.channel!='napcatqq':return None
        pending[frame.turn_id]=(bool(raw.raw_meta.get('napcat_wake')),
                                bool(raw.raw_meta.get('napcat_poke_suppressed')))
        while len(pending)>512:pending.popitem(last=False)
        if ctx.get_plugin_config('json_actions',True) and not raw.raw_meta.get('napcat_poke_suppressed'):
            enabled=ctx.get_plugin_config('send_poke', False)
            behavior = ('即时戳一戳可用，明确要求时设置 poke=true。定时戳用 tasks 查询动作目录。'
                        if enabled else '戳一戳关闭。')
            protocol.request_field(frame.turn_id,'napcat',
                'quote/at/poke 是布尔值；at_user_id、poke_user_id 仅填上下文 U 编号，普通回复省略目标字段时默认当前发言人，主动发言须指定。'
                + ('允许引用。' if ctx.get_plugin_config('quote_reply',True) else '禁止引用。')
                + ('允许群聊@。' if ctx.get_plugin_config('at_reply',False) else '禁止@。') + behavior,
                example={'quote':False,'at':False,'at_user_id':'U1','poke':False,'poke_user_id':'U1'})

    @ctx.hook('trigger','transform',phase='post',priority=100)
    async def wake(decision,frame):
        explicit,suppressed=pending.pop(frame.turn_id,(False,False))
        if suppressed:
            return TurnDecision('wait','napcat.poke_suppressed',policy_id='napcat.poke_suppressed')
        if explicit and decision.action!='silent':return TurnDecision('respond','napcat.explicit',1,'mention')
        return decision

    return protocol
