from collections import OrderedDict
from copy import deepcopy
from dataclasses import replace
import json
import re
import logging
from core.contracts import PromptSection, digest

LOG = logging.getLogger(__name__)
MISSING = object()


class ReplyProtocol:
    """Optional protocol capability: plugins request fields before final prompt hook.

    request_field(turn_id, name, description) contributes a top-level JSON field.
    result(turn_id) returns the parsed envelope after llm.invoke, before sending.
    Unregistered or mistyped fields cannot trigger plugin actions.
    """
    def __init__(self):
        self.fields=OrderedDict()
        self.results=OrderedDict()
        self.examples=OrderedDict()
        self.defaults={}
        self.validators={}

    def request_field(self,turn_id,name,description,*,example=None,default=MISSING,validator=None):
        if turn_id not in self.fields:
            self.results.pop(turn_id,None)
        fields=self.fields.setdefault(turn_id,{})
        if name=='reply' or name in fields or not re.fullmatch('[a-zA-Z_][a-zA-Z_0-9]*',name):
            raise ValueError('Duplicate or reserved reply field: '+name)
        if validator is not None and not callable(validator):
            raise ValueError('Invalid reply field validator')
        if default is not MISSING:
            if type(default) is not type(example if example is not None else ''):
                raise ValueError('Reply default must match example type')
            self.defaults.setdefault(turn_id,{})[name] = deepcopy(default)
        if validator is not None:
            self.validators.setdefault(turn_id,{})[name] = validator
        fields[name]=description
        self.examples.setdefault(turn_id,{})[name]=example if example is not None else "对应字段内容"
        self.fields.move_to_end(turn_id)
        while len(self.fields)>512:
            old,_=self.fields.popitem(last=False)
            self.examples.pop(old,None)
            self.defaults.pop(old,None)
            self.validators.pop(old,None)

    def result(self,turn_id):
        return deepcopy(self.results.get(turn_id))

    def prepare(self,packet,frame):
        fields=self.fields.get(frame.turn_id)
        if not fields:return packet
        example={'reply':'你好！',**self.examples.get(frame.turn_id,{})}
        instruction=('\n[共享 JSON 回复协议] 工具调用照常。历史聊天只展示正文，不示范输出格式。'
                     '最终回答必须直接以 { 开始，以 } 结束，仅输出一个完整 JSON 对象，禁止空白、裸文本和代码块。'
                     '所有字段必填。把人设要求的正文写入 reply，保留原语言和 <split>，不发言也要输出对象并将 reply 填为 NO_SPEAK。'
                     '\n其余字段要求：'
                     +json.dumps(fields,ensure_ascii=False,separators=(',',':'))
                     +'\n结构示例（勿照抄）：'+json.dumps(example,ensure_ascii=False,separators=(',',':')))
        system=packet.system+instruction
        messages=list(packet.messages)
        if messages and messages[0].get('role')=='system':messages[0]=dict(messages[0],content=system)
        else:messages.insert(0,{'role':'system','content':system})
        section=PromptSection('core:reply',instruction,source='core')
        return replace(packet,system=system,messages=tuple(messages),sections=(*packet.sections,section),hash=digest(messages),
            generation_params={**packet.generation_params,'response_format':{'type':'json_object'}})

    def extract(self,response,frame):
        if frame.turn_id not in self.fields:
            # A task may request JSON silence even when no plugin registered fields.
            if response.text.lstrip().startswith('{') and 'NO_SPEAK' in response.text:
                try:
                    reply = json.loads(response.text).get('reply')
                except ValueError:
                    return response
                if isinstance(reply, str) and reply.strip() == 'NO_SPEAK':
                    return replace(response, text='NO_SPEAK')
            return response
        self.fields.pop(frame.turn_id,None)
        examples=self.examples.pop(frame.turn_id,{})
        defaults = self.defaults.pop(frame.turn_id,{})
        validators = self.validators.pop(frame.turn_id,{})
        if response.model=='command':return response
        raw=response.text.strip()
        if raw.startswith('"'):
            try:
                literal = json.loads(raw)
                if isinstance(literal,str):
                    return replace(response,text=literal)
            except ValueError:
                pass
        data=None
        for match in re.finditer(r'\{',raw):
            try:
                value,_=json.JSONDecoder(strict=False).raw_decode(raw[match.start():])
                if isinstance(value,dict) and isinstance(value.get('reply'),str):
                    data=value;break
            except ValueError:pass
        if data is None:
            LOG.warning('JSON reply not decoded turn=%s; using plain text as reply and disabling actions',frame.turn_id)
            # Plain text is usable, but never execute actions from malformed JSON.
            structured=raw.startswith(('{','[','```')) or any(json.dumps(key)+':' in raw.replace(' ','') for key in ['reply',*examples])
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
        if data['reply'].strip() == 'NO_SPEAK':
            self.results.pop(frame.turn_id, None)
            return replace(response, text='NO_SPEAK')
        parsed = {'reply':data['reply']}
        for key,example in examples.items():
            value = data.get(key,defaults.get(key,MISSING))
            if value is MISSING:
                continue
            if type(value) is not type(example):
                LOG.warning('Invalid field %s, expected %s',key,'object' if isinstance(example,dict) else type(example).__name__)
                continue
            try:
                if key not in validators or validators[key](value) is True:
                    parsed[key] = value
            except Exception:
                LOG.warning('Reply validation failed for %s',key)
        data = parsed
        self.results[frame.turn_id]=data
        self.results.move_to_end(frame.turn_id)
        while len(self.results)>512:self.results.popitem(last=False)
        return replace(response,text=data['reply'])
