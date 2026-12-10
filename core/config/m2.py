def extend(defaults, schema):
    def obj(p): return {'type':'object','properties':p,'required':list(p),'additionalProperties':False}
    def integer(a,b): return {'type':'integer','minimum':a,'maximum':b}
    string={'type':'string'}
    boolean={'type':'boolean'}
    defaults['config_version']=2
    schema['properties']['config_version']={'const':2}
    defaults['identity'].update(person_overrides={},conversation_overrides={})
    defaults['memory'].update(enabled=True,provider='',extract_after_turns=5,max_items=300,min_confidence=.6,
        layer_limits={'world':4,'persona':4,'persona_person':4,'persona_session':6},total_top_k=12,
        persona_person_enabled=True,decay_half_life_days=180,importance_weight=1.0,pinned_decay_floor=1.0,
        decay_half_life_by_kind={},migration_default_importance=0.5)
    defaults['aux']={'extract':'','compose':'','summary':'','judge':'','planner':'','proactive':'','relation':''}
    defaults['compression']={'enabled':True,'after_rounds':40,'keep_recent':20,'minimum_rounds':3,'interval_s':180,'model_window':32768}
    defaults['relationship']={'preset':'generic','enforce_floor':False,'floors':{'affection':0,'trust':0,'familiarity':0},'model_extract':False}
    defaults['tools']={'enabled':True,'max_rounds':30,'timeout_s':60,'result_limit':8000,'approval_timeout_s':120,'user_allowlist':[]}
    defaults['mcp']={'servers':[]}
    defaults['proactive'].update(daily_cap=8,cooldown_min=30,quiet_hours=['00:30','08:00'],timezone='Asia/Shanghai',poll_s=30,backoff_s=300)
    mode={'enum':['separate','hybrid','same']}
    schema['properties']['identity']=obj({'link_mode':mode,'person_overrides':{'type':'object','additionalProperties':mode},'conversation_overrides':{'type':'object','additionalProperties':mode}})
    schema['properties']['memory']=obj({'backend':{'enum':['builtin','provider']},'enabled':boolean,'provider':string,
       'extract_after_turns':integer(1,1000),'max_items':integer(1,100000),'min_confidence':{'type':'number','minimum':0,'maximum':1},
       'layer_limits':obj({k:integer(0,100) for k in ('world','persona','persona_person','persona_session')}),
       'total_top_k':integer(1,100),'persona_person_enabled':boolean,
       'decay_half_life_days':{'type':'number','minimum':1,'maximum':36500},
       'importance_weight':{'type':'number','minimum':0,'maximum':10},
       'pinned_decay_floor':{'type':'number','minimum':0,'maximum':1},
       'migration_default_importance':{'type':'number','minimum':0,'maximum':1},
       'decay_half_life_by_kind':{'type':'object','additionalProperties':{'type':'number','minimum':1,'maximum':36500}}})
    schema['properties']['aux']=obj({k:string for k in defaults['aux']})
    schema['properties']['trigger']['properties']['judge']['properties']['mode']={'enum':['off','shadow','on']}
    schema['properties']['compression']=obj({'enabled':boolean,**{k:integer(1,1000000) for k in ('after_rounds','keep_recent','minimum_rounds','interval_s','model_window')}})
    schema['properties']['relationship']=obj({'preset':{'enum':['generic','lover']},'enforce_floor':boolean,'floors':obj({k:integer(0,100) for k in defaults['relationship']['floors']}),'model_extract':boolean})
    schema['properties']['tools']=obj({'enabled':boolean,'max_rounds':integer(1,30),'timeout_s':integer(1,60),'result_limit':integer(1,8000),'approval_timeout_s':integer(1,120),'user_allowlist':{'type':'array','items':string}})
    schema['properties']['mcp']=obj({'servers':{'type':'array','items':obj({'id':string,'enabled':boolean,'command':string,'args':{'type':'array','items':string},'env_names':{'type':'array','items':string}})}})
    schema['properties']['proactive']=obj({'enabled':boolean,'mode':{'enum':['rules','planner']},'daily_cap':integer(1,100),'cooldown_min':integer(1,1440),
       'quiet_hours':{'type':'array','items':{'type':'string','pattern':'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$'},'minItems':2,'maxItems':2},'timezone':string,'poll_s':integer(1,3600),'backoff_s':integer(1,86400)})
    schema['properties'].update({})
    schema['required']=list(defaults)
