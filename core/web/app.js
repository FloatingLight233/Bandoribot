'use strict';
const $ = s => document.querySelector(s);
const state = {page:'', conversation:null, conversations:[], personas:[], active:new Map(), config:null, dirty:false, draft:'', trace:null, optimistic:[], flowTimer:null};
const titles = {overview:'概览',chat:'聊天室',config:'核心配置',personas:'人格',plugins:'插件',flow:'运行流程',trace:'运行追踪'};
function node(tag, text, cls) { const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(cls)n.className=cls; return n; }
function notice(text=''){ $('#notice').textContent=text; }
async function api(path, method='GET', data){ const r=await fetch('/api/v1'+path,{method,headers:method==='GET'?{}:{'Content-Type':'application/json'},body:method==='GET'?undefined:JSON.stringify(data??{})}); const type=r.headers.get('content-type')||''; const value=type.includes('application/json')?await r.json():{error:await r.text()}; if(!r.ok)throw Error(value.error||'请求失败'); return value; }
function button(text, fn, cls=''){const b=node('button',text,cls);b.addEventListener('click',async()=>{b.disabled=true;notice();try{await fn();}catch(e){notice(e.message);}finally{if(!b.dataset.managed)b.disabled=false;}});return b;}
function card(title,desc){const c=node('div',undefined,'card');if(title)c.append(node('h2',title));if(desc)c.append(node('p',desc,'muted'));return c;}
function field(parent,label,value,type='text'){const l=node('label',label);const input=node('input');input.type=type;input.value=value; l.append(input);parent.append(l);return input;}
async function refreshStatus(){try{const s=await api('/status');$('#mode').textContent=s.demo?'演示模式 · Fake LLM':'真实模型已配置';$('#mode').classList.toggle('demo',s.demo);return s;}catch(e){$('#mode').textContent='连接失败';throw e;}}
async function render(){if(state.flowTimer){clearInterval(state.flowTimer);state.flowTimer=null;}const page=location.hash.slice(1)||'overview';if(state.dirty&&page!==state.page&&!confirm('配置尚未保存，确定离开？')){location.hash=state.page;return;}state.dirty=false;state.page=page in titles?page:'overview';$('#title').textContent=titles[state.page];document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('active',a.hash==='#'+state.page));document.body.classList.remove('menu-open');const content=$('#content');content.replaceChildren();content.className='';notice();try{await refreshStatus();await views[state.page](content);}catch(e){notice(e.message);}}
const views={
 async overview(host){const [s,usage]=await Promise.all([api('/status'),api('/usage')]);const hero=node('div',undefined,'hero');hero.append(node('span','核心已就绪','pill'),node('h2','让每一次对话，都有清晰的来路。'));hero.append(node('p','从输入归一化到原子提交，11 个阶段共同组成可追踪、可替换、彼此隔离的聊天核心。'));hero.append(button('开始对话 →',()=>{location.hash='chat';}));host.append(hero);const grid=node('div',undefined,'grid');for(const [name,value,desc] of [['对话回合',s.turns,'已提交的本地回合'],['会话',s.conversations,'历史与上下文独立保存'],['正在处理',s.active_turns,'可随时停止当前生成']]){const c=card(name,desc);c.append(node('div',String(value),'stat'));grid.append(c);}const flow=card('核心流水线','每个阶段均执行契约校验；提交阶段只开放受限子步骤。');flow.classList.add('wide');flow.append(node('pre','S0 接入 → S1 归一化 → S2 身份 → S3 触发\nS4 上下文 → S5 Prompt → S6 模型 → S7 校验\nS8 分段 → S9 发送 → S10 提交'));grid.append(flow);if(s.demo){const c=card('当前使用演示模型','无需密钥即可验证核心、人格与插件；在核心配置中添加 OpenAI-compatible 提供商后开始真实聊天。');c.classList.add('wide');grid.append(c);}if(s.recent_errors.length||s.failed_commits.length){const c=card('近期异常');for(const e of s.recent_errors)c.append(node('p',e.turn_id+' · '+e.outcome,'muted'));for(const tid of s.failed_commits)c.append(button('仅重试提交 '+tid.slice(0,8),async()=>{await api('/turns/'+tid+'/retry-commit','POST');await render();}));c.classList.add('wide');grid.append(c);}const usageCard=card('Token 消耗','按最近保存的回合 trace 汇总；包含主模型、Agent 轮次和辅助任务。');usageCard.classList.add('wide');const totals=usage.total||{};const statRow=node('div',undefined,'usage-stats');for(const [label,value] of [['总 Token',totals.total||0],['输入',totals.prompt||0],['输出',totals.completion||0]]){const box=node('div',undefined,'usage-stat');box.append(node('strong',String(value)),node('span',label));statRow.append(box);}usageCard.append(statRow);
const convTable=node('table');const head=node('tr');for(const label of ['会话','回合','输入','输出','合计'])head.append(node('th',label));convTable.append(head);for(const row of (usage.by_conversation||[]).slice(0,8)){const tr=node('tr');tr.append(node('td',row.conversation_title||row.conversation_key.slice(0,16)),node('td',String(row.turns)),node('td',String(row.prompt)),node('td',String(row.completion)),node('td',String(row.total)));convTable.append(tr);}usageCard.append(convTable);const callDetail=node('details');callDetail.append(node('summary','最近单次调用'));const callTable=node('table');const ch=node('tr');for(const label of ['时间','会话','类型','输入','输出','合计'])ch.append(node('th',label));callTable.append(ch);for(const row of (usage.calls||[]).slice(0,12)){const tr=node('tr');tr.append(node('td',new Date(row.created_at*1000).toLocaleTimeString()),node('td',(row.conversation_title||'').slice(0,18)),node('td',row.task||row.kind),node('td',String(row.prompt)),node('td',String(row.completion)),node('td',String(row.total)));callTable.append(tr);}callDetail.append(callTable);usageCard.append(callDetail);grid.append(usageCard);host.append(grid);},
 async chat(host){state.conversations=await api('/conversations');state.personas=await api('/personas');if(!state.conversations.length){await api('/conversations','POST',{});state.conversations=await api('/conversations');}if(!state.conversations.some(c=>c.key===state.conversation))state.conversation=state.conversations[0].key;const layout=node('div',undefined,'chat-layout');const sessions=card('会话');sessions.classList.add('sessions');sessions.append(button('＋ 新会话',async()=>{const c=await api('/conversations','POST',{title:'会话 '+(state.conversations.length+1)});state.conversation=c.key;state.draft='';await render();}));for(const c of state.conversations){const row=node('div',undefined,'session-row');const pick=button(c.title,async()=>{state.draft=$('#message')?.value||'';state.conversation=c.key;state.draft='';await render();},'session'+(c.key===state.conversation?' selected':''));pick.title=c.title;const acts=node('div',undefined,'session-actions');acts.append(button('✎',async()=>{const title=prompt('重命名会话',c.title);if(title===null)return;const next=title.trim();if(!next)return;await api('/conversations/'+encodeURIComponent(c.key),'PUT',{title:next});state.conversations=await api('/conversations');await render();notice('会话已重命名。');},'session-action'));acts.append(button('✕',async()=>{if(!confirm('删除会话「'+c.title+'」？消息、回合和会话级记忆会被删除。'))return;await api('/conversations/'+encodeURIComponent(c.key),'DELETE');state.optimistic=state.optimistic.filter(x=>x.conversation!==c.key);state.active.delete(c.key);state.conversations=await api('/conversations');if(state.conversation===c.key)state.conversation=state.conversations[0]?.key||null;await render();notice('会话已删除。');},'session-action danger'));row.append(pick,acts);sessions.append(row);}const main=card();main.classList.add('chat-main');const toolbar=node('div',undefined,'chat-toolbar');toolbar.append(node('strong','本地聊天室'));const select=node('select');select.setAttribute('aria-label','会话人格');const reset=node('option','跟随默认人格');reset.value='';select.append(reset);for(const p of state.personas){const o=node('option',p.name);o.value=p.id;select.append(o);}select.value=state.conversations.find(c=>c.key===state.conversation)?.persona||'';select.addEventListener('change',async()=>{try{await api('/personas/binding','PUT',{conversation_key:state.conversation,persona:select.value});notice('人格绑定已更新，下一轮生效。');}catch(e){notice(e.message);}});toolbar.append(select);const messages=node('div',undefined,'messages');messages.id='messages';const composer=node('div',undefined,'composer');const text=node('textarea');text.id='message';text.placeholder='发送消息，开始对话…';text.setAttribute('aria-label','消息');text.value=state.draft;text.addEventListener('input',()=>state.draft=text.value);const controls=node('div',undefined,'row');const status=node('span','Enter 发送 · Shift+Enter 换行','hint');status.id='chat-status';const actions=node('div',undefined,'row');const stop=button('停止',async()=>{const tid=state.active.get(state.conversation);if(tid&&tid!=='submitting')await api('/turns/'+tid+'/cancel','POST');},'danger');stop.id='stop';const send=button('发送 ↑',sendMessage,'primary');send.id='send';send.dataset.managed='1';text.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();send.click();}});actions.append(stop,send);controls.append(status,actions);composer.append(text,controls);main.append(toolbar,messages,composer);layout.append(sessions,main);host.append(layout);await loadMessages();updateChatControls();},
 async config(host){
  const response=await api('/config');
  const values=response.values;
  state.config=values;
  const stack=node('div',undefined,'stack');
  const models=card('模型提供商','可直接填写 API Key，保存后新回合生效；密钥不会回显。也可使用环境变量。Base URL 填写提供商的 API 根地址。');
  const list=node('div');models.append(list);
  function provider(p){
    const c=node('div',undefined,'provider');
    const fs=node('div',undefined,'fields');const refs={};
    for(const[k,l]of [['id','标识'],['model','模型名称'],['base_url','Base URL'],['key_env','密钥环境变量名（可选）']])refs[k]=field(fs,l,p[k]||'');
    refs.api_key=field(fs,'API Key（直接填写）','','password');
    refs.api_key.placeholder=p.api_key_configured?'已保存，留空保留原密钥':'粘贴 API Key';
    refs.api_key.autocomplete='new-password';refs.api_key.spellcheck=false;
    refs.key_env.placeholder='可选，例如 DEEPSEEK_API_KEY';refs.key_env.autocomplete='off';
    const clearLabel=node('label');const clear=node('input');clear.type='checkbox';clear.className='key-clear';
    clearLabel.append(clear,document.createTextNode(' 清除已保存的 API Key（填写新值则替换）'));
    c.clearKey=clear;c.refs=refs;
    c.append(fs,node('p',p.api_key_configured?'密钥状态：已保存。直接填写的新密钥优先于环境变量。':'密钥状态：未保存。可直接填写，也可留空并设置环境变量。','muted'),clearLabel,
      button('移除此提供商',()=>{c.remove();state.dirty=true;},'danger'));
    list.append(c);
  }
  values.llm.providers.forEach(provider);
  models.append(button('＋ 添加提供商',()=>{provider({id:'provider-'+(list.children.length+1),model:'',base_url:'https://api.openai.com/v1',key_env:''});state.dirty=true;}));
  models.append(node('p','直接填写的密钥保存在本机 config.yaml 中，请妥善保管配置文件。日志会自动脱敏密钥。','muted'));
  const settings=card('核心参数','默认使用独立身份；记忆、judge、主动开口等设置见对应管理页。');
  const fields=node('div',undefined,'fields');const refs={};
  for(const[key,label]of [['total','总 token 预算'],['history','历史预算'],['history_rounds','历史轮数'],['minimum_rounds','保底轮数']])refs[key]=field(fields,label,values.budget[key],'number');
  const prefixes=field(fields,'触发前缀（逗号分隔）',values.trigger.prefixes.join(','));
  const timeout=field(fields,'模型超时（秒）',values.llm.timeout,'number');
  const attempts=field(fields,'最多调用次数',values.llm.attempts,'number');settings.append(fields);
  const advanced=card('高级配置','完整 JSON 中不返回已保存的密钥；省略或留空 api_key 保留原值，clear_api_key: true 可清除。');
  const details=node('details');details.append(node('summary','编辑完整配置'));
  const editor=node('textarea');editor.className='config-json';editor.value=JSON.stringify(values,null,2);let advancedChanged=false;
  editor.addEventListener('input',()=>{advancedChanged=true;state.dirty=true;});details.append(editor);advanced.append(details);
  const save=button('校验并保存',async()=>{
    let next;
    if(advancedChanged){next=JSON.parse(editor.value);}else{
      next=structuredClone(values);
      next.llm.providers=[...list.children].map(c=>({...Object.fromEntries(Object.entries(c.refs).map(([k,v])=>[k,v.value.trim()])),clear_api_key:c.clearKey.checked&&!c.refs.api_key.value.trim()}));
      for(const[k,input]of Object.entries(refs))next.budget[k]=Number(input.value);
      next.trigger.prefixes=prefixes.value.split(',').map(x=>x.trim()).filter(Boolean);
      // Trigger names live with each persona; the legacy global list is left untouched.
      next.llm.timeout=Number(timeout.value);next.llm.attempts=Number(attempts.value);
    }
    for(const[index,p]of(next.llm?.providers||[]).entries()){
      if(p.key_env&&!/^[A-Za-z_][A-Za-z0-9_]*$/.test(p.key_env))throw Error('第 '+(index+1)+' 个模型提供商：API Key 请填入直接输入框，环境变量名仅允许字母、数字和下划线。');
    }
    await api('/config','PUT',next);state.dirty=false;await render();notice('配置已保存，新回合生效。');
  },'primary');
  stack.addEventListener('input',()=>state.dirty=true);stack.append(models,settings,advanced,save);host.append(stack);
 },
 async personas(host){host.className='stack';const ps=await api('/personas');let def='';try{def=(await api('/personas/default')).default;}catch(e){def='';}const top=card('默认人格','新会话和未单独绑定人格的会话使用这里的选择。');const fs=node('div',undefined,'fields');const pick=selectField(fs,'默认人格',ps.map(p=>({value:p.id,label:p.name+' · '+p.id})),def);top.append(fs,button('保存默认人格',async()=>{const value=await api('/personas/default','PUT',{persona:pick.value});await render();notice('默认人格已更新为 '+value.default+'。');},'primary'));host.append(top);const grid=node('div',undefined,'grid');for(const p of ps){const d=document.createElement('details');d.className='card persona-card';const summary=document.createElement('summary');summary.append(node('strong',p.name),node('span',' · '+p.id+' · v'+p.version,'muted'));if(p.id===def)summary.append(node('span','默认','pill'));d.append(summary);const body=node('div',undefined,'persona-body');d.append(body);d.addEventListener('toggle',async()=>{if(!d.open||d.dataset.loaded)return;d.dataset.loaded='1';body.append(node('p','加载中…','muted'));try{const info=await api('/personas/'+encodeURIComponent(p.id));body.replaceChildren();const trig=field(body,'触发名字（逗号分隔，随该人格生效）',(info.trigger_names||[]).join(','));const editors={};for(const f of info.files){const label=node('label',f.name+(f.name==='user.md'?'（可留空，最多 2000 字）':''));const ta=node('textarea');ta.className='persona-text';ta.value=f.text;ta.setAttribute('aria-label',f.name);label.append(ta);body.append(label);editors[f.name]=ta;}body.append(button('保存人格',async()=>{const files=Object.fromEntries(Object.entries(editors).map(([name,area])=>[name,area.value]));const trigger_names=trig.value.split(',').map(x=>x.trim()).filter(Boolean);await api('/personas/'+encodeURIComponent(p.id),'PUT',{files,trigger_names});await render();notice('人格已保存，下一轮生效。');},'primary'));}catch(e){body.replaceChildren(node('p',e.message,'muted'));}});grid.append(d);}host.append(grid);},
 async plugins(host){
  host.className='stack';
  const ps=await api('/plugins');
  const stageMap={ingress:'S0 接入',normalize:'S1 归一化',session:'S2 身份',trigger:'S3 触发',context:'S4 上下文','prompt.compile':'S5 Prompt','llm.invoke':'S6 模型',validate:'S7 校验',delivery:'S8 分段',send:'S9 发送',commit:'S10 提交','commit.memory':'S10 记忆','commit.relation':'S10 关系','commit.audit':'S10 审计'};
  const top=card('已加载插件','仅加载本地受信插件。点击插件卡片展开设置；保存或切换开关后立即应用，下一回合生效。');
  top.append(button('重载全部插件',async()=>{await api('/plugins/reload','POST');await render();notice('插件已重载。');}));
  host.append(top);
  const list=node('div',undefined,'plugin-list');
  function schemaField(parent,key,definition,value,path,readers){
    const label=definition.title||key;const type=definition.type;
    if(type==='boolean'){const l=node('label',undefined,'switch-row');const input=node('input');input.type='checkbox';input.className='plugin-switch';input.checked=!!value;l.append(input,document.createTextNode(label));parent.append(l);readers.push({path,read:()=>input.checked});return;}
    if(type==='integer'||type==='number'){const input=field(parent,label,value,'number');if(definition.minimum!==undefined)input.min=definition.minimum;if(definition.maximum!==undefined)input.max=definition.maximum;input.step=type==='integer'?'1':'any';readers.push({path,read:()=>type==='integer'?parseInt(input.value,10):Number(input.value)});return;}
    if(definition.enum){const input=selectField(parent,label,definition.enum,value);readers.push({path,read:()=>input.value});return;}
    if(type==='string'&&((definition.maxLength||0)>200||['addition','reply','prompt','description','content'].includes(key))){
      const l=node('label',label);const input=node('textarea');input.value=value??'';if(definition.maxLength)input.maxLength=definition.maxLength;l.append(input);parent.append(l);readers.push({path,read:()=>input.value});return;
    }
    if(type==='array'||type==='object'){
      const l=node('label',label+'（JSON）');const input=node('textarea');input.className='config-json';input.value=JSON.stringify(value??(type==='array'?[]:{}),null,2);l.append(input);parent.append(l);readers.push({path,read:()=>JSON.parse(input.value)});return;
    }
    const input=field(parent,label,value??'');if(definition.maxLength)input.maxLength=definition.maxLength;readers.push({path,read:()=>input.value});
  }
  function schemaFields(parent,schema,values,readers,prefix=''){
    const properties=schema&&schema.properties?schema.properties:{};
    for(const [key,definition] of Object.entries(properties)){
      const path=prefix?prefix+'.'+key:key;
      if(definition.type==='object'&&definition.properties){const group=node('fieldset');group.append(node('legend',definition.title||key));const inner=node('div',undefined,'fields');schemaFields(inner,definition,values?.[key]??{},readers,path);group.append(inner);parent.append(group);}
      else schemaField(parent,key,definition,values?.[key]??definition.default??'',path,readers);
    }
  }
  function readValues(readers){const result={};for(const item of readers){const parts=item.path.split('.');let target=result;for(const part of parts.slice(0,-1))target=target[part]=target[part]||{};target[parts[parts.length-1]]=item.read();}return result;}
  for(const p of ps){
    const d=document.createElement('details');d.className='plugin-card';
    const summary=node('summary');const title=node('div',undefined,'plugin-title');title.append(node('strong',p.name),node('span',' · '+p.id+' · v'+p.version,'muted'));summary.append(title);const state=node('span',p.state==='enabled'?'已启用':'已停用','pill '+(p.state==='enabled'?'enabled':'disabled'));summary.append(state);
    if(p.attach&&p.attach.length)summary.append(node('span',p.attach.length+' 个挂载点','hint'));
    d.append(summary);
    const body=node('div',undefined,'plugin-body');if(p.description)body.append(node('p',p.description,'muted'));if(p.error)body.append(node('p',p.error,'muted'));
    const readers=[];const fields=node('div',undefined,'fields');schemaFields(fields,p.config_schema,p.config||{},readers);
    if(!readers.length)body.append(node('p','此插件没有可配置项。','muted'));else body.append(fields);
    if(p.attach&&p.attach.length){const attach=node('div',undefined,'plugin-attach');attach.append(node('p','挂载点：','muted'));for(const a of p.attach)attach.append(node('span',(stageMap[a.stage]||a.stage)+' · '+a.op+' · '+a.phase,'pill'));body.append(attach);}
    const actions=node('div',undefined,'row');
    actions.append(button('保存设置并应用',async()=>{const config=readValues(readers);await api('/plugins','PUT',{id:p.id,enabled:p.state==='enabled',config});await render();notice(p.name+' 设置已应用。');},'primary'));
    actions.append(button(p.state==='enabled'?'停用':'启用',async()=>{const config=readValues(readers);await api('/plugins','PUT',{id:p.id,enabled:p.state!=='enabled',config});await render();notice(p.name+(p.state==='enabled'?' 已停用。':' 已启用。'));},p.state==='enabled'?'danger':''));
    body.append(actions);d.append(body);list.append(d);
  }
  host.append(list);
},
 async flow(host){
  host.className='stack';
  const box=node('div');
  async function draw(){
    const data=await api('/flow');
    box.replaceChildren();
    const active=new Set((data.active||[]).map(x=>x.stage));
    const intro=card('当前运行流程','左侧为输入通道，中间为 S0–S10 主流水线，右侧为输出通道。启用的插件显示在对应阶段的挂载点；高亮表示当前回合正在执行的阶段。');
    intro.append(node('p','输入：'+data.inputs.join('、')+' · 输出：'+data.outputs.join('、'),'muted'));
    box.append(intro);
    const layout=node('div',undefined,'flow-layout');
    const input=card('输入');input.classList.add('flow-side');
    for(const name of data.inputs)input.append(node('div','⇢ '+name,'flow-channel'));
    input.append(node('div','QQ（预留）','flow-channel muted'));
    for(const p of data.plugins.filter(p=>p.state==='enabled'&&p.attach.some(a=>a.stage==='ingress')))input.append(node('div','插件：'+p.name,'flow-plugin'));
    layout.append(input);
    const pipeline=card('S0 → S10');pipeline.classList.add('flow-main');
    const stages=node('div',undefined,'flow-stages');
    for(const stage of data.stages){const item=node('div',undefined,'flow-stage'+(active.has(stage.stage)?' active':''));item.append(node('strong',stage.id),node('span',stage.label),node('small',stage.stage));const hooks=[];for(const p of data.plugins.filter(p=>p.state==='enabled'))for(const a of p.attach)if(a.stage===stage.stage||(stage.stage==='commit'&&a.stage.startsWith('commit.')))hooks.push(p.name+' · '+a.op+' · '+a.phase);for(const hook of hooks)item.append(node('div',hook,'flow-plugin'));stages.append(item);}pipeline.append(stages);layout.append(pipeline);
    const output=card('输出');output.classList.add('flow-side');
    for(const name of data.outputs)output.append(node('div','⇢ '+name,'flow-channel'));
    output.append(node('div','Live2D / 语音（预留）','flow-channel muted'));
    for(const p of data.plugins.filter(p=>p.state==='enabled'&&p.attach.some(a=>a.stage==='send')))output.append(node('div','插件：'+p.name,'flow-plugin'));
    layout.append(output);box.append(layout);
    const pluginList=card('已启用插件的挂载点');for(const p of data.plugins.filter(p=>p.state==='enabled')){const row=node('div',undefined,'flow-plugin-row');row.append(node('strong',p.name));row.append(node('span',p.attach.length?p.attach.map(a=>a.stage+'/'+a.op+'/'+a.phase).join(' · '):'能力插件（channel/tool/memory）','muted'));pluginList.append(row);}if(!data.plugins.some(p=>p.state==='enabled'))pluginList.append(node('p','当前没有启用的插件。','muted'));box.append(pluginList);
    const links=card('插件连接关系','输入型插件接在入口，输出型插件接在发送端，其余插件接在两个阶段之间。');
    const stageIndex={ingress:0,normalize:1,session:2,trigger:3,context:4,'prompt.compile':5,'llm.invoke':6,validate:7,delivery:8,send:9,commit:10};
    let linkCount=0;for(const p of data.plugins.filter(p=>p.state==='enabled'))for(const a of p.attach){const index=stageIndex[a.stage];const from=index===0?'输入':'S'+(index-1);const to=index===10?'S10':index===9?'输出':'S'+index;links.append(node('div',p.name+'：'+from+' → '+to+'（'+a.op+' / '+a.phase+'）','flow-link'));linkCount++;}
    if(!linkCount)links.append(node('p','当前没有启用插件挂载。','muted'));box.append(links);
    if(data.active&&data.active.length){const live=card('实时');for(const a of data.active)live.append(node('p','回合 '+a.turn_id.slice(0,10)+' 正在执行 '+a.stage,'muted'));box.append(live);}
  }
  host.append(box);await draw();state.flowTimer=setInterval(()=>{if(state.page==='flow')draw().catch(()=>{});},2000);
 },
 async trace(host){
  host.className='stack';
  const traces=await api('/traces');
  const stageNames={ingress:'S0 接入',normalize:'S1 归一化',session:'S2 身份',trigger:'S3 触发',context:'S4 上下文','prompt.compile':'S5 Prompt','llm.invoke':'S6 模型',validate:'S7 校验',delivery:'S8 分段',send:'S9 发送',commit:'S10 提交'};
  const layout=node('div',undefined,'trace-layout');
  const list=card('近期回合','左侧是易读摘要，点击后右侧显示阶段、插件与用量明细。');list.classList.add('trace-list');
  const detail=card('回合详情');const body=node('div');detail.append(body);
  async function show(t){
    body.replaceChildren(node('p','加载中…','muted'));
    const raw=await api('/traces/'+t.turn_id);const panel=node('div',undefined,'stack');
    const head=node('div',undefined,'trace-head');head.append(node('span',t.outcome,'pill '+t.outcome),node('strong',t.conversation_title||'本地会话'),node('span',new Date(t.created_at*1000).toLocaleString(),'muted'));panel.append(head);
    if(t.user_text)panel.append(node('p','用户：'+t.user_text,'trace-user'));
    const token=node('p','Token：输入 '+(t.tokens?.prompt||0)+' · 输出 '+(t.tokens?.completion||0)+' · 合计 '+(t.tokens?.total||0),'muted');panel.append(token);
    const timeline=node('div',undefined,'trace-timeline');const stages=raw.filter(e=>e.event==='stage');for(const e of stages){const row=node('div',undefined,'trace-line');row.append(node('strong',stageNames[e.stage]||e.stage));if(e.latency_ms!==undefined)row.append(node('span',e.latency_ms+' ms','muted'));if(e.status)row.append(node('span',e.status,'muted'));timeline.append(row);}panel.append(timeline);
    const pluginEvents=raw.filter(e=>e.event==='plugin');if(pluginEvents.length){const box=card('插件');for(const e of pluginEvents)box.append(node('div',e.stage+' · '+(e.plugin_id||'')+' · '+e.op+' · '+(e.changed?'修改':'未改')+' · '+(e.latency_ms||0)+' ms','trace-line'));panel.append(box);}
    const hasAgent=raw.some(e=>e.event==='agent.model'&&e.usage);const usageEvents=raw.filter(e=>e.usage&&!(hasAgent&&e.event==='usage'));if(usageEvents.length){const box=card('调用用量');for(const e of usageEvents){const u=e.usage||{};box.append(node('div',(e.task||e.event)+' · 输入 '+(u.prompt_tokens||0)+' · 输出 '+(u.completion_tokens||0)+' · 合计 '+(u.total_tokens||((u.prompt_tokens||0)+(u.completion_tokens||0))),'trace-line'));}panel.append(box);}
    const rawBox=node('details');rawBox.append(node('summary','原始 trace JSON'));rawBox.append(node('pre',JSON.stringify(raw,null,2)));panel.append(rawBox);body.replaceChildren(panel);
  }
  for(const t of traces){const item=button('',async()=>show(t),'trace-item');const title=node('div',undefined,'trace-summary-title');title.append(node('strong',new Date(t.created_at*1000).toLocaleString()),node('span',t.outcome,'pill '+t.outcome));item.append(title,node('div',(t.conversation_title||'本地会话')+(t.tokens?' · '+(t.tokens.total||0)+' tok':''),'trace-summary-meta'),node('div',t.user_text||'（无用户文本）','trace-summary-user'));list.append(item);}
  if(!traces.length)list.append(node('p','还没有回合记录。','muted'));
  layout.append(list,detail);host.append(layout);if(traces.length)await show(traces[0]);
 }
};
function updateChatControls(){const tid=state.active.get(state.conversation);const submitting=tid==='submitting';const busy=!!tid&&!submitting;if($('#send'))$('#send').disabled=!!tid;if($('#stop'))$('#stop').disabled=!busy;if($('#chat-status'))$('#chat-status').textContent=busy?'正在处理… 可停止当前回合':submitting?'正在发送…':'Enter 发送 · Shift+Enter 换行';}
function pendingBubble(item){const b=node('div',item.text,'bubble user pending'+(item.failed?' failed':''));b.append(node('small','你 · '+(item.failed?'未提交':'发送中…')));return b;}
function appendPending(item){const host=$('#messages');if(!host||state.conversation!==item.conversation||$('#pending-'+item.id))return;const empty=host.querySelector('.empty');if(empty)empty.remove();const b=pendingBubble(item);b.id='pending-'+item.id;host.append(b);host.scrollTop=host.scrollHeight;}
async function loadMessages(){
  if(state.page!=='chat'||!$('#messages'))return;
  const cid=state.conversation;
  const msgs=await api('/messages?conversation_key='+encodeURIComponent(cid));
  if(cid!==state.conversation||!$('#messages'))return;
  const pending=state.optimistic.filter(o=>o.conversation===cid).filter(o=>!(o.turnId&&msgs.some(m=>m.turn_id===o.turnId)));
  state.optimistic=state.optimistic.filter(o=>o.conversation!==cid).concat(pending);
  const host=$('#messages');host.replaceChildren();
  if(!msgs.length&&!pending.length){const e=node('div',undefined,'empty');e.append(node('strong','你好，今天想聊些什么？'),node('div','每个会话都拥有独立的上下文。'));host.append(e);}
  for(const m of msgs){const b=node('div',m.content,'bubble '+m.role);b.append(node('small',(m.role==='user'?'你':m.persona)+' · '+new Date(m.created_at*1000).toLocaleTimeString()+(m.receipt?' · '+m.receipt.status+(m.source==='proactive'?' · 主动':'')+(m.emotion?' · '+m.emotion:''):'')));host.append(b);}
  for(const item of pending){const b=pendingBubble(item);b.id='pending-'+item.id;host.append(b);}
  host.scrollTop=host.scrollHeight;
}
async function sendMessage(){
  const input=$('#message');
  if(!input||!input.value.trim()||state.active.has(state.conversation)){updateChatControls();return;}
  const cid=state.conversation;const text=input.value;
  const item={id:Date.now().toString(36)+Math.random().toString(36).slice(2,6),turnId:null,conversation:cid,text,failed:false};
  state.optimistic.push(item);state.active.set(cid,'submitting');
  input.value='';state.draft='';appendPending(item);updateChatControls();
  try{
    const r=await api('/turns','POST',{conversation_key:cid,text});
    item.turnId=r.turn_id;state.active.set(cid,r.turn_id);updateChatControls();pollTurn(cid,r.turn_id);
  }catch(e){
    state.optimistic=state.optimistic.filter(x=>x!==item);state.active.delete(cid);
    input.value=text;state.draft=text;await loadMessages().catch(()=>{});notice(e.message);updateChatControls();
  }
}
async function pollTurn(cid,tid){
  try{
    for(;;){
      await new Promise(r=>setTimeout(r,450));
      const result=await api('/turns/'+tid);
      if(result.outcome==='running')continue;
      state.active.delete(cid);
      if(state.page==='chat'&&state.conversation===cid){
        if(result.outcome!=='ok'){
          const item=state.optimistic.find(o=>o.turnId===tid);
          if(item)item.failed=true;
        }
        await loadMessages();updateChatControls();
        if(result.outcome!=='ok')notice('回合状态：'+result.outcome+(result.error?' · '+result.error:''));
        const receipts=result.committed?.receipts||[];
        if(receipts.some(r=>r.status!=='delivered'))notice('部分分段未确认送达：'+receipts.map(r=>r.status).join('、'));
      }
      refreshStatus().catch(()=>{});return;
    }
  }catch(e){state.active.delete(cid);const item=state.optimistic.find(o=>o.turnId===tid);if(item)item.failed=true;await loadMessages().catch(()=>{});notice(e.message);updateChatControls();}
}
$('#menu').addEventListener('click',()=>document.body.classList.toggle('menu-open'));
window.addEventListener('hashchange',render);window.addEventListener('beforeunload',e=>{if(state.dirty){e.preventDefault();e.returnValue='';}});window.addEventListener('DOMContentLoaded',render);
