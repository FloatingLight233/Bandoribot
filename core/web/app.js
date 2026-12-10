'use strict';
const $ = s => document.querySelector(s);
const state = {page:'', conversation:null, conversations:[], personas:[], active:new Map(), config:null, dirty:false, draft:'', trace:null, optimistic:[], flowTimer:null};
// Page titles and workspace navigation share this single ordered definition.
const titles = {overview:'概览',chat:'聊天室',config:'核心配置',personas:'人格',plugins:'插件',trace:'运行追踪',flow:'运行流程',memory:'记忆',identity:'身份共享',relationships:'关系与情绪',proactive:'主动开口',tools:'工具与 MCP',summaries:'摘要与冷历史',jobs:'后台任务'};
function node(tag, text, cls) { const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(cls)n.className=cls; return n; }
function renderNavigation(){
  const links=Object.entries(titles).map(([key,title])=>{
    const link=node('a',title);link.href='#'+key;return link;
  });
  $('#workspace-nav').replaceChildren(...links);
}
function notice(text=''){ $('#notice').textContent=text; }
async function api(path, method='GET', data){ const r=await fetch('/api/v1'+path,{method,headers:method==='GET'?{}:{'Content-Type':'application/json'},body:method==='GET'?undefined:JSON.stringify(data??{})}); 
const type=r.headers.get('content-type')||''; 
const value=type.includes('application/json')?await r.json():{error:await r.text()}; 
if(!r.ok)throw Error(value.error||'请求失败'); return value; }
function button(text, fn, cls=''){
  const b=node('button',text,cls);
  b.addEventListener('click',async()=>{b.disabled=true;notice();try{await fn();}catch(e){notice(e.message);}finally{if(!b.dataset.managed)b.disabled=false;}});return b;}
function pluginModelOptions(response,value){
  const values=response.values;
  const providers=values.llm.providers;
  const planner=values.aux?.planner;
  const fallback=planner?'跟随核心 planner（'+planner+'）':'跟随核心默认模型路由';
  const options=[{value:'',label:fallback},...providers.map(p=>({value:p.id,label:p.id+' · '+p.model}))];
  if(value&&!providers.some(p=>p.id===value))options.push({value,label:value+'（已不可用）'});
  return options;
}
function card(title,desc){const c=node('div',undefined,'card');if(title)c.append(node('h2',title));if(desc)c.append(node('p',desc,'muted'));return c;}
function field(parent,label,value,type='text'){const l=node('label',label);const input=node('input');input.type=type;input.value=value; l.append(input);parent.append(l);return input;}
async function refreshStatus(){try{const s=await api('/status');$('#mode').textContent=s.demo?'演示模式':'真实模型已配置';$('#mode').classList.toggle('demo',s.demo);return s;}catch(e){$('#mode').textContent='连接失败';throw e;}}
async function render(){
  if(state.flowTimer){clearInterval(state.flowTimer);state.flowTimer=null;}
  const page=location.hash.slice(1)||'overview';
  if(state.dirty&&page!==state.page&&!confirm('配置尚未保存，确定离开？')){location.hash=state.page;return;}state.dirty=false;state.page=page in titles?page:'overview';
  $('#title').textContent=titles[state.page];document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('active',a.hash==='#'+state.page));
  document.body.classList.remove('menu-open');const content=$('#content');
  content.replaceChildren();content.className='';notice();
  try{await refreshStatus();await views[state.page](content);}catch(e){notice(e.message);}}
function readProvider(c){
  const provider=Object.fromEntries(Object.entries(c.refs).map(([key,input])=>[key,input.value.trim()]));
  provider.clear_api_key=c.clearKey.checked&&!provider.api_key;
  return provider;
}
function providerProbeSummary(result){
  if(!result.ok)return '测试失败：'+(result.error||'提供商未返回有效回复');
  const ms=value=>typeof value==='number'&&Number.isFinite(value)?Math.round(value)+' ms':'未提供';
  const speedValue=value=>typeof value==='number'&&Number.isFinite(value)?value.toFixed(2)+' Token/s':'无法计算';
  const speed=typeof result.tokens_per_second==='number'&&Number.isFinite(result.tokens_per_second)
    ?speedValue(result.tokens_per_second)+'，端到端 '+speedValue(result.overall_tokens_per_second)
    :'提供商未返回输出 Token 用量';
  return '可用 · 首字延迟 '+ms(result.first_token_ms)+' · 总耗时 '+ms(result.total_ms)+' · 输出 '+(result.completion_tokens??'未知')+' Token · 生成速度 '+speed+'。';
}
function providerChoiceOptions(values,fallback,selected){
  const providers=values.llm?.providers||[];
  const options=[{value:'',label:fallback},...providers.map(p=>({value:p.id,label:p.id+' · '+(p.model||'未命名模型')}))];
  if(selected&&!providers.some(p=>p.id===selected))options.push({value:selected,label:selected+'（不存在，请重新选择）'});
  return options;
}
function personaCreateForm(host){
  const panel=node('details',undefined,'card');panel.append(node('summary','＋ 新增人格'));
  const name=field(panel,'人格名称','');const id=field(panel,'人格 ID（可选，留空自动生成）','');
  const triggers=field(panel,'触发词（逗号分隔，留空使用人格名称）','');
  const label=node('label','导入 .md（UFT-8）');const upload=node('input');upload.type='file';upload.accept='.md';upload.multiple=true;label.append(upload);panel.append(label);
  panel.append(node('p','普通 .md 自动作为 A_ 人设文件；soul.md、user.md 保留原用途。','muted'));
  const editors=node('div');panel.append(editors);let entries=[];
  function show(files){editors.replaceChildren();entries=Object.entries(files).map(([filename,text])=>{
    const l=node('label',filename);const area=node('textarea');area.className='persona-text';area.value=text;area.setAttribute('aria-label','新人格 '+filename);l.append(area);if(filename==='user.md')l.append(node('small','如需设置回复字数限制，请注明“仅限制原文”，以免影响附加输出。','muted'));editors.append(l);
    return {filename,original:text,initial:area.value,area};
  });}
  show({'A_persona.md':''});
  upload.addEventListener('change',async()=>{
    try{const files={};for(const f of upload.files){if(!f.name.toLowerCase().endsWith('.md'))throw Error('只允许导入 .md 文件');if(Object.hasOwn(files,f.name))throw Error('文件名重复');files[f.name]=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(await f.arrayBuffer());}if(Object.keys(files).length)show(files);state.dirty=true;notice();}
    catch(e){upload.value='';notice('导入失败：请使用 UTF-8 编码的 .md 文件。');}
  });
  panel.append(button('创建人格',async()=>{
    const files=Object.fromEntries(entries.map(e=>[e.filename,e.area.value===e.initial?e.original:e.area.value]));
    const words=triggers.value.split(/[,，\n]/).map(t=>t.trim()).filter(Boolean);
    await api('/personas','POST',{name:name.value.trim(),...(id.value.trim()?{id:id.value.trim()}:{}),files,...(words.length?{trigger_names:words}:{})});
    state.dirty=false;await render();notice('人格已创建');
  },'primary'));panel.addEventListener('input',()=>state.dirty=true);host.append(panel);
}
const views={
 async overview(host){const [s,usage]=await Promise.all([api('/status'),api('/usage')]);const hero=node('div',undefined,'hero');hero.append(node('span','核心已就绪','pill'),node('h2','和邦多利角色聊天'));hero.append(button('开始对话 →',()=>{location.hash='chat';}));host.append(hero);const grid=node('div',undefined,'grid');for(const [name,value,desc] of [['对话回合',s.turns],['会话',s.conversations],['正在处理',s.active_turns]]){const c=card(name,desc);c.append(node('div',String(value),'stat'));grid.append(c);}if(s.demo){const c=card('当前使用演示模型','无需密钥即可验证核心、人格与插件；在核心配置中添加 OpenAI-compatible 提供商后开始真实聊天。');c.classList.add('wide');grid.append(c);}if(s.recent_errors.length||s.failed_commits.length){const c=card('近期异常');for(const e of s.recent_errors)c.append(node('p',e.turn_id+' · '+e.outcome,'muted'));for(const tid of s.failed_commits)c.append(button('仅重试提交 '+tid.slice(0,8),async()=>{await api('/turns/'+tid+'/retry-commit','POST');await render();}));c.classList.add('wide');grid.append(c);}const usageCard=card('Token 消耗','按最近保存的回合 trace 汇总；包含主模型、Agent 轮次和辅助任务。');usageCard.classList.add('wide');const totals=usage.total||{};const statRow=node('div',undefined,'usage-stats');for(const [label,value] of [['总 Token',totals.total||0],['输入',totals.prompt||0],['输出',totals.completion||0]]){const box=node('div',undefined,'usage-stat');box.append(node('strong',String(value)),node('span',label));statRow.append(box);}usageCard.append(statRow);
const convTable=node('table');const head=node('tr');for(const label of ['会话','回合','输入','输出','合计'])head.append(node('th',label));convTable.append(head);for(const row of (usage.by_conversation||[]).slice(0,8)){const tr=node('tr');tr.append(node('td',row.conversation_title||row.conversation_key.slice(0,16)),node('td',String(row.turns)),node('td',String(row.prompt)),node('td',String(row.completion)),node('td',String(row.total)));convTable.append(tr);}usageCard.append(convTable);const callDetail=node('details');callDetail.append(node('summary','最近单次调用'));const callTable=node('table');const ch=node('tr');for(const label of ['时间','会话','类型','输入','输出','合计'])ch.append(node('th',label));callTable.append(ch);for(const row of (usage.calls||[]).slice(0,12)){const tr=node('tr');tr.append(node('td',new Date(row.created_at*1000).toLocaleTimeString()),node('td',(row.conversation_title||'').slice(0,18)),node('td',row.task||row.kind),node('td',String(row.prompt)),node('td',String(row.completion)),node('td',String(row.total)));callTable.append(tr);}callDetail.append(callTable);usageCard.append(callDetail);grid.append(usageCard);host.append(grid);},
 async chat(host){state.conversations=await api('/conversations');state.personas=await api('/personas');if(!state.conversations.length){await api('/conversations','POST',{});state.conversations=await api('/conversations');}if(!state.conversations.some(c=>c.key===state.conversation))state.conversation=state.conversations[0].key;const layout=node('div',undefined,'chat-layout');const sessions=card('会话');sessions.classList.add('sessions');sessions.append(button('＋ 新会话',async()=>{const c=await api('/conversations','POST',{title:'会话 '+(state.conversations.length+1)});state.conversation=c.key;state.draft='';await render();}));for(const c of state.conversations){const row=node('div',undefined,'session-row');const pick=button(c.title,async()=>{state.draft=$('#message')?.value||'';state.conversation=c.key;state.draft='';await render();},'session'+(c.key===state.conversation?' selected':''));pick.title=c.title;pick.dataset.channel=c.channel||'web';const acts=node('div',undefined,'session-actions');acts.append(button('✎',async()=>{const title=prompt('重命名会话',c.title);if(title===null)return;const next=title.trim();if(!next)return;await api('/conversations/'+encodeURIComponent(c.key),'PUT',{title:next});state.conversations=await api('/conversations');await render();notice('会话已重命名。');},'session-action'));acts.append(button('✕',async()=>{if(!confirm('删除会话「'+c.title+'」？消息、回合和会话级记忆会被删除。'))return;await api('/conversations/'+encodeURIComponent(c.key),'DELETE');state.optimistic=state.optimistic.filter(x=>x.conversation!==c.key);state.active.delete(c.key);state.conversations=await api('/conversations');if(state.conversation===c.key)state.conversation=state.conversations[0]?.key||null;await render();notice('会话已删除。');},'session-action danger'));row.append(pick,acts);sessions.append(row);}const main=card();main.classList.add('chat-main');const toolbar=node('div',undefined,'chat-toolbar');const currentConversation=state.conversations.find(c=>c.key===state.conversation);const external=currentConversation?.can_send===false;toolbar.append(node('strong',external?'外部通道记录 · '+currentConversation.channel:'本地聊天室'));const select=node('select');select.setAttribute('aria-label','会话人格');select.disabled=external;const reset=node('option','跟随默认人格');reset.value='';select.append(reset);for(const p of state.personas){const o=node('option',p.name);o.value=p.id;select.append(o);}select.value=state.conversations.find(c=>c.key===state.conversation)?.persona||'';select.addEventListener('change',async()=>{try{await api('/personas/binding','PUT',{conversation_key:state.conversation,persona:select.value});notice('人格绑定已更新，下一轮生效。');}catch(e){notice(e.message);}});toolbar.append(select);if(currentConversation){const id=node('small','会话 ID：'+JSON.parse(currentConversation.key)[3],'muted');id.title='主动回复白名单使用此 ID；会话改名不会改变 ID';toolbar.append(id);}const messages=node('div',undefined,'messages');messages.id='messages';const composer=node('div',undefined,'composer');const text=node('textarea');text.id='message';text.disabled=external;text.placeholder=external?'此会话来自外部通道，请在原通道发送消息。':'发送消息，开始对话…';text.setAttribute('aria-label','消息');text.value=state.draft;text.addEventListener('input',()=>state.draft=text.value);const controls=node('div',undefined,'row');const status=node('span','Enter 发送 · Shift+Enter 换行','hint');status.id='chat-status';const actions=node('div',undefined,'row');const stop=button('停止',async()=>{const tid=state.active.get(state.conversation);if(tid&&tid!=='submitting')await api('/turns/'+tid+'/cancel','POST');},'danger');stop.id='stop';const send=button('发送 ↑',sendMessage,'primary');send.id='send';send.dataset.managed='1';text.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();send.click();}});actions.append(stop,send);controls.append(status,actions);composer.append(text,controls);main.append(toolbar,messages,composer);layout.append(sessions,main);host.append(layout);await loadMessages();updateChatControls();},
 async config(host){
  const response=await api('/config');
  const values=response.values;
  state.config=values;
  const stack=node('div',undefined,'stack');
  const models=card('模型提供商','核心模型用于聊天回复与工具调用；调用失败时仍会按「最多调用次数」切换到其他提供商。记忆抽取在「记忆」页单独设置。');
  const core=selectField(models,'核心模型（主对话）',providerChoiceOptions(values,'自动（使用列表第一个提供商）',values.llm.primary||''),values.llm.primary||'');
  const list=node('div');models.append(list);
  function provider(p){
    const c=node('div',undefined,'provider');
    const fs=node('div',undefined,'fields');const refs={};
    for(const[k,l]of [['id','标识'],['model','模型名称'],['base_url','Base URL'],['key_env','密钥环境变量名（可选）']])refs[k]=field(fs,l,p[k]||'');
    refs.api_key=field(fs,'API Key','','password');
    refs.api_key.placeholder=p.api_key_configured?'已保存，留空保留原密钥':'粘贴 API Key';
    refs.api_key.autocomplete='new-password';refs.api_key.spellcheck=false;
    refs.key_env.placeholder='例如 DEEPSEEK_API_KEY';refs.key_env.autocomplete='off';
    const clearLabel=node('label');const clear=node('input');clear.type='checkbox';clear.className='key-clear';
    clearLabel.append(clear,document.createTextNode(' 清除已保存的 API Key（填写新值则替换）'));
    c.clearKey=clear;c.refs=refs;
    const result=node('p','尚未测试。测试会发送一次最多 256 Token 的生成请求，可能产生少量费用。','muted');
    result.setAttribute('role','status');result.setAttribute('aria-live','polite');
    let revision=0;
    c.addEventListener('input',()=>{revision++;result.textContent='配置已修改，请重新测试。';});
    const test=button('测试可用性与 Token 速度',async()=>{
      const version=revision;
      test.textContent='正在测试…';result.textContent='正在连接并生成测试文本，请稍候…';
      try{
        const seconds=Number(timeout.value);
        const body={provider:readProvider(c)};
        if(Number.isFinite(seconds)&&seconds>=1&&seconds<=120)body.timeout=seconds;
        const outcome=await api('/providers/test','POST',body);
        result.textContent=version===revision?providerProbeSummary(outcome):'测试期间配置已修改，请重新测试当前配置。';
      }catch(e){result.textContent=version===revision?'测试失败：'+e.message:'测试期间配置已修改，请重新测试当前配置。';}
      finally{test.textContent='测试可用性与 Token 速度';}
    });
    c.append(fs,node('p',p.api_key_configured?'密钥状态：已保存。直接填写的新密钥优先于环境变量。':'密钥状态：未保存。可直接填写，也可留空并设置环境变量。','muted'),clearLabel,
      test,result,button('移除此提供商',()=>{if(core.value===refs.id.value.trim())core.value='';c.remove();state.dirty=true;},'danger'));
    list.append(c);
  }
  values.llm.providers.forEach(provider);
  models.append(button('＋ 添加提供商',()=>{provider({id:'provider-'+(list.children.length+1),model:'',base_url:'https://api.openai.com/v1',key_env:''});state.dirty=true;}));
  models.append(node('p','直接填写的密钥保存在本机 config.yaml 中，请妥善保管配置文件。日志会自动脱敏密钥。','muted'));
  const settings=card('核心参数','默认使用独立身份；记忆、judge、主动开口等设置见对应管理页。');
  const fields=node('div',undefined,'fields');const refs={};
  for(const[key,label]of [['total','总 token 预算'],['persona','人格预算（固定值，超出时提示）'],['history','历史预算'],['history_rounds','历史轮数'],['minimum_rounds','保底轮数']])refs[key]=field(fields,label,values.budget[key],'number');
  const prefixes=field(fields,'触发前缀（逗号分隔）',values.trigger.prefixes.join(','));
  const timeout=field(fields,'模型超时（秒）',values.llm.timeout,'number');
  const attempts=field(fields,'最多调用次数',values.llm.attempts,'number');settings.append(fields);settings.append(node('p','人格预算为固定提示值，不会自动扩容，也不会截断人格。长人格仍需足够的总预算，并为历史、动态上下文、工具及输出保留空间；预算按字符保守估算。','muted'));
  const advanced=card('高级配置','完整 JSON 中不返回已保存的密钥；省略或留空 api_key 保留原值，clear_api_key: true 可清除。');
  const details=node('details');details.append(node('summary','编辑完整配置'));
  const editor=node('textarea');editor.className='config-json';editor.value=JSON.stringify(values,null,2);let advancedChanged=false;
  editor.addEventListener('input',()=>{advancedChanged=true;state.dirty=true;});details.append(editor);advanced.append(details);
  const save=button('校验并保存',async()=>{
    let next;
    if(advancedChanged){next=JSON.parse(editor.value);}else{
      next=structuredClone(values);
      next.llm.providers=[...list.children].map(readProvider);
      next.llm.primary=core.value;
      for(const[k,input]of Object.entries(refs))next.budget[k]=Number(input.value);
      next.trigger.prefixes=prefixes.value.split(',').map(x=>x.trim()).filter(Boolean);
      // Trigger names live with each persona.
      next.llm.timeout=Number(timeout.value);next.llm.attempts=Number(attempts.value);
    }
    if(next.llm?.primary&&!next.llm.providers?.some(p=>p.id===next.llm.primary))next.llm.primary='';
    for(const[index,p]of(next.llm?.providers||[]).entries()){
      if(p.key_env&&!/^[A-Za-z_][A-Za-z0-9_]*$/.test(p.key_env))throw Error('第 '+(index+1)+' 个模型提供商：API Key 请填入直接输入框，环境变量名仅允许字母、数字和下划线。');
    }
    await api('/config','PUT',next);state.dirty=false;await render();notice('配置已保存，新回合生效。');
  },'primary');
  stack.addEventListener('input',()=>state.dirty=true);stack.append(models,settings,advanced,save);host.append(stack);
 },
 async personas(host){
  host.className='stack';personaCreateForm(host);
  const ps=await api('/personas');let def='';try{def=(await api('/personas/default')).default;}catch(e){def='';}
  const top=card('默认人格');const fs=node('div',undefined,'fields');
  const pick=selectField(fs,'默认人格',ps.map(p=>({value:p.id,label:p.name+' · '+p.id})),def);
  top.append(fs,button('保存默认人格',async()=>{const value=await api('/personas/default','PUT',{persona:pick.value});
  await render();notice('默认人格已更新为 '+value.default+'。');},'primary'));
  host.append(top);const grid=node('div',undefined,'grid');
  for(const p of ps){const d=document.createElement('details');
    d.className='card persona-card';
    const summary=document.createElement('summary');
    summary.append(node('strong',p.name),node('span',' · '+p.id+' · v'+p.version,'muted'));
    if(p.id===def)summary.append(node('span','默认','pill'));
    summary.append(node('span',' · 人设 '+p.persona_chars+' 字 · user '+p.user_chars+' 字','muted'));
    if(p.over_recommended)summary.append(node('span','超出建议字数（可正常保存）','pill demo'));
    d.append(summary);const body=node('div',undefined,'persona-body');d.append(body);
    d.addEventListener('toggle',async()=>{if(!d.open||d.dataset.loaded)return;d.dataset.loaded='1';
      body.append(node('p','加载中…','muted'));
      try{const info=await api('/personas/'+encodeURIComponent(p.id));
        body.replaceChildren();
        body.append(node('p','建议 A+soul ≤ '+info.recommended_persona_chars+' 字，user.md ≤ '+info.recommended_user_chars+' 字，超字数不截断或阻止保存。长人设聊天时请按需调整总预算。','muted'));
        const trig=field(body,'触发名字（逗号分隔）',(info.trigger_names||[]).join(','));
        const editors={};for(const f of info.files){const label=node('label',f.name+(f.name==='user.md'?'（可留空，建议 2000 字）':''));
          const ta=node('textarea');ta.className='persona-text';ta.value=f.text;ta.setAttribute('aria-label',f.name);label.append(ta);
          if(f.name==='user.md')label.append(node('small','如需设置回复字数限制，请注明“仅限制原文”，以免影响附加输出。','muted'));
          body.append(label);editors[f.name]=ta;}
          body.append(button('保存人格',async()=>{const files=Object.fromEntries(Object.entries(editors).map(([name,area])=>[name,area.value]));
            const trigger_names=trig.value.split(',').map(x=>x.trim()).filter(Boolean);
            await api('/personas/'+encodeURIComponent(p.id),'PUT',{files,trigger_names});
            await render();notice('人格已保存，下一轮生效。');},'primary'));}catch(e){body.replaceChildren(node('p',e.message,'muted'));}});grid.append(d);}host.append(grid);},
 async plugins(host){
  host.className='stack';
  const ps=await api('/plugins');
  const versionText=value=>/^v/i.test(String(value))?String(value):'v'+value;
  const pluginPersonas=await api('/personas');
  const pluginConfig=await api('/config');
  const stageMap={ingress:'S0 接入',normalize:'S1 归一化',session:'S2 身份',trigger:'S3 触发',context:'S4 上下文','prompt.compile':'S5 Prompt','llm.invoke':'S6 模型',validate:'S7 校验',delivery:'S8 分段',send:'S9 发送',commit:'S10 提交','commit.memory':'S10 记忆','commit.relation':'S10 关系','commit.audit':'S10 审计'};
  const top=card('已加载插件','仅加载本地受信插件。点击插件卡片展开设置；保存或切换开关后立即应用，下一回合生效。');
  top.append(button('重载全部插件',async()=>{await api('/plugins/reload','POST');await render();notice('插件已重载。');}));
  host.append(top);
  const list=node('div',undefined,'plugin-list');
  function schemaField(parent,key,definition,value,path,readers){
    const label=definition.title||key;const type=definition.type;
    if(['conversations','plugin'].includes(definition['x-options-source'])){
      const microphone=definition['x-options-source']==='plugin';
      const input=selectField(parent,label,[{value:String(value??''),label:microphone?'正在读取选项…':(value||'请选择会话')}],String(value??''));
      const refresh=async()=>{
        const selected=input.value;
        try{
          const result=microphone?await api('/plugins/'+encodeURIComponent(definition['x-options-plugin'])+'/editor','POST',{operation:definition['x-options-operation']}):await api('/conversations');
          if(result.status==='error')throw Error(result.error);
          const options=microphone?[{value:String(definition.default??''),label:definition['x-options-default-label']||'使用默认选项'},...result[definition['x-options-items']||'items'].map(d=>({value:String(d.id),label:d.name}))]:[{value:'',label:'请选择现有会话'},...result.map(c=>({value:c.key,label:(c.title||'未命名会话')+' · '+JSON.parse(c.key)[1]+' · '+JSON.parse(c.key)[3]}))];
          if(selected&&!options.some(o=>o.value===selected))options.push({value:selected,label:microphone?'原选项不可用，请重新选择':'原会话不可用，请重新选择'});
          input.replaceChildren();for(const o of options){const item=node('option',o.label);item.value=o.value;input.append(item);}input.value=selected;
        }catch(e){
          input.replaceChildren();const unavailable=node('option',microphone?e.message:'会话列表读取失败，请刷新');unavailable.value=selected;input.append(unavailable);
        }
      };
      parent.append(button(microphone?'刷新选项':'刷新会话',refresh));refresh();
      readers.push({path,read:()=>microphone&&type==='integer'?Number(input.value):input.value});return;
    }
    if(definition.description)parent.append(node('p',definition.description,'muted'));
    if(definition['x-options-source']==='channels'){
      const input=field(parent,label,Array.isArray(value)?value.join(','):value||'');
      const hint=node('p','正在读取现有频道…','muted');parent.append(hint);
      const refresh=async()=>{try{const channels=await api('/channels');hint.textContent='现有频道：'+channels.join(', ')+'（含已注册及历史输入频道）';}catch(e){hint.textContent='频道列表读取失败：'+e.message;}};
      parent.append(button('刷新现有频道',refresh));refresh();
      const timer=setInterval(()=>{if(!hint.isConnected){clearInterval(timer);return;}refresh();},5000);
      readers.push({path,read:()=>input.value.split(/[,，]/).map(s=>s.trim()).filter(Boolean).join(',')});return;
    }
    if(definition['x-options-source']==='models'){
      const options=pluginModelOptions(pluginConfig,value);
      if(definition['x-model-default-label'])options[0].label=definition['x-model-default-label'];
      const input=selectField(parent,label,options,value||'');readers.push({path,read:()=>input.value});return;
    }
    if(definition['x-options-source']==='personas'){
      const options=[{value:'默认人格',label:'默认人格（跟随核心默认设置）'},...pluginPersonas.map(p=>({value:p.id,label:p.name+' · '+p.id}))];
      if(value&&value!=='默认人格'&&!pluginPersonas.some(p=>p.id===value))options.push({value,label:value+'（已不可用，请重新选择）'});
      const input=selectField(parent,label,options,value||'默认人格');readers.push({path,read:()=>input.value});return;
    }
    if(definition['x-line-separated']){
      const l=node('label',label);const input=node('textarea');input.rows=5;input.value=Array.isArray(value)?value.join('\n'):(value??'');if(definition.maxLength)input.maxLength=definition.maxLength;l.append(input);parent.append(l);readers.push({path,read:()=>type==='array'?input.value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean):input.value});return;
    }
    if(type==='boolean'){const l=node('label',undefined,'switch-row');const input=node('input');input.type='checkbox';input.className='plugin-switch';input.checked=!!value;l.append(input,document.createTextNode(label));parent.append(l);readers.push({path,read:()=>input.checked});return;}
    if(type==='integer'||type==='number'){const input=field(parent,label,value,'number');if(definition.minimum!==undefined)input.min=definition.minimum;if(definition.maximum!==undefined)input.max=definition.maximum;input.step=type==='integer'?'1':'any';readers.push({path,read:()=>type==='integer'?parseInt(input.value,10):Number(input.value)});return;}
    if(definition.enum){const input=selectField(parent,label,definition.enum,value);readers.push({path,read:()=>input.value});return;}
    if(type==='string'&&((definition.maxLength||0)>200||['addition','reply','prompt','description','content'].includes(key))){
      const l=node('label',label);const input=node('textarea');input.dataset.configKey=key;input.value=value??'';if(definition.maxLength)input.maxLength=definition.maxLength;l.append(input);parent.append(l);readers.push({path,read:()=>input.value});return;
    }
    if(type==='array'||type==='object'){
      const l=node('label',label+'（JSON）');const input=node('textarea');input.className='config-json';input.value=JSON.stringify(value??(type==='array'?[]:{}),null,2);l.append(input);parent.append(l);readers.push({path,read:()=>JSON.parse(input.value)});return;
    }
    const input=field(parent,label,value??'');input.dataset.configKey=key;if(definition.maxLength)input.maxLength=definition.maxLength;readers.push({path,read:()=>input.value});
  }
  function schemaFields(parent,schema,values,readers,prefix=''){
    const grouped=new Set();
    for(const section of schema?.['x-ui-groups']||[]){
      const properties={};
      for(const key of section.fields||[])if(schema.properties?.[key]&&!grouped.has(key)){properties[key]=schema.properties[key];grouped.add(key);}
      if(!Object.keys(properties).length)continue;
      const group=node('fieldset');group.className=section.border?'plugin-settings-section':'plugin-borderless';group.append(node('legend',section.title));
      const inner=node('div',undefined,'fields');schemaFields(inner,{properties},values,readers,prefix);group.append(inner);parent.append(group);
    }
    for(const [key,definition] of Object.entries(schema?.properties||{})){
      if(grouped.has(key))continue;
      const path=prefix?prefix+'.'+key:key;
      if(definition.type==='object'&&definition.properties){const group=node('fieldset');if(definition['x-borderless'])group.className='plugin-borderless';group.append(node('legend',definition.title||key));const inner=node('div',undefined,'fields');schemaFields(inner,definition,values?.[key]??{},readers,path);group.append(inner);parent.append(group);}
      else {
        const item=node('div',undefined,'plugin-setting');
        schemaField(item,key,{...definition,description:undefined},values?.[key]??definition.default??'',path,readers);
        if(definition.description)item.append(node('p',definition.description,'muted plugin-setting-description'));
        parent.append(item);
      }
    }
  }
  function readValues(readers){const result={};for(const item of readers){const parts=item.path.split('.');let target=result;for(const part of parts.slice(0,-1))target=target[part]=target[part]||{};target[parts[parts.length-1]]=item.read();}return result;}
  for(const p of ps){
    const d=document.createElement('details');d.className='plugin-card';d.dataset.pluginId=p.id;
    const summary=node('summary');const title=node('div',undefined,'plugin-title');title.append(node('strong',p.name),node('span',' · '+p.id+' · '+versionText(p.version),'muted'));summary.append(title);const state=node('span',p.state==='enabled'?'已启用':'已停用','pill '+(p.state==='enabled'?'enabled':'disabled'));summary.append(state);
    if(p.attach&&p.attach.length)summary.append(node('span',p.attach.length+' 个挂载点','hint'));
    d.append(summary);
    const body=node('div',undefined,'plugin-body');if(p.description)body.append(node('p',p.description,'muted'));if(p.error)body.append(node('p',p.error,'muted'));
    const readers=[];const fields=node('div',undefined,'fields');schemaFields(fields,p.config_schema,p.config||{},readers);
    if(!readers.length)body.append(node('p','此插件没有可配置项。','muted'));else body.append(fields);
    if(p.attach&&p.attach.length){const attach=node('div',undefined,'plugin-attach');attach.append(node('p','挂载点：','muted'));for(const a of p.attach)attach.append(node('span',(stageMap[a.stage]||a.stage)+' · '+a.op+' · '+a.phase,'pill'));body.append(attach);}
    const actions=node('div',undefined,'row');
    const saveStatus=node('p','','plugin-save-status');saveStatus.setAttribute('role','status');
    let saving=false;
    async function persist(enabled){
      if(saving)return;
      saving=true;saveButton.disabled=true;toggleButton.disabled=true;saveStatus.textContent='正在校验并保存设置…';
      try{
        const config=readValues(readers);
        saveStatus.textContent='正在保存并应用配置，请稍候…';
        await api('/plugins','PUT',{id:p.id,enabled,config});
        p.config=config;p.state=enabled?'enabled':'disabled';
        state.textContent=enabled?'已启用':'已停用';state.className='pill '+(enabled?'enabled':'disabled');
        toggleButton.textContent=enabled?'停用':'启用';
        saveStatus.textContent='设置已保存并应用，下一回合生效。';notice(p.name+' 设置已保存。');
      }catch(e){saveStatus.textContent='保存失败：'+e.message;throw e;}
      finally{saving=false;saveButton.disabled=false;toggleButton.disabled=false;}
    }
    const saveButton=button('保存设置并应用',()=>persist(p.state==='enabled'),'primary');
    const toggleButton=button(p.state==='enabled'?'停用':'启用',()=>persist(p.state!=='enabled'),p.state==='enabled'?'danger':'');
    actions.append(saveButton,toggleButton);
    body.append(actions,saveStatus);d.append(body);list.append(d);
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
    const intro=card('当前运行流程');
    box.append(intro);
    const layout=node('div',undefined,'flow-layout');
    const input=card('输入');input.classList.add('flow-side');
    for(const name of data.inputs)input.append(node('div','⇢ '+name,'flow-channel'));
    for(const p of data.plugins.filter(p=>p.state==='enabled'&&p.attach.some(a=>a.stage==='ingress')))input.append(node('div','插件：'+p.name,'flow-plugin'));
    layout.append(input);
    const pipeline=card('S0 → S10');pipeline.classList.add('flow-main');
    const stages=node('div',undefined,'flow-stages');
    for(const stage of data.stages){const item=node('div',undefined,'flow-stage'+(active.has(stage.stage)?' active':''));item.append(node('strong',stage.id),node('span',stage.label),node('small',stage.stage));const hooks=[];for(const p of data.plugins.filter(p=>p.state==='enabled'))for(const a of p.attach)if(a.stage===stage.stage||(stage.stage==='commit'&&a.stage.startsWith('commit.')))hooks.push(p.name+' · '+a.op+' · '+a.phase);for(const hook of hooks)item.append(node('div',hook,'flow-plugin'));stages.append(item);}pipeline.append(stages);layout.append(pipeline);
    const output=card('输出');output.classList.add('flow-side');
    for(const name of data.outputs)output.append(node('div','⇢ '+name,'flow-channel'));
    for(const p of data.plugins.filter(p=>p.state==='enabled'&&p.attach.some(a=>a.stage==='send')))output.append(node('div','插件：'+p.name,'flow-plugin'));
    layout.append(output);box.append(layout);
    const pluginList=card('已启用插件的挂载点');for(const p of data.plugins.filter(p=>p.state==='enabled')){const row=node('div',undefined,'flow-plugin-row');row.append(node('strong',p.name));row.append(node('span',p.attach.length?p.attach.map(a=>a.stage+'/'+a.op+'/'+a.phase).join(' · '):'能力插件（channel/tool/memory）','muted'));pluginList.append(row);}if(!data.plugins.some(p=>p.state==='enabled'))pluginList.append(node('p','当前没有启用的插件。','muted'));box.append(pluginList);
    const links=card('插件连接关系');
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
function updateChatControls(){const external=state.conversations.find(c=>c.key===state.conversation)?.can_send===false;const tid=state.active.get(state.conversation);const submitting=tid==='submitting';const busy=!!tid&&!submitting;if($('#send'))$('#send').disabled=external||!!tid;if($('#stop'))$('#stop').disabled=!busy;if($('#chat-status'))$('#chat-status').textContent=external?'外部会话仅供查看，请从原通道发送消息':busy?'正在处理… 可停止当前回合':submitting?'正在发送…':'Enter 发送 · Shift+Enter 换行';}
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
  if(state.conversations.find(c=>c.key===state.conversation)?.can_send===false){notice('请从原通道发送消息。');return;}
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

renderNavigation();
const m2State={conversation:null,actor:'local'};
function checkField(parent,label,value){const l=node('label');const input=node('input');input.type='checkbox';input.className='key-clear';input.checked=!!value;l.append(input,document.createTextNode(label));parent.append(l);return input;}
function selectField(parent,label,options,value){const l=node('label',label);const input=node('select');input.setAttribute('aria-label',label);for(const item of options){const o=node('option',typeof item==='string'?item:item.label);o.value=typeof item==='string'?item:item.value;input.append(o);}input.value=value;l.append(input);parent.append(l);return input;}
function jsonBox(value){return node('pre',JSON.stringify(value,null,2));}
async function m2Context(host,onChange){
  let conversations=await api('/admin/conversations');
  if(!conversations.length){await api('/conversations','POST',{});conversations=await api('/admin/conversations');}
  if(!conversations.some(c=>c.key===m2State.conversation))m2State.conversation=conversations[0].key;
  const c=card('当前会话与发言者','预览与身份解析使用这个上下文；管理列表可查看本机全部记录。');
  const fs=node('div',undefined,'fields');const select=selectField(fs,'会话',conversations.map(v=>({value:v.key,label:v.title+' · '+JSON.parse(v.key)[2]})),m2State.conversation);
  const actor=field(fs,'发言者 ID',m2State.actor);c.append(fs,button('载入',async()=>{m2State.conversation=select.value;m2State.actor=actor.value.trim()||'local';await onChange();}));host.append(c);
  return {conversation_key:m2State.conversation,actor_id:m2State.actor};
}
function contextQuery(){return new URLSearchParams({conversation_key:m2State.conversation,actor_id:m2State.actor}).toString();}
async function settingsEditor(host,section,title){
  const values=(await api('/config')).values;
  const c=card(title,'编辑此模块配置；保存后新回合生效，后台任务使用执行时的配置。');
  const editor=node('textarea');editor.className='config-json';editor.value=JSON.stringify(values[section],null,2);c.append(editor);
  c.append(button('保存'+title,async()=>{const next=(await api('/config')).values;next[section]=JSON.parse(editor.value);await api('/config','PUT',next);notice('配置已保存。');},'primary'));host.append(c);
}
function downloadJSON(value,name){const a=node('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);}
function migrationPanel(host,title,getPreview){
  const c=card(title,'先查看影响范围与内容，再执行；配置变更或预览超过 10 分钟后需重新预览。');
  const output=node('div');const execute=button('执行已预览的变更',async()=>{if(!c.preview)throw Error('请先预览');const result=await api('/migrations-execute','POST',{token:c.preview.token,hash:c.preview.hash});output.replaceChildren(jsonBox(result));c.preview=null;execute.disabled=true;},'primary');execute.disabled=true;
  c.append(button('预览',async()=>{const value=await getPreview();c.preview=value;output.replaceChildren(jsonBox(value));execute.disabled=false;}),execute,output);host.append(c);return c;
}
// Four-layer memory management is defined in memory.js.
views.identity=async host=>{
  host.className='stack';const context=await m2Context(host,render);const current=await api('/identity?'+contextQuery());
  const c=card('身份解析','此页的 separate/hybrid/same 继续控制旧身份与关系行为，不决定四层记忆可见性。角色 × 用户使用稳定 memory_person_id 跨聊天共享，默认启用；可在记忆配置关闭 persona_person_enabled。原话和摘要始终隔离。');c.append(jsonBox(current));
  const scope=selectField(c,'覆盖层级',['conversation','person'],'conversation');const mode=selectField(c,'模式',['separate','hybrid','same','reset'],current.mode);c.append(button('保存覆盖',async()=>{await api('/identity','PUT',{...context,scope:scope.value,mode:mode.value});await render();},'primary'));host.append(c);
  const links=card('账号绑定','由本机管理员确认两个平台账号属于同一个人；绑定不会自动迁移旧记忆。');
  const tenant=field(links,'租户','default');const channel=field(links,'通道','web');const user=field(links,'平台用户 ID','local');const person=field(links,'共享 person_id','');const verified=checkField(links,'我已核实账号归属',false);
  links.append(button('确认绑定',async()=>{if(!verified.checked)throw Error('请先确认已核实账号归属');await api('/account-links','POST',{tenant_id:tenant.value,channel:channel.value,user_id:user.value,person_id:person.value,confirmed:true});await render();}),jsonBox(await api('/account-links')));host.append(links);await settingsEditor(host,'identity','身份默认与覆盖配置');
};
views.relationships=async host=>{
  host.className='stack';const context=await m2Context(host,render);const current=await api('/relationships?'+contextQuery());const c=card('关系与当前心情','关系按身份模式归属；心情只属于当前会话。无信号时不生成情绪。');const inputs={};
  for(const[k,l]of [['affection','好感'],['trust','信任'],['familiarity','熟悉度']])inputs[k]=field(c,l+'（0–100）',current[k],'number');
  const mood=selectField(c,'心情',['','happy','excited','soft','concerned','sad','hurt','annoyed','angry','shy','thoughtful','surprised','tired','calm'],current.mood);const intensity=field(c,'强度',current.mood_intensity,'number');
  c.append(button('保存关系',async()=>{await api('/relationships','PUT',{...context,...Object.fromEntries(Object.entries(inputs).map(([k,v])=>[k,Number(v.value)])),mood:mood.value,mood_intensity:Number(intensity.value)});await render();},'primary'));host.append(c);await settingsEditor(host,'relationship','关系预设与下限');
};
views.proactive=async host=>{
  host.className='stack';const context=await m2Context(host,render);const states=await api('/proactive');const current=states.find(s=>s.conversation_key===context.conversation_key)||{};
  const c=card('当前会话主动规则','需同时开启全局与当前会话。安静时段、冷却、每日上限和判断退避始终生效。');const enabled=checkField(c,'为当前会话启用',current.enabled);const idle=field(c,'空闲触发秒数',current.idle_seconds||1800,'number');const unanswered=field(c,'未回复触发秒数',current.unanswered_seconds||1800,'number');const times=field(c,'每天定时触发（HH:MM，逗号分隔）',(current.times||[]).join(','));
  async function save(cue=false){await api('/proactive','PUT',{...context,enabled:enabled.checked,idle_seconds:Number(idle.value),unanswered_seconds:Number(unanswered.value),times:times.value.split(',').map(x=>x.trim()).filter(Boolean),cue});notice('会话规则已保存。');}
  c.append(button('保存会话规则',()=>save(),'primary'),button('提交一次感知线索',()=>save(true)),jsonBox(current));host.append(c);await settingsEditor(host,'proactive','全局主动设置');
};
views.summaries=async host=>{
  host.className='stack';const context=await m2Context(host,render);const value=await api('/summaries?'+contextQuery());const c=card('当前摘要','摘要带来源回合区间；压缩不删除原始聊天。');c.append(jsonBox(value.summary),button('加入后台重建任务',async()=>{notice('已加入任务：'+(await api('/summaries','POST',context)).job_id);}));host.append(c);
  const cold=card('完整冷历史',value.cold_history.length+' 条消息');cold.append(jsonBox(value.cold_history));if(value.tool_groups.length)cold.append(node('h3','完整工具调用组'),jsonBox(value.tool_groups));host.append(cold);await settingsEditor(host,'compression','压缩配置');
};
async function approvalCards(host,chatOnly=false){
  const items=await api('/approvals');host.replaceChildren();
  for(const item of items.filter(x=>!chatOnly||x.state==='pending')){
    const c=card(item.tool,item.state+' · 回合 '+item.turn_id);c.append(jsonBox(item.args));
    if(item.state==='pending')for(const[title,approved]of [['批准本次',true],['拒绝',false]])c.append(button(title,async()=>{await api('/approvals/'+item.id,'POST',{approved});await approvalCards(host,chatOnly);},approved?'primary':'danger'));
    host.append(c);
  }
}
views.tools=async host=>{
  host.className='stack';await m2Context(host,render);const listing=card('当前工具','静态只读工具可自动执行；插件/MCP 默认 admin，模型自报权限无效。');listing.append(jsonBox(await api('/tools?'+contextQuery())));host.append(listing);
  const approvals=card('工具审批','批准仅作用于当前 call；取消、拒绝、超时后不会执行。');const items=node('div');approvals.append(button('刷新审批',()=>approvalCards(items)),items);host.append(approvals);await approvalCards(items);
  const mcp=card('MCP 服务','stdio 子进程，显式配置后连接；不会自动安装服务。');mcp.append(button('连接 / 重连',async()=>{await api('/mcp','POST');await render();}),jsonBox(await api('/mcp')));host.append(mcp);
  await settingsEditor(host,'mcp','MCP 服务配置');await settingsEditor(host,'tools','工具策略');
};
views.jobs=async host=>{
  host.className='stack';host.append(button('刷新任务',render));for(const job of await api('/jobs')){const c=card(job.kind,job.state+' · 尝试 '+job.attempts+' · '+job.id);if(job.error)c.append(node('p',job.error,'muted'));const details=node('details');details.append(node('summary','任务追踪'),jsonBox(JSON.parse(job.trace)));c.append(details);if(job.state==='failed')c.append(button('重试',async()=>{await api('/jobs/'+job.id+'/retry','POST');await render();}));host.append(c);}await settingsEditor(host,'aux','辅助模型路由');
};
// Poll pending approvals and new proactive messages without rebuilding the composer.
let m2PollBusy=false,lastMessageFingerprint='';
setInterval(async()=>{
  if(state.page!=='chat'||m2PollBusy||!$('.chat-main'))return;m2PollBusy=true;
  try{
    let panel=$('#chat-approvals');if(!panel){panel=node('div');panel.id='chat-approvals';$('.chat-main').insertBefore(panel,$('.composer'));}
    await approvalCards(panel,true);
    const messages=await api('/messages?conversation_key='+encodeURIComponent(state.conversation));
    const fingerprint=state.conversation+':'+messages.map(m=>m.id).join(',');
    if(fingerprint!==lastMessageFingerprint){lastMessageFingerprint=fingerprint;await loadMessages();}
  }catch(e){notice(e.message);}finally{m2PollBusy=false;}
},1500);
