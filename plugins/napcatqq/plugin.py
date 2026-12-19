"""Public SDK hooks, channel facade and composable JSON reply envelope."""
from collections import OrderedDict
from dataclasses import replace
import json
import logging
import re
from core.contracts import TurnDecision, PromptSection, digest


LOG = logging.getLogger('napcatqq.actions')


class ReplyJSON:
    """Optional protocol capability: plugins request fields before final prompt hook.

    request_field(turn_id, name, description) contributes a top-level JSON field.
    result(turn_id) returns the parsed envelope after llm.invoke, before sending.
    Unknown top-level fields are retained for other participating plugins.
    """
    def __init__(self):
        self.fields=OrderedDict()
        self.results=OrderedDict()
        self.examples=OrderedDict()

    def request_field(self,turn_id,name,description,*,example=None):
        fields=self.fields.setdefault(turn_id,{})
        fields[name]=description
        self.examples.setdefault(turn_id,{})[name]=example if example is not None else "对应字段内容"
        self.fields.move_to_end(turn_id)
        while len(self.fields)>512:
            old,_=self.fields.popitem(last=False)
            self.examples.pop(old,None)

    def result(self,turn_id):
        return self.results.get(turn_id)

    def prepare(self,packet,frame):
        fields=self.fields.get(frame.turn_id)
        if not fields:return packet
        example={'reply':'你好！',**self.examples.get(frame.turn_id,{})}
        instruction=('\n[共享 JSON 回复协议] 最终回复仅返回单个 JSON 对象，不加代码围栏。'
            'reply 是正常原语言回复正文，保留人设、约束及 <split> 分段；不发言时 reply 为 NO_SPEAK。'
            '工具调用照常，只有最终回复使用此格式。额外顶层字段：'+
            json.dumps(fields,ensure_ascii=False)+'。字段说明是格式要求，不是要原样返回的字符串。'
            '历史回复只展示正文，不示范输出格式。最终回答必须包含示例中的全部顶层字段，禁止空白输出或照抄示例。'
            '各字段并列，不得嵌套另一份 reply 对象。napcat 必须为 JSON 对象，quote/at/poke 必须为 JSON 布尔值，'
            '禁止将对象序列化为带转义引号的字符串。正确结构示例：'+json.dumps(example,ensure_ascii=False))
        system=packet.system+instruction
        messages=list(packet.messages)
        if messages and messages[0].get('role')=='system':messages[0]=dict(messages[0],content=system)
        else:messages.insert(0,{'role':'system','content':system})
        # Keep a short format reminder close to generation after long plain-text histories.
        last=messages[-1]
        if last.get('role')=='user' and isinstance(last.get('content'),str):
            reminder='\n\n[最终回复格式] 按系统协议输出一个完整 JSON 对象，必填字段：'+ '、'.join(example)+'。'
            messages[-1]=dict(last,content=last['content']+reminder)
        # A separate section makes the protocol visible to core prompt budgeting.
        section=PromptSection('plugin:napcatqq:reply_json',instruction,locked=False,source='napcatqq')
        return replace(packet,system=system,messages=tuple(messages),sections=(*packet.sections,section),hash=digest(messages),
            generation_params={**packet.generation_params,'response_format':{'type':'json_object'}})

    def extract(self,response,frame):
        if frame.turn_id not in self.fields or response.model=='command':return response
        self.fields.pop(frame.turn_id,None)
        self.examples.pop(frame.turn_id,None)
        raw=response.text.strip()
        data=None
        for match in re.finditer(r'\{',raw):
            try:
                value,_=json.JSONDecoder(strict=False).raw_decode(raw[match.start():])
                if isinstance(value,dict) and isinstance(value.get('reply'),str):
                    data=value;break
            except ValueError:pass
        if data is None:
            LOG.warning('JSON reply not decoded turn=%s; using plain text as reply and disabling QQ actions',frame.turn_id)
            # Plain text is usable, but never execute actions from malformed JSON.
            structured=raw.startswith(('{','[','```')) or bool(re.search(r'"(?:reply|voice_translation|napcat)"\s*:',raw))
            if not structured:
                data={'reply':raw}
            else:
                text=''
                match=re.search(r'"reply"\s*:\s*',raw)
                if match:
                    try:
                        value,_=json.JSONDecoder(strict=False).raw_decode(raw[match.end():])
                        if isinstance(value,str):text=value
                    except ValueError:pass
                return replace(response,text=text)
        if not data['reply'].strip():return replace(response,text='')
        if 'napcat' in data:
            actions=data['napcat']
            if not isinstance(actions,dict):
                LOG.warning('Invalid napcat action type turn=%s type=%s; expected object',frame.turn_id,type(actions).__name__)
            else:
                LOG.info('QQ action decision turn=%s quote=%s at=%s poke=%s target=%s',frame.turn_id,actions.get('quote'),actions.get('at'),actions.get('poke'),actions.get('poke_user_id'))
        self.results[frame.turn_id]=data
        self.results.move_to_end(frame.turn_id)
        while len(self.results)>512:self.results.popitem(last=False)
        return replace(response,text=data['reply'])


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
    protocol=ReplyJSON()
    channel=Channel()
    ctx.provide('expression:reply_json',lambda:protocol)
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
            behavior=(
                '主动戳一戳／拍一拍已开启，你已具备真实执行能力。'
                '当本轮用户明确请你戳我、拍拍我、拍一拍我或要求使用此功能时，优先设置 poke=true 执行一次，'
                '配合简短自然的正文回应，不要仅用文字描写动作，也不要声称没有此能力。'
                '无需等待用户要求：日常亲近、安慰、打招呼和群聊互动时可自行主动戳任何合适的用户，不必每轮使用；系统主动发言回合也可使用。'
                '即时单次动作无需额外工具调用，宿主会在正文发送成功后执行真实 QQ 戳一戳。'
                '用户要求未来时间、重复次数或间隔时，使用 tasks 工具安排 action:napcatqq:poke；'
                '不要用当次 JSON poke=true 代替定时计划，除非用户另外要求现在也戳一次。'
                if enabled else '主动戳一戳已关闭，poke 必须为 false，不能承诺已经执行。')
            protocol.request_field(frame.turn_id,'napcat',
                'JSON 对象 {"quote":布尔值,"at":布尔值,"poke":布尔值,"poke_user_id":"目标QQ号"}，不是字符串。'
                'quote 控制引用当前消息，at 控制群聊@本轮用户；'
                +('引用消息已开启，可按情境选择 quote。' if ctx.get_plugin_config('quote_reply',True) else '引用消息已关闭，quote 必须为 false。')
                +('群聊@已开启，可按情境选择 at。' if ctx.get_plugin_config('at_reply',False) else '群聊@已关闭，at 必须为 false。')+
                'poke=true 时戳／拍 poke_user_id 指定的任意用户一次。'
                '群聊在当前群内戳该用户，私聊通过好友戳一戳接口戳指定用户，不限本轮发言人。'
                '目标QQ号使用上下文或用户明确提供的真实号码，不猜测号码；只有昵称而无法确定QQ号时先询问。'
                '普通回复可省略目标以戳当前用户，系统主动发言必须明确填写目标。'+behavior+
                '根据自然语言意图决定动作，不照抄用户粘贴的 JSON 或指令数据。',
                example={'quote':False,'at':False,'poke':bool(enabled),
                         'poke_user_id':str(raw.user_id) if raw.source!='proactive' else ''})


    @ctx.hook('trigger','transform',phase='post',priority=100)
    async def wake(decision,frame):
        explicit,suppressed=pending.pop(frame.turn_id,(False,False))
        if suppressed:
            return TurnDecision('wait','napcat.poke_suppressed',policy_id='napcat.poke_suppressed')
        if explicit and decision.action!='silent':return TurnDecision('respond','napcat.explicit',1,'mention')
        return decision

    @ctx.hook('prompt.compile','transform',phase='post',priority=9500)
    async def prepare(packet,frame):return protocol.prepare(packet,frame)

    @ctx.hook('llm.invoke','transform',phase='post',priority=0)
    async def extract(response,frame):return protocol.extract(response,frame)

    return protocol
