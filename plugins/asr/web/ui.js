'use strict';
// Optional UI adapter: no browser microphone access; all capture is on the host.
let api, node, card, button, notice, state;
const voiceController = crypto.randomUUID();
let voiceTargetChoice = null;
const voiceResolvedTarget = () => voiceTargetChoice === "__follow__" ? state.conversation : voiceTargetChoice;
async function voiceRequest(operation, extra={}) {
  const value=await api('/plugins/asr/editor','POST',{operation,...extra});
  if(value.status==='error')throw Error(value.error);
  return value;
}
function voicePanel(host, setup=false) {
  const panel=card(setup?'ASR 运行环境与转写测试':'主机语音输入', setup?'测试仅显示识别文字，不发送到任何会话；先启用插件并安装依赖、准备模型。':'选择跟随聊天室，或固定发送到下拉框指定的会话。');
  panel.dataset.asrPanel='true';
  const status=node('p','读取状态…','muted');status.setAttribute('role','status');
  const actions=node('div',undefined,'row');panel.append(status,actions);host.append(panel);
  let busy=false;
  const run=async(fn)=>{if(busy)return;busy=true;try{await fn();await refresh();}finally{busy=false;}};
  const manual=button('🎙 语音输入',()=>run(async()=>{
    const s=await voiceRequest('status');
    if(s.mode==='manual')await voiceRequest('stop',{owner:voiceController,submit:true});
    else{if(s.mode)await voiceRequest('stop',{owner:voiceController});await voiceRequest('start',{owner:voiceController,mode:'manual',test:setup,target_key:setup?undefined:voiceResolvedTarget()});}
  }));
  const continuous=button('持续监听',()=>run(async()=>{
    const s=await voiceRequest('status');
    if(s.mode==='continuous')await voiceRequest('stop',{owner:voiceController});
    else{if(s.mode)await voiceRequest('stop',{owner:voiceController});await voiceRequest('start',{owner:voiceController,mode:'continuous',test:setup,target_key:setup?undefined:voiceResolvedTarget()});}
  }));
  actions.append(manual,continuous);
  if(setup)actions.append(button('一键安装依赖',()=>run(()=>voiceRequest('install'))),
    button('下载所选模型',()=>run(()=>voiceRequest('download'))));
  const fields=node('div',undefined,'fields');
  const target=node('select');target.setAttribute('aria-label','语音输入目标会话');
  const device=node('select');device.setAttribute('aria-label','主机麦克风');
  const targetLabel=node('label','目标会话');targetLabel.append(target);
  const deviceLabel=node('label','主机麦克风');deviceLabel.append(device);
  fields.append(targetLabel,deviceLabel);panel.append(fields);
  target.addEventListener('change',async()=>{
    if(setup)return;voiceTargetChoice=target.value;
    try{await voiceRequest('route',{owner:voiceController,target_key:voiceResolvedTarget()});notice('语音目标已切换；切换边界的未完成录音已丢弃。');}catch(e){notice(e.message);}
  });
  const reload=async()=>{
    const ps=await api('/plugins');const plugin=ps.find(p=>p.id==='asr');
    if(!plugin)return;
    const cfg=plugin.config||{};
    const conversations=await api('/conversations');
    target.replaceChildren();
    const existing=node('option',setup?'请选择现有会话':'跟随聊天室');existing.value=setup?'':'__follow__';target.append(existing);
    for(const c of conversations){const key=JSON.parse(c.key);const o=node('option',(c.title||'未命名会话')+' · '+key[1]+' · '+key[3]);o.value=c.key;target.append(o);}
    if(cfg.target&&!conversations.some(c=>c.key===cfg.target)){const o=node('option','原会话不可用，请重新选择');o.value=cfg.target;target.append(o);}
    if(!setup&&voiceTargetChoice===null)voiceTargetChoice=cfg.target||'__follow__';
    target.value=setup?(cfg.target||''):voiceTargetChoice;
    device.replaceChildren();const def=node('option','系统默认输入设备');def.value='-1';device.append(def);
    try{const result=await voiceRequest('devices');for(const d of result.devices){const o=node('option',d.name);o.value=String(d.id);device.append(o);}}
    catch(e){const option=node('option',e.message);option.value=String(cfg.device??-1);device.append(option);}
    if(![...device.options].some(o=>o.value===String(cfg.device??-1))){const o=node('option','原麦克风不可用，请重新选择');o.value=String(cfg.device);device.append(o);}
    device.value=String(cfg.device??-1);
  };
  actions.append(button('刷新会话与设备',()=>run(reload)),button('应用目标与输入源',()=>run(async()=>{
    const ps=await api('/plugins');const p=ps.find(p=>p.id==='asr');
    await api('/plugins','PUT',{id:p.id,enabled:p.state==='enabled',config:{...p.config,target:target.value==='__follow__'?(p.config.target||''):target.value,device:Number(device.value)}});
    notice('目标与输入源已保存；请重新开始录音。');
  })));
  const playbacks=node('div');panel.append(playbacks);
  const results=node('textarea');results.readOnly=true;results.rows=8;results.setAttribute('aria-label','ASR 测试转写结果');
  if(setup){panel.append(node('h3','转写测试结果'),results);}
  async function refresh(){
    const s=await voiceRequest('status');
    if(s.mode)await voiceRequest('heartbeat',{owner:voiceController});
    if(setup)results.value=s.test_results.map(r=>new Date(r.time*1000).toLocaleTimeString()+'  '+(r.text||'（未识别到语音）')).join('\n');
    const pause=s.paused?' · 持续监听暂停：'+s.pause_sources.map(p=>p.owner).join('、'):'';
    const missing=Object.entries(s.dependencies).filter(([,ok])=>!ok).map(([name])=>name);
    status.textContent=(missing.length?'缺少依赖 '+missing.join('、')+'，请点击「一键安装依赖」。 ':'')+(s.active?'已启用':'已停用，请在本卡片启用后测试')+' · '+(s.mode==='manual'?'手动录音':s.mode==='continuous'?'持续监听中':'未录音')+pause+
      ' · '+(s.device||'模型未加载')+(s.fallback_reason?' · '+s.fallback_reason:'')+
      ' · 安装/下载：'+s.job.state+(s.job.error?' · '+s.job.error:'')+
      (s.last_text?' · 最近转写：'+s.last_text:'')+(s.error?' · '+s.error:'');
    manual.textContent=s.mode==='manual'?(s.capture_test?'停止并测试转写':'停止并识别发送'):(setup?'开始录音转文字测试':'🎙 语音输入');
    continuous.textContent=s.mode==='continuous'?'停止持续监听':(setup?'开始持续监听转文字测试':'持续监听');
    manual.disabled=continuous.disabled=!s.active||!Object.values(s.dependencies).every(Boolean);
    playbacks.replaceChildren();
    for(const playback of s.playbacks){
      const row=node('div',undefined,'row');row.append(node('span',playback.owner+'：'+playback.reason));
      row.append(button('确认已停止播放并释放暂停',()=>run(()=>voiceRequest('resume',{token:playback.token}))));playbacks.append(row);
    }
  }
  reload().catch(e=>notice(e.message));refresh().catch(e=>{status.textContent=e.message;});
  let polling=false;
  const timer=setInterval(async()=>{
    if(!panel.isConnected){clearInterval(timer);return;}
    if(polling)return;polling=true;
    try{await refresh();}catch(e){status.textContent=e.message;}finally{polling=false;}
  },2000);
  panel.dispose=()=>clearInterval(timer);
  return panel;
}
async function mountChat(context) {
  const {node, button, api, state, onCleanup, notice, signal} = context;
  const send = document.querySelector('#send');
  const composer = document.querySelector('.composer');
  if (!send || !composer) return;
  const owner = crypto.randomUUID();
  const target = state.conversation;
  const request = async(operation, extra={}) => {
    const value = await api('/plugins/asr/editor','POST',{operation,owner,...extra});
    if(value.status==='error') throw Error(value.error);
    return value;
  };
  const manual = button('语音输入', () => toggle('manual'));
  const continuous = button('持续监听', () => toggle('continuous'));
  manual.dataset.asrControl='manual';continuous.dataset.asrControl='continuous';
  send.parentElement.insertBefore(manual, send);
  send.parentElement.insertBefore(continuous, send);
  const footer=node('div',undefined,'asr-chat-status');
  footer.setAttribute('role','status');footer.setAttribute('aria-live','polite');
  const connection=node('div','asr：正在连接…','muted');
  const transcript=node('div','实时识别：等待语音','muted');
  footer.append(connection,transcript);composer.append(footer);
  let busy=false, disposed=false, polling=false;
  const external=state.conversations?.find(c=>c.key===target)?.can_send===false;
  async function refresh() {
    if(disposed || signal?.aborted)return;
    try {
      const s=await request('status');
      if(disposed || signal?.aborted)return;
      if(s.mode && s.capture_owner===owner)await request('heartbeat');
      const missing=Object.entries(s.dependencies||{}).filter(([,ok])=>!ok).map(([name])=>name);
      connection.textContent='asr：'+(!s.active?'未启用':s.error?s.error:missing.length?'缺少依赖 '+missing.join('、'):s.connected?'麦克风已连接':s.mode?'正在连接麦克风…':'服务已连接 · 麦克风待机')+
        (s.pending?' · 正在识别':'')+(s.paused?' · 播放期间暂停':'');
      transcript.textContent='实时识别：'+(s.partial_text||s.last_text||'等待语音');
      manual.textContent=s.mode==='manual'&&s.capture_owner===owner?'停止语音输入':'语音输入';
      continuous.textContent=s.mode==='continuous'&&s.capture_owner===owner?'停止持续监听':'持续监听';
      manual.disabled=continuous.disabled=busy||external||!s.active||missing.length>0||!!(s.mode&&s.capture_owner!==owner);
    } catch(e) { if(!disposed){connection.textContent='asr：连接断开 · '+e.message;manual.disabled=continuous.disabled=true;} }
  }
  async function toggle(mode) {
    if(busy||disposed)return;
    busy=true;
    try {
      const s=await request('status');
      if(disposed)return;
      if(s.mode)await request('stop',{submit:s.mode==='manual'});
      if(s.mode!==mode&&!disposed)await request('start',{mode,target_key:target});
    } catch(e) { notice(e.message); }
    finally {busy=false;await refresh();}
  }
  const timer=setInterval(async()=>{if(polling||disposed)return;polling=true;try{await refresh();}finally{polling=false;}},500);
  const release=()=>request('stop').catch(()=>{});
  const hide=()=>{fetch(ctx.apiURL('/plugins/asr/editor'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({operation:'stop',owner}),keepalive:true}).catch(()=>{});};
  window.addEventListener('pagehide',hide);
  onCleanup(()=>{disposed=true;clearInterval(timer);window.removeEventListener('pagehide',hide);release();manual.remove();continuous.remove();footer.remove();});
  await refresh();
}

export async function mount(context) {
  if(context.slot==='chat')return mountChat(context);
  ({api,node,card,button,notice,state}=context);
  const {host,onCleanup} = context;
  const panel=voicePanel(host,true);
  host.prepend(panel);
  onCleanup(()=>{panel.dispose();panel.remove();});
}
