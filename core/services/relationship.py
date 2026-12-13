from core.contracts import RelationState, EmotionSignal, plain, digest

EMOTIONS=('happy','excited','soft','concerned','sad','hurt','annoyed','angry','shy','thoughtful','surprised','tired','calm')
SIGNALS={'happy':('开心','高兴','太好了'),'excited':('兴奋','激动'),'soft':('安心','温柔'),
 'concerned':('担心','忧虑'),'sad':('难过','伤心'),'hurt':('受伤','委屈'),'annoyed':('烦躁','烦死'),
 'angry':('生气','愤怒'),'shy':('害羞','脸红'),'thoughtful':('让我想想','思考一下'),
 'surprised':('惊讶','没想到'),'tired':('疲惫','好累'),'calm':('平静','冷静')}


def infer_emotion(text):
    for name in EMOTIONS:
        if any(term in text for term in SIGNALS[name]):return EmotionSignal(name,60)
    return None


class RelationshipService:
    def __init__(self,store):self.store=store
    @staticmethod
    def key_for(tenant_id, person_id, persona_id):
        """Single source of truth for relationship ownership (v4 key)."""
        return digest([tenant_id, person_id, persona_id or ''])
    def key(self,ctx):
        # Relationship state belongs to a specific persona-person pair.
        return self.key_for(ctx.person.tenant_id, ctx.person.person_id,
                            ctx.persona.id if ctx.persona else '')
    def current(self,ctx):
        config=ctx.config.values['relationship']
        baseline=100 if config['preset']=='lover' else 0
        value=self.store.read_json('relationships','scope_key',self.key(ctx),{'affection':baseline,'trust':baseline,'familiarity':baseline})
        if config['enforce_floor']:
            value={key:max(number,100 if config['preset']=='lover' else config['floors'][key]) for key,number in value.items()}
        mood=self.store.read_json('moods','conversation_key',ctx.conversation.key,{})
        return RelationState(**{**value,'mood':mood.get('emotion',''),'mood_intensity':mood.get('intensity',0)})
    def update(self,ctx,output):
        state=self.current(ctx)
        text=ctx.raw.text
        positive=any(w in text for w in ('谢谢','感谢','喜欢你','辛苦了','真好'))
        negative=any(w in text for w in ('讨厌你','滚开','骗子','闭嘴'))
        values={'affection':state.affection+(5 if positive else -5 if negative else 0),
                'trust':state.trust+(3 if positive else -3 if negative else 0),
                'familiarity':state.familiarity+1}
        config=ctx.config.values['relationship']
        for key in values:
            floor=config['floors'][key] if config['enforce_floor'] else 0
            if config['preset']=='lover' and config['enforce_floor']:floor=max(floor,100)
            values[key]=max(floor,min(100,values[key]))
        ctx.state['relation_key']=self.key(ctx)
        ctx.state['relation_update']=values
        ctx.state['relation_delta']={'affection':5 if positive else -5 if negative else 0,
                                     'trust':3 if positive else -3 if negative else 0,'familiarity':1}
        signal=infer_emotion(output.text)
        if signal:ctx.state['emotion']=plain(signal)
        return signal
