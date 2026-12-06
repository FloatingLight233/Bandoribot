'use strict';
Object.assign(titles,{memory:'记忆',identity:'身份共享',relationships:'关系与情绪',proactive:'主动开口',tools:'工具与 MCP',summaries:'摘要与冷历史',jobs:'后台任务'});
for(const [key,icon]of [['flow','⇄'],['memory','◈'],['identity','♧'],['relationships','♡'],['proactive','◷'],['tools','⚒'],['summaries','▤'],['jobs','≋']]){
  const a=node('a',icon+' '+titles[key]);a.href='#'+key;$('nav').append(a);
}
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
