'use strict';
const $ = s => document.querySelector(s);
const pendingMedia=[];
const state = {page:'', conversation:null, conversations:[], personas:[], active:new Map(), config:null, dirty:false, draft:'', trace:null, optimistic:[], flowTimer:null};
// Page titles and workspace navigation share this single ordered definition.
const titles = {overview:'概览',chat:'聊天室',config:'核心配置',personas:'人设',plugins:'插件',trace:'运行追踪',flow:'运行流程',memory:'记忆',identity:'身份共享',relationships:'关系与情绪',proactive:'主动回复',tools:'工具与 MCP',tasks:'任务管理',summaries:'摘要与冷历史',jobs:'后台任务'};
function node(tag, text, cls) { const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(cls)n.className=cls; return n; }
function renderNavigation(){
  const links=Object.entries(titles).map(([key,title])=>{
    const link=node('a',title);link.href='#'+key;return link;
  });
  $('#workspace-nav').replaceChildren(...links);
}
function notice(text=''){ $('#notice').textContent=text; }
async function api(path, method='GET', data){ const target=window.__coreApiPath?window.__coreApiPath(path):path; const headers=method==='GET'?{}:{'Content-Type':'application/json'}; const configWrite=method!=='GET'&&(/^\/config$/.test(path)||path==='/plugins'||path==='/plugins/reload'||path==='/task-settings'||/^\/personas(?:\/|$)/.test(path)); if(configWrite&&window.__coreConfigRevision)headers['X-Config-Revision']=window.__coreConfigRevision; const r=await fetch('/api/v1'+target,{method,headers,body:method==='GET'?undefined:JSON.stringify(data??{})}); const type=r.headers.get('content-type')||''; const value=type.includes('application/json')?await r.json():{error:await r.text()}; if(!r.ok){const e=Error(value.error||'请求失败');e.status=r.status;throw e;} if(r.headers.get('X-Config-Revision'))window.__coreConfigRevision=r.headers.get('X-Config-Revision'); return value; }
function button(text, fn, cls=''){
  const b=node('button',text,cls);
  b.addEventListener('click',async()=>{b.disabled=true;notice();try{await fn();}catch(e){notice(e.message);}finally{if(!b.dataset.managed)b.disabled=false;}});return b;}
const apiMediaPath=id=>window.__coreApiPath?'/api/v1'+window.__coreApiPath('/media/'+encodeURIComponent(id)):'/api/v1/media/'+encodeURIComponent(id);
function pluginModelOptions(response,value){
  return [{value:'main',label:'主回复'}, {value:'auxiliary',label:'辅助'}];
}
function card(title,desc){const c=node('div',undefined,'card');if(title)c.append(node('h2',title));if(desc)c.append(node('p',desc,'muted'));return c;}
function field(parent,label,value,type='text'){const l=node('label',label);const input=node('input');input.type=type;input.value=value; l.append(input);parent.append(l);return input;}
async function refreshStatus(){try{const s=await api('/status');$('#mode').textContent=s.demo?'演示模式':'真实模型已配置';$('#mode').classList.toggle('demo',s.demo);return s;}catch(e){$('#mode').textContent='连接失败';throw e;}}
let commandCache, commandPanel;
window.addEventListener('plugins-changed',event=>commandPanel?.(event.detail));
async function render(){
  if(state.flowTimer){clearTimeout(state.flowTimer);state.flowTimer=null;}
  const page=location.hash.slice(1)||'overview';
  if(state.dirty&&page!==state.page&&!confirm('配置尚未保存，确定离开？')){location.hash=state.page;return;}state.dirty=false;state.page=page in titles?page:'overview';
  commandPanel=null;
  $('#title').textContent=titles[state.page];document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('active',a.hash==='#'+state.page));
  document.body.classList.remove('menu-open');const content=$('#content');
  content.replaceChildren();content.className='';notice();
  try{await refreshStatus();await views[state.page](content);}catch(e){notice(e.message);}}
function readProvider(c){
  const provider=Object.fromEntries(Object.entries(c.refs).map(([key,input])=>[key,input.value.trim()]));
  if(c.searchOnly)provider.roles=['search'];
  else{
    provider.roles=c.roleInputs.filter(i=>i.checked).map(i=>i.value);
    provider.multimodal=c.multimodal.checked;
    provider.native_search=c.nativeSearch.checked;
  }
  if(c.thinkingConfigured)provider.thinking_enabled=c.thinking.checked;
  provider.thinking_parameter=c.thinkingParameter.value;
  provider.search_protocol=c.searchProtocol.value;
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
  const panel=node('details',undefined,'card');panel.append(node('summary','＋ 新增人设'));
  const name=field(panel,'人设名称','');const id=field(panel,'人设 ID（可选，留空自动生成）','');
  const triggers=field(panel,'触发词（逗号分隔，留空使用人设名称）','');
  const mode=selectField(panel,'人设模式',[{value:'legacy',label:'A/soul'},{value:'unitized',label:'单元化'},{value:'compact',label:'精简单元化'}],'legacy');
  const markdown=node('div');panel.append(markdown);
  const baseline=node('textarea');baseline.className='persona-text';
  const unitLabel=node('label','核心身份（baseline）');unitLabel.append(baseline);panel.append(unitLabel);
  function showMode(){markdown.hidden=mode.value!=='legacy';unitLabel.hidden=!markdown.hidden;}
  mode.addEventListener('change',showMode);showMode();
  const label=node('label','导入 .md（UTF-8）');const upload=node('input');upload.type='file';upload.accept='.md';upload.multiple=true;label.append(upload);markdown.append(label);
  markdown.append(node('p','普通 .md 自动作为 A_ 人设文件；soul.md 会一起渲染。user.md 属于聊天对象，不能作为人设文件导入。','muted'));
  const editors=node('div');markdown.append(editors);let entries=[];
  function show(files){const allowed=Object.fromEntries(Object.entries(files).filter(([filename])=>filename.toLowerCase()!=='user.md'));if(!Object.keys(allowed).length)throw Error('user.md 属于聊天对象，不能作为人设文件导入');editors.replaceChildren();entries=Object.entries(allowed).map(([filename,text])=>{
    const l=node('label',filename);const area=node('textarea');area.className='persona-text';area.value=text;area.setAttribute('aria-label','新人设 '+filename);l.append(area);editors.append(l);
    return {filename,original:text,initial:area.value,area};
  });}
  show({'A_persona.md':'','soul.md':''});
  upload.addEventListener('change',async()=>{
    try{const files={};for(const f of upload.files){if(!f.name.toLowerCase().endsWith('.md'))throw Error('只允许导入 .md 文件');if(Object.hasOwn(files,f.name))throw Error('文件名重复');files[f.name]=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(await f.arrayBuffer());}if(Object.keys(files).length)show({...files,'soul.md':files['soul.md']||''});state.dirty=true;notice();}
    catch(e){upload.value='';notice('导入失败：请使用 UTF-8 编码的 .md 文件。');}
  });
  panel.append(button('创建人设',async()=>{
    const files=Object.fromEntries(entries.map(e=>[e.filename,e.area.value===e.initial?e.original:e.area.value]));
    const words=triggers.value.split(/[,，\n]/).map(t=>t.trim()).filter(Boolean);
    await api('/personas','POST',{name:name.value.trim(),...(id.value.trim()?{id:id.value.trim()}:{}),...(mode.value==='legacy'?{files}:{persona_mode:mode.value,units:[{type:'baseline',text:baseline.value}]}),...(words.length?{trigger_names:words}:{})});
    state.dirty=false;await render();notice('人设已创建');
  },'primary'));panel.addEventListener('input',()=>{panel.dataset.edited='true';state.dirty=true;});host.append(panel);
}
const unitTypes=['baseline','resident','trait','speech','value','boundary','state','event','relationship','world','example'];
const unitStatuses=['active','revoked','superseded'];
function epochToIso(value){if(!value)return '';const d=new Date(value*1000);const off=d.getTimezoneOffset()*60000;return new Date(d.getTime()-off).toISOString().slice(0,16);}
function isoToEpoch(value){if(!value)return 0;const ms=Date.parse(value);if(!Number.isFinite(ms))throw Error('日期时间格式无效');return ms/1000;}
function unitSummary(unit){
  return [unit.label?('标签：'+unit.label):'（无标签）',unit.type,unit.scope,
    (unit.known_by||[]).join('/'),unit.status,'优先级 '+(unit.priority??0),(unit.text||'').length+' 字'].join(' · ');
}
function fillUnitFields(target,unit,compact,onChange){
  const fs=node('div',undefined,'fields');
  const type=selectField(fs,'类型',unitTypes.map(value=>({value,label:value})),unit.type||'trait');
  const id=field(fs,'单元 ID（字母/数字开头，可含 . _ : -，如 5-age、18.weight；留空自动生成）',unit.id||'');
  const label=field(fs,'标签（助记/检索用，不渲染）',unit.label||'');
  const scope=field(fs,'范围（global 或 scene:group / scene:private / scene:<自定义 raw_meta.scene>）',unit.scope||'global');
  const known=field(fs,'知悉边界（逗号分隔：model,user,owner,others）',(unit.known_by||['model']).join(','));
  const status=selectField(fs,'状态',unitStatuses.map(value=>({value,label:value})),unit.status||'active');
  const loading=selectField(fs,'精简模式加载方式',[{value:'default',label:'按类型'},{value:'always',label:'常驻'},{value:'match',label:'按需匹配'},{value:'condition',label:'满足范围与时间即加载'}],unit.loading||'default');
  loading.parentElement.hidden=!compact;
  const priority=field(fs,'优先级（-1000 到 1000，越大越靠前）',unit.priority??0,'number');
  const validFrom=field(fs,'生效时间（可选，留空立即有效）',epochToIso(unit.valid_from||0),'datetime-local');
  const validTo=field(fs,'失效时间（可选，留空长期有效）',epochToIso(unit.valid_to||0),'datetime-local');
  const source=field(fs,'来源',unit.source||'');
  const evidence=field(fs,'证据（逗号分隔）',(unit.evidence||[]).join(','));
  const supersedes=field(fs,'替代的单元 ID（可选）',unit.supersedes||'');
  const text=node('textarea');text.className='persona-text';text.value=unit.text||'';text.setAttribute('aria-label','单元正文');
  const sync=()=>{unit.loading=loading.value;unit.type=type.value;unit.id=id.value.trim();unit.label=label.value.trim();unit.scope=scope.value.trim()||'global';unit.known_by=known.value.split(/[,，\n]/).map(x=>x.trim()).filter(Boolean);unit.status=status.value;unit.priority=Number(priority.value||0);unit.source=source.value.trim();unit.evidence=evidence.value.split(/[,，\n]/).map(x=>x.trim()).filter(Boolean);unit.supersedes=supersedes.value.trim();unit.text=text.value;unit.valid_from=isoToEpoch(validFrom.value);unit.valid_to=isoToEpoch(validTo.value);unit.version=unit.version||1;onChange&&onChange();};
  for(const input of [loading,type,id,label,scope,known,status,priority,validFrom,validTo,source,evidence,supersedes])input.addEventListener('input',sync);
  text.addEventListener('input',sync);
  target.append(fs,node('label','正文'),text);
}
function unitEditor(parent,savedUnits,compact,onChange){
  const state={saved:(savedUnits||[]).map(u=>({...u})),drafts:[]};
  const savedCard=card('已保存单元','按摘要收起；点击展开编辑。ID 支持字母/数字开头及 . _ : -，例如 5-age、18.weight。');
  const savedMeta=node('p','','muted');const savedList=node('div',undefined,'stack');
  savedCard.append(savedMeta,savedList);
  const draftCard=card('新增单元','新单元默认展开，随下方「保存人设」一起保存。');
  const draftList=node('div',undefined,'stack');draftCard.append(draftList);
  function blank(){return {id:'',label:'',type:state.saved.length||state.drafts.length?'trait':'baseline',text:'',scope:'global',known_by:['model'],status:'active',priority:0,source:'',evidence:[],valid_from:0,valid_to:0,supersedes:'',version:1};}
  function drawSaved(){
    savedMeta.textContent='共 '+state.saved.length+' 个单元';
    savedList.replaceChildren();
    if(!state.saved.length){savedList.append(node('p','尚无已保存单元。','muted'));return;}
    state.saved.forEach((unit,index)=>{
      const row=document.createElement('details');row.className='unit-row';
      const summary=document.createElement('summary');
      const info=node('span',unitSummary(unit),'muted');
      summary.append(node('strong',unit.id||('（'+(index+1)+' 自动 ID）')),info);
      const body=node('div');
      fillUnitFields(body,unit,compact,()=>{info.textContent=unitSummary(unit);onChange&&onChange();});
      body.append(button('删除',()=>{state.saved.splice(index,1);drawSaved();onChange&&onChange();},'danger'));
      row.append(summary,body);savedList.append(row);
    });
  }
  function drawDrafts(){
    draftList.replaceChildren();
    if(!state.drafts.length){draftList.append(node('p','没有未保存的新单元。','muted'));return;}
    state.drafts.forEach((unit,index)=>{
      const row=node('div',undefined,'unit-row');
      const info=node('span',unitSummary(unit),'muted');
      row.append(node('strong',unit.id||('新增 #'+(index+1))),info);
      fillUnitFields(row,unit,compact,()=>{info.textContent=unitSummary(unit);onChange&&onChange();});
      row.append(button('删除',()=>{state.drafts.splice(index,1);drawDrafts();onChange&&onChange();},'danger'));
      draftList.append(row);
    });
  }
  draftCard.append(button('添加单元',()=>{state.drafts.push(blank());drawDrafts();onChange&&onChange();}));
  drawSaved();drawDrafts();parent.append(savedCard,draftCard);
  return {addDrafts(units){state.drafts.push(...units);drawDrafts();onChange&&onChange();},get value(){return [...state.saved,...state.drafts];}};
}
function modelDownload(group,local){
  const box=node('div',undefined,'model-download');
  const message=node('span','','muted'),bar=node('progress');
  message.setAttribute('role','status');
  bar.setAttribute('aria-label','模型下载进度');
  let generation=0,timer;
  const download=button('下载模型',()=>refresh(true));
  box.append(download,bar,message);group.append(box);
  function refresh(start=false){
    clearTimeout(timer);
    const id=++generation,model=local.value;
    async function poll(post){
      if(id!==generation||!box.isConnected||box.hidden)return;
      try{
        const result=await api('/embedding/models/'+encodeURIComponent(model),post?'POST':'GET');
        if(id!==generation||!box.isConnected)return;
        const {state,downloaded,total,file,error}=result;
        const busy=state==='downloading'||state==='checking';
        const size=n=>(n/1048576).toFixed(1)+' MiB';
        const label={idle:'未下载',checking:'正在校验',downloading:'正在下载',ready:'已下载并校验',error:'下载失败'}[state];
        download.disabled=busy||state==='ready';
        download.textContent=state==='error'?'重试下载':state==='ready'?'已下载':busy?'处理中…':'下载模型';
        bar.max=total;bar.value=downloaded;bar.hidden=state==='idle';
        message.textContent=label+' '+file+' · '+Math.floor(downloaded*100/total)+'% · '+size(downloaded)+' / '+size(total)+(error?' · '+error:'');
        if(busy||state==='idle')timer=setTimeout(()=>poll(false),busy?800:4000);
      }catch(e){
        if(id!==generation)return;
        message.textContent='读取下载状态失败 · '+e.message;
        download.disabled=false;download.textContent='重试';
      }
    }
    download.disabled=true;bar.hidden=true;
    message.textContent=start?'正在启动下载…':'正在读取模型状态…';
    timer=setTimeout(()=>poll(start),0);
  }
  return visible=>{box.hidden=!visible;refresh();};
}
function embeddingPanel(values){
  const panel=card('Embedding 向量模型','向量或混合检索时使用。本地推理需安装 embedding 依赖，选择内置模型后可提前下载，保存配置才会切换模型。下载期间自动回退 BM25。远程 API 会收到查询和候选资料。');
  panel.classList.add('embedding-panel');
  function profile(title,config){
    const group=node('details');group.append(node('summary',title));panel.append(group);
    const fs=node('div',undefined,'fields');group.append(fs);
    const provider=selectField(fs,'推理位置',[{value:'local',label:'本地 ONNX'},{value:'remote',label:'远程 API'}],config.provider);
    const builtins=['multilingual-e5-small','bge-small-zh-v1.5'];
    const local=selectField(fs,'本地模型',[...builtins,{value:'custom',label:'自定义 ONNX'}],builtins.includes(config.model)?config.model:'custom');
    const showDownload=modelDownload(group,local);
    const controls={};
    for(const [key,label] of Object.entries({model:'模型名',directory:'自定义模型目录',threads:'CPU 线程',max_length:'序列长度上限',endpoint:'远程 API 基址（含 /v1）',key_env:'密钥环境变量名',query_prefix:'查询前缀',document_prefix:'资料前缀'}))
      controls[key]=field(fs,label,config[key],typeof config[key]==='number'?'number':'text');
    controls.pooling=selectField(fs,'池化方式',['mean','cls'],config.pooling);
    const normalize=checkField(fs,'向量归一化',config.normalize);
    function update(){
      const remote=provider.value==='remote',custom=!remote&&local.value==='custom';
      local.parentElement.hidden=remote;
      showDownload(!remote&&!custom&&!group.hidden);
      for(const key of ['endpoint','key_env'])controls[key].parentElement.hidden=!remote;
      for(const key of ['threads','max_length'])controls[key].parentElement.hidden=remote;
      for(const key of ['directory','pooling'])controls[key].parentElement.hidden=!custom;
      for(const key of ['model','query_prefix','document_prefix'])controls[key].parentElement.hidden=!remote&&!custom;
    }
    for(const input of [provider,local])input.addEventListener('change',update);
    update();
    return {group,update,read(){
      const result={...config,provider:provider.value,normalize:normalize.checked};
      for(const [key,input] of Object.entries(controls))result[key]=typeof config[key]==='number'?Number(input.value):input.value;
      if(provider.value==='local'&&local.value!=='custom')result.model=local.value;
      else if(provider.value==='local'&&builtins.includes(result.model))throw Error('自定义模型需使用独立模型名');
      return result;
    }};
  }
  const persona=profile('人设向量模型',values.persona.embedding);
  persona.group.open=true;
  const shared=checkField(panel,'记忆沿用人设向量模型和 API 参数',!values.memory.embedding);
  const memory=profile('记忆向量模型',values.memory.embedding||values.persona.embedding);
  function update(){memory.group.hidden=shared.checked;memory.group.open=!shared.checked;memory.update();}
  shared.addEventListener('change',update);update();
  return {panel,read(next){
    next.persona.embedding=persona.read();
    next.memory.embedding=shared.checked?null:memory.read();
  }};
}
function retrievalPanel(group,response){
  const compact=group==='compact',isPersona=group!=='memory';
  const profile=values=>compact?values.persona.compact:values[group];
  const cfg=profile(response.values),r=cfg.retrieval;
  const title=compact?'精简单元化检索与转写':isPersona?'普通单元化检索':'记忆检索';
  const panel=node('details',undefined,'card retrieval-panel');
  const summary=node('summary',title+' · '+r.algorithm);
  panel.append(summary,node('p',compact?'常驻目标优先保留身份、硬边界、有效状态和指定常驻项，这些内容可超出目标。其他默认人格条目超出后转为按需。转写正文总量取原文比例与总上限中较小值，短文至少允许单条额度（仍受总上限约束）。超限自动重试一次。':isPersona?'仅影响普通单元化。按需时优先选相关性高的条目，同分再比较优先级。':'先按匹配阈值筛选，再结合重要性、时间和分层上限排序。','muted'));
  const status=response.retrieval_status?.[group];
  if(status)panel.append(node('p','最近检索 '+status.mode+' · 候选 '+status.count+(status.fallback?' · 回退 BM25，原因 '+status.fallback:''),'muted'));
  const fs=node('div',undefined,'fields');panel.append(fs);
  const read=isPersona&&!compact&&selectField(fs,'普通单元读取方式',[{value:'all',label:'全部读取'},{value:'on_demand',label:'按需读取'}],cfg.read_mode);
  const algorithm=selectField(fs,'检索算法',[{value:'bm25',label:'BM25'},{value:'bigram',label:'二元组'},{value:'embedding',label:'向量'},{value:'hybrid',label:'混合'}],r.algorithm);
  function numeric(name,value,min,max,step=1){
    const input=field(fs,name,value,'number');
    Object.assign(input,{min,max,step,required:true});return input;
  }
  const limits=compact?{
    resident_tokens:numeric('常驻目标（token）',cfg.resident_tokens,0,100000),
    unit_tokens:numeric('转写单条正文上限（token）',cfg.unit_tokens,1,30000),
    total_tokens:numeric('转写正文总上限（token）',cfg.total_tokens,1,100000),
    compression_percent:numeric('转写保留原文比例（%）',cfg.compression_percent,1,100)
  }:{};
  const threshold=numeric('匹配阈值（0–1）',cfg.match_threshold,0,1,'any');
  const limit=isPersona?numeric('按需单元上限',r.max_matches,1,200):numeric('记忆总条数上限',cfg.total_top_k,1,100);
  const params={k1:numeric('BM25 词频饱和度 k1',r.k1,.01,10,'any'),b:numeric('BM25 长度归一化 b',r.b,0,1,'any'),
    vector_limit:numeric('向量候选上限',r.vector_limit,1,200),vector_weight:numeric('混合检索向量权重',r.vector_weight,0,1,'any')};
  function show(){
    const a=algorithm.value;
    params.k1.parentElement.hidden=params.b.parentElement.hidden=!['bm25','hybrid'].includes(a);
    params.vector_limit.parentElement.hidden=!['embedding','hybrid'].includes(a);
    params.vector_weight.parentElement.hidden=a!=='hybrid';
  }
  algorithm.addEventListener('change',show);show();
  panel.append(button('保存'+title+'设置',async()=>{
    const next=(await api('/config')).values,target=profile(next);
    const number=input=>{if(!input.reportValidity())throw Error('请检查检索参数');return Number(input.value);};
    target.retrieval.algorithm=algorithm.value;
    for(const [key,input] of Object.entries(params))if(!input.parentElement.hidden)target.retrieval[key]=number(input);
    target.match_threshold=number(threshold);
    for(const [key,input] of Object.entries(limits))target[key]=number(input);
    if(read)target.read_mode=read.value;
    if(isPersona)target.retrieval.max_matches=number(limit);
    else target.total_top_k=number(limit);
    await api('/config','PUT',next);summary.textContent=title+' · '+algorithm.value;notice(title+'设置已保存。');
  },'primary'));
  return panel;
}
const personaModes={legacy:'A/soul',unitized:'单元化',compact:'精简单元化',lora:'LoRA 模式'};
function unitSection(body,persona,info,kind,budget,changed){
  const help=node('details');help.append(node('summary','人设单元怎么用（必读）'));
  help.append(node('p','baseline：核心身份，至少一个，必须全局可见、无时效、不可被替代，也不会被预算裁掉；resident：长期设定；trait：性格/行为倾向；value：价值观与关系立场；speech：说话风格；boundary：硬边界；state：只在某场景或时间段有效的状态；event：剧情事件（正文用过去时写，避免被当成当前事实）。','muted'));
  help.append(node('p','范围：global 或 scene:group / scene:private / scene:<raw_meta.scene 的自定义值>。知悉边界：只有包含 model 的单元才会进入 Prompt。按需选取先看相关性，同分再看优先级；证据/来源只用于审计，不会渲染，所以原话要写进正文。日常稳定设定留空生效/失效时间；临时状态才填时间。','muted'));
  help.append(node('p','普通单元可全读或按需。精简单元始终分层，默认保留身份和硬边界，状态按条件，性格、语言、价值观超过常驻目标后按需，关系、事件和示例按需。','muted'));
  body.append(help);
  const holder=node('div',undefined,'stack');
  const editor=unitEditor(holder,info.unit_sets[kind],kind==='compact',changed);
  const importer=card('LLM 转写导入单元','辅助模型将所选资料转写为'+personaModes[kind]+'草稿。在下方审核后点击「保存人设」，生效模式由你选择。');
  const source=node('textarea');source.className='persona-text';source.setAttribute('aria-label','待转写的人设文本');
  const upload=node('input');upload.type='file';upload.multiple=true;upload.accept='.md,.txt,text/plain,text/markdown';upload.setAttribute('aria-label','导入人设文本文件');
  upload.addEventListener('change',async()=>{try{const parts=[];for(const f of upload.files)parts.push(new TextDecoder('utf-8',{fatal:true}).decode(await f.arrayBuffer()));source.value=parts.join('\n\n');}catch(e){notice('文件读取失败，请使用 UTF-8 文本。');}});
  const origin=selectField(importer,'转写来源',[{value:'text',label:'粘贴或上传'},{value:'legacy',label:'已保存 A/soul'},{value:'unitized',label:'已保存普通单元'}],'legacy');
  importer.append(upload,source);
  function showSource(){source.hidden=upload.hidden=origin.value!=='text';}
  origin.addEventListener('change',showSource);showSource();
  const count=field(importer,'生成单元条数（留空由模型判断，1–200）','','number');count.min='1';count.max='200';count.step='1';
  count.setAttribute('data-persona-import-count','');
  importer.append(button('由 LLM 转写并导入待审核单元',async()=>{
    if(origin.value==="text"&&!source.value.trim())throw Error('请填写待转写的人设文本');
    const n=count.value.trim()===''?null:Number(count.value);
    if(n!==null&&(!Number.isInteger(n)||n<1||n>200))throw Error('单元条数须为 1 到 200 的整数，或留空');
    const result=await api('/personas/'+encodeURIComponent(persona.id)+'/transcribe','POST',{text:source.value,count:n,source:origin.value,target:kind,source_version:info.source_version});
    if(editor.value.length+result.units.length>200)throw Error('合并后超过 200 个单元，请先删减现有单元或减少生成条数');
    editor.addDrafts(result.units);state.dirty=true;notice('已添加 '+result.units.length+' 个待审核单元，请在新增单元中编辑，审核后保存人设。');
  }));
  body.append(importer,holder);
  const query=field(body,'按需预览匹配文本','');
  const previewOut=node('div');const scene=field(body,'预览场景（如 private/group）',info.preview?.scene||'private');
  const preview=button('预览渲染',async()=>{
    const result=await api('/personas/'+encodeURIComponent(persona.id)+'/preview','POST',{units:editor.value,persona_mode:kind,query:query.value,scene:scene.value.trim()||'private',...(budget.value?{unit_budget:Number(budget.value)}:{})});
    const render=result.render;const warnings=[];
    if(result.over_legacy_cap)warnings.push('A/soul 超限 '+result.legacy_tokens+' > '+result.persona_cap);
    if(result.over_unit_cap)warnings.push('单元化超限 '+result.tokens+' > '+result.budget);
    if(result.over_all_caps)warnings.push('A/soul 与单元化同时超限');
    previewOut.replaceChildren(node('p','渲染 '+render.text.length+' 字 · '+result.tokens+' token / 单元预算 '+(result.budget??'不限')+' · 选用 '+render.unit_ids.length+' 单元 · 过滤 '+render.filtered.length+' · 裁剪 '+render.truncated.length+(warnings.length?' · '+warnings.join('；'):''),'muted'),node('pre','' +render.text),jsonBox({selected:render.unit_ids,filtered:render.filtered,truncated:render.truncated,render_hash:render.render_hash}));
  });
  body.append(preview,previewOut);
  return {editor,source,count,origin,showSource};
}
function personaEditorBody(body,persona,info){
  const fields=node('div',undefined,'fields');
  const budget=field(fields,'单元预算（token，留空沿用全局）',info.unit_budget_override??'','number');
  const trig=field(fields,'触发名字（逗号分隔）',(info.trigger_names||[]).join(','));
  const mode=selectField(fields,'保存后生效的模式',Object.entries(personaModes).map(([value,label])=>({value,label})),info.persona_mode);
  const loraLabel=node('label','LoRA 人设（最多 500 字，用于激活微调模型的角色与说话方式）');
  const lora=node('textarea');lora.className='persona-text';lora.value=info.lora_persona||'';lora.maxLength=500;lora.setAttribute('aria-label','LoRA 人设，最多 500 字');
  const loraCount=node('small',lora.value.length+' / 500 字','muted');lora.addEventListener('input',()=>{loraCount.textContent=lora.value.length+' / 500 字';markEdited();});
  loraLabel.append(lora,loraCount);fields.append(loraLabel);loraLabel.hidden=mode.value!=='lora';
  mode.addEventListener('change',()=>{loraLabel.hidden=mode.value!=='lora';markEdited();});
  const sections={},units={},dirty=new Set();
  function markEdited(){body.dataset.edited='true';state.dirty=true;}
  fields.addEventListener('input',markEdited);
  function section(kind){
    const panel=node('details',undefined,'persona-section');
    const title=node('summary');
    const meta=node('span','','muted');
    title.append(node('strong',personaModes[kind]),meta);
    if(info.persona_mode===kind)title.append(node('span','生效中','pill'));
    const content=node('div',undefined,'stack persona-content');
    panel.append(title,content);body.append(panel);sections[kind]=panel;
    if(kind==='legacy'){
      meta.textContent=info.files.length+' 个文件 · '+info.legacy_tokens+' token';
      return content;
    }
    meta.textContent=info.unit_sets[kind].length+' 个单元 · LLM 转写';
    units[kind]=unitSection(content,persona,info,kind,budget,()=>{
      dirty.add(kind);markEdited();
      meta.textContent=units[kind].editor.value.length+' 个单元 · 未保存';
    });
  }
  const legacy=section('legacy');
  legacy.addEventListener('input',markEdited);
  legacy.append(node('p','建议 A+soul ≤ '+info.recommended_persona_chars+' 字。精简模式按预算保留可选单元，其他模式超限会提示。必需内容超出总预算时回合会明确报错。user.md 属于聊天对象，不在这里编辑。','muted'));
  if(info.ignored_files&&info.ignored_files.length)legacy.append(node('p','已忽略非人设文件：'+info.ignored_files.join('、')+'。user.md 属于聊天对象档案；角色行为约束请移回 A_/soul.md。','muted'));
  const editors={};for(const f of info.files){const label=node('label',f.name);
    const ta=node('textarea');ta.className='persona-text';ta.value=f.text;ta.setAttribute('aria-label',f.name);label.append(ta);
    if(f.name==='soul.md')label.append(node('small','如需设置回复字数限制，请注明“仅限制原文”，以免影响附加输出。','muted'));
    legacy.append(label);editors[f.name]=ta;}
  section('unitized');section('compact');
  const capWarn=node('div');
  if(info.over_legacy_cap)capWarn.append(node('p','A/soul 超限：'+info.legacy_tokens+' token > '+info.persona_cap+' token（仅提示，不裁切）','pill demo'));
  if(info.over_unit_cap)capWarn.append(node('p','单元化单元超限：'+info.unit_tokens+' token > '+info.unit_budget+' token（仅提示，不裁切）','pill demo'));
  if(info.over_all_caps)capWarn.append(node('p','A/soul 与单元化同时超限：请检查是否两套设定都过长。','pill demo'));
  if(capWarn.childNodes.length)body.append(capWarn);
  body.append(fields,button('保存人设',async()=>{
    const unit_sets={};
    for(const kind of dirty){
      const rows=units[kind].editor.value;
      if(!rows.length||rows.some(u=>!u.text.trim())){
        sections[kind].open=true;
        throw Error(personaModes[kind]+'需保留核心身份，并填写每个单元的正文');
      }
      unit_sets[kind]=rows;
    }
    const files=Object.fromEntries(Object.entries(editors).map(([name,area])=>[name,area.value]));
    if(lora.value.length>500)throw Error('LoRA 人设最多 500 字');
    const trigger_names=trig.value.split(/[,，]/).map(x=>x.trim()).filter(Boolean);
    const saved=await api('/personas/'+encodeURIComponent(persona.id),'PUT',{
      files,trigger_names,source_version:info.source_version,persona_mode:mode.value,lora_persona:lora.value,
      unit_budget:budget.value.trim()===''?'':Number(budget.value),unit_sets
    });
    body.replaceChildren();
    const fresh=personaEditorBody(body,persona,saved);
    for(const kind of Object.keys(sections)){
      fresh.sections[kind].open=sections[kind].open;
      if(units[kind]){
        for(const name of ['source','count','origin'])fresh.units[kind][name].value=units[kind][name].value;
        fresh.units[kind].showSource();
      }
    }
    delete body.dataset.edited;
    state.dirty=!!document.querySelector('[data-edited]');
    persona.modeLabel.textContent=personaModes[saved.persona_mode];
    notice('人设已保存，下一轮使用 '+personaModes[saved.persona_mode]+'。');
  },'primary'));
  return {sections,units};
}
async function subjectsPanel(host){
  const section=card('聊天对象档案 user.md','资料按聊天对象绑定，不属于任何角色；群聊默认按群+发言者隔离，昵称变更不改变归属。');
  let subjects=[],current='';try{subjects=await api('/subjects');}catch(e){section.append(node('p','无法加载聊天对象：'+e.message,'muted'));}
  const search=field(section,'搜索（平台/展示名/主体 ID）','');
  const kind=selectField(section,'分类',[{value:'',label:'全部'},{value:'web-private',label:'Web 私聊'},{value:'qq-private',label:'QQ 私聊'},{value:'qq-group',label:'QQ 群聊'}],'');
  const list=node('div');section.append(list);
  const editor=card('编辑档案');const title=node('p','先选择一个聊天对象。','muted');
  const text=node('textarea');text.className='persona-text';text.setAttribute('aria-label','聊天对象档案正文');
  const version=node('p','','muted');const statusLine=node('p','','muted');
  const save=button('保存档案',async()=>{if(!current)throw Error('请先选择聊天对象');const result=await api('/subjects/'+encodeURIComponent(current),'PUT',{text:text.value});notice('档案已保存（版本 '+result.version+'），下一轮生效。');subjects=await api('/subjects');draw();},'primary');
  const remove=button('禁用档案',async()=>{if(!current)return;if(!confirm('禁用该聊天对象的档案？'))return;await api('/subjects/'+encodeURIComponent(current),'DELETE');notice('档案已禁用。');subjects=await api('/subjects');current='';draw();},'danger');
  const restore=button('恢复档案',async()=>{if(!current)throw Error('请先选择聊天对象');await api('/subjects/restore','POST',{subject_id:current});notice('档案已恢复。');subjects=await api('/subjects');draw();});
  editor.append(title,statusLine,version,node('label','档案正文（该对象自己的信息，只用于理解此用户）'),text,save,remove,restore);
  const create=card('新建空档案','仅在已知规范化 subject ID 时使用；普通档案由聊天对象列表选择编辑。');
  const sid=field(create,'subject ID', '');create.append(button('创建空档案',async()=>{const value=sid.value.trim();if(!value)throw Error('请填写 subject ID');await api('/subjects','POST',{subject_id:value,text:''});subjects=await api('/subjects');current=value;text.value='';notice('已创建空档案');draw();}));
  const merge=card('合并/改绑','把一个对象档案并入另一个对象；已存在的目标正文优先，冲突会提示但不静默覆盖。');
  const source=selectField(merge,'源对象',[{value:'',label:'选择源'}],'');const target=selectField(merge,'目标对象',[{value:'',label:'选择目标'}],'');
  merge.append(button('预览并合并',async()=>{if(!source.value||!target.value)throw Error('请选择源与目标');if(source.value===target.value)throw Error('源与目标不能相同');const targetId=target.value;if(!confirm('把源对象档案合并到目标对象？源档案会保留审计记录。'))return;const result=await api('/subjects/merge','POST',{source:source.value,target:targetId});notice(result.conflict?'已合并；两边正文不同，目标正文保留。':'已合并。');subjects=await api('/subjects');await selectSubject(targetId);}));
  function draw(){
    const query=search.value.trim().toLowerCase(),filter=kind.value;
    const rows=subjects.filter(s=>{const category=s.channel==='web'?'web-private':(s.channel==='qq'||s.channel==='napcatqq')?(s.conversation_type==='group'?'qq-group':'qq-private'):'';if(filter&&category!==filter)return false;return !query||[s.channel,s.display_name,s.subject_id,s.conversation_id].some(v=>String(v||'').toLowerCase().includes(query));});
    list.replaceChildren();
    for(const s of rows){const row=node('div',undefined,'row between');row.append(node('strong',s.display_name||s.platform_user_id),node('span',(s.channel||'?')+' · '+s.conversation_type+' · '+(s.has_profile?'档案 v'+s.profile_version+(s.deleted?'（已禁用）':''):'尚无档案'),'muted'),button('编辑',()=>selectSubject(s.subject_id)));list.append(row);}
    if(!rows.length)list.append(node('p','没有匹配的聊天对象；收到 Web/QQ 消息后会出现在这里。','muted'));
    const options=[...subjects.filter(s=>!s.deleted&&s.has_profile).map(s=>({value:s.subject_id,label:(s.display_name||s.platform_user_id)+' · '+s.subject_id}))];
    const chosen=subjects.find(s=>s.subject_id===current);
    const placeholder=(label)=>{const option=node('option',label);option.value='';return option;};
    source.replaceChildren(placeholder('选择源'));target.replaceChildren(placeholder('选择目标'));
    for(const option of options){for(const select of [source,target]){const el=node('option',option.label);el.value=option.value;select.append(el);}}
    title.textContent=chosen?(chosen.display_name+' · '+chosen.channel+' · '+chosen.conversation_type):'先选择一个聊天对象。';
    version.textContent=chosen?'主体 ID：'+chosen.subject_id+' · 档案版本 '+(chosen.profile_version||0)+(chosen.deleted?' · 已禁用':''):'';
    statusLine.textContent=chosen&&!chosen.has_profile?'该对象尚无档案；保存后会按对象独立存储。':'';
    text.value=chosen?text.value:'';text.disabled=!chosen;
  }
  async function selectSubject(id){current=id;const detail=await api('/subjects/'+encodeURIComponent(id));text.value=detail.text||'';draw();}
  host.append(section,editor,create,merge);draw();
}
const views={
 async overview(host){const [s,usage]=await Promise.all([api('/status'),api('/usage')]);const hero=node('div',undefined,'hero');hero.append(node('span','核心已就绪','pill'),node('h2','和邦多利角色聊天'));hero.append(button('开始对话 →',()=>{location.hash='chat';}));host.append(hero);const grid=node('div',undefined,'grid');for(const [name,value,desc] of [['对话回合',s.turns],['会话',s.conversations],['正在处理',s.active_turns]]){const c=card(name,desc);c.append(node('div',String(value),'stat'));grid.append(c);}if(s.demo){const c=card('当前使用演示模型','无需密钥即可验证核心、人设与插件；在核心配置中添加 OpenAI-compatible 提供商后开始真实聊天。');c.classList.add('wide');grid.append(c);}if(s.recent_errors.length||s.failed_commits.length){const c=card('近期异常');for(const e of s.recent_errors)c.append(node('p',e.turn_id+' · '+e.outcome,'muted'));for(const tid of s.failed_commits)c.append(button('仅重试提交 '+tid.slice(0,8),async()=>{await api('/turns/'+tid+'/retry-commit','POST');await render();}));c.classList.add('wide');grid.append(c);}const usageCard=card('Token 消耗','累计模型实际返回的用量：主回复、工具轮次、后台任务、planner、插件和模型测试；未返回用量的不估算。');usageCard.classList.add('wide');const totals=usage.total||{};const statRow=node('div',undefined,'usage-stats');for(const [label,value] of [['总 Token',totals.total||0],['输入',totals.prompt||0],['输出',totals.completion||0]]){const box=node('div',undefined,'usage-stat');box.append(node('strong',String(value)),node('span',label));statRow.append(box);}usageCard.append(statRow);usageCard.append(node('p','已记录请求 '+(usage.coverage?.calls||0)+' 次；未返回用量 '+(usage.coverage?.unknown||0)+' 次。','muted'));for(const item of usage.by_source||[])usageCard.append(node('p',item.source+' · '+item.total+' Token · '+item.calls+' 次','muted'));for(const item of usage.by_plugin||[])if(item.plugin_id)usageCard.append(node('p','插件 '+item.plugin_id+' · '+item.total+' Token','muted'));
const convTable=node('table');const head=node('tr');for(const label of ['会话','请求','输入','输出','合计'])head.append(node('th',label));convTable.append(head);for(const row of (usage.by_conversation||[]).slice(0,8)){const tr=node('tr');tr.append(node('td',row.conversation_title||row.conversation_key.slice(0,16)),node('td',String(row.calls)),node('td',row.known===false?'未知':String(row.prompt)),node('td',row.known===false?'未知':String(row.completion)),node('td',row.known===false?'未知':String(row.total)));convTable.append(tr);}usageCard.append(convTable);const callDetail=node('details');callDetail.append(node('summary','最近单次调用'));const callTable=node('table');const ch=node('tr');for(const label of ['时间','会话','类型','输入','输出','合计'])ch.append(node('th',label));callTable.append(ch);for(const row of (usage.calls||[]).slice(0,12)){const tr=node('tr');tr.append(node('td',new Date(row.created_at*1000).toLocaleTimeString()),node('td',(row.conversation_title||'').slice(0,18)),node('td',row.task||row.kind),node('td',row.known===false?'未知':String(row.prompt)),node('td',row.known===false?'未知':String(row.completion)),node('td',row.known===false?'未知':String(row.total)));callTable.append(tr);}callDetail.append(callTable);usageCard.append(callDetail);grid.append(usageCard);host.append(grid);},
 async chat(host){state.conversations=await api('/conversations');state.personas=await api('/personas');if(!state.conversations.length){await api('/conversations','POST',{});state.conversations=await api('/conversations');}if(!state.conversations.some(c=>c.key===state.conversation))state.conversation=state.conversations[0].key;const layout=node('div',undefined,'chat-layout');const sessions=card('会话');sessions.classList.add('sessions');sessions.append(button('＋ 新会话',async()=>{const c=await api('/conversations','POST',{title:'会话 '+(state.conversations.length+1)});state.conversation=c.key;state.draft='';await render();}));for(const c of state.conversations){const row=node('div',undefined,'session-row');const pick=button(c.title,async()=>{state.draft=$('#message')?.value||'';state.conversation=c.key;state.draft='';await render();},'session'+(c.key===state.conversation?' selected':''));pick.title=c.title;pick.dataset.channel=c.channel||'web';const acts=node('div',undefined,'session-actions');acts.append(button('✎',async()=>{const title=prompt('重命名会话',c.title);if(title===null)return;const next=title.trim();if(!next)return;await api('/conversations/'+encodeURIComponent(c.key),'PUT',{title:next});state.conversations=await api('/conversations');await render();notice('会话已重命名。');},'session-action'));acts.append(button('✕',async()=>{if(!confirm('删除会话「'+c.title+'」？消息、回合和会话级记忆会被删除。'))return;await api('/conversations/'+encodeURIComponent(c.key),'DELETE');state.optimistic=state.optimistic.filter(x=>x.conversation!==c.key);state.active.delete(c.key);state.conversations=await api('/conversations');if(state.conversation===c.key)state.conversation=state.conversations[0]?.key||null;await render();notice('会话已删除。');},'session-action danger'));row.append(pick,acts);sessions.append(row);}const main=card();main.classList.add('chat-main');const toolbar=node('div',undefined,'chat-toolbar');const currentConversation=state.conversations.find(c=>c.key===state.conversation);const external=currentConversation?.can_send===false;toolbar.append(node('strong',external?'外部通道记录 · '+currentConversation.channel:'本地聊天室'));const select=node('select');select.setAttribute('aria-label','会话人设');select.disabled=external;const reset=node('option','跟随默认人设');reset.value='';select.append(reset);for(const p of state.personas){const o=node('option',p.name);o.value=p.id;select.append(o);}select.value=state.conversations.find(c=>c.key===state.conversation)?.persona||'';select.addEventListener('change',async()=>{try{await api('/personas/binding','PUT',{conversation_key:state.conversation,persona:select.value});notice('人设绑定已更新，下一轮生效。');}catch(e){notice(e.message);}});toolbar.append(select);if(currentConversation){const id=node('small','会话 ID：'+(currentConversation.policy_id||JSON.parse(currentConversation.key)[1]+':'+JSON.parse(currentConversation.key)[3]),'muted');id.title='主动回复白名单使用此 ID；会话改名不会改变 ID';toolbar.append(id);const [,channel,kind,cid]=JSON.parse(currentConversation.key);if(kind==='private'&&channel!=='napcatqq')toolbar.append(node('small','插件会话 ID：'+channel+':'+cid.replace(/^private:/,''),'muted'));}const messages=node('div',undefined,'messages');messages.id='messages';const composer=node('div',undefined,'composer');const text=node('textarea');text.id='message';text.disabled=external;text.placeholder=external?'此会话来自外部通道，请在原通道发送消息。':'发送消息，开始对话…';text.setAttribute('aria-label','消息');text.value=state.draft;text.addEventListener('input',()=>state.draft=text.value);const controls=node('div',undefined,'row');const status=node('span','Enter 发送 · Shift+Enter 换行','hint');status.id='chat-status';const actions=node('div',undefined,'row');const stop=button('停止',async()=>{const tid=state.active.get(state.conversation);if(tid&&tid!=='submitting')await api('/turns/'+tid+'/cancel','POST');},'danger');stop.id='stop';const send=button('发送 ↑',sendMessage,'primary');send.id='send';send.dataset.managed='1';text.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();send.click();}});actions.append(stop,send);controls.append(status,actions);const files=node('input');files.type='file';files.multiple=true;files.accept='image/*,audio/*';
files.addEventListener('change',async()=>{try{for(const file of files.files){const data=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=reject;reader.readAsDataURL(file);});const saved=await api('/media','POST',{mime:file.type,data});pendingMedia.push({type:file.type.startsWith('image/')?'image':'audio',id:saved.id,mime:file.type});}notice('附件已保存：'+pendingMedia.length);}catch(e){notice(e.message);}});
composer.append(text,files,controls);main.append(toolbar,messages,composer);layout.append(sessions,main);host.append(layout);await loadMessages();updateChatControls();},
 async config(host){
  const response=await api('/config');
  const values=response.values;
  state.config=values;
  const stack=node('div',undefined,'stack');
  const access=card('管理员与命令','每行填写一项。管理员使用稳定用户 ID，例如 napcatqq:123456 或绑定后的 person_id。名单对所有命令及其别名生效。未列入 /plugin 时，普通用户也可启停、重载插件和修改共享配置。');
  function lines(title,items,example){
    const label=node('label',title),area=node('textarea');
    area.rows=4;area.placeholder=example;area.value=items.join('\n');label.append(area);access.append(label);
    return ()=>[...new Set(area.value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean))];
  }
  const adminIds=lines('管理员 ID',values.admins,'napcatqq:123456');
  const restricted=lines('仅管理员可使用的命令',values.admin_commands||[],'/persona');
  const commands=node('div');access.append(node('h3','当前 / 命令（核心重启或插件重载后更新）'),commands);
  async function refreshCommands(revision){
    if(commandCache?.revision!==revision){
      commandCache={revision,items:api('/commands')};
    }
    const current=commandCache;
    try{
      const items=await current.items;
      if(current!==commandCache)return;
      const selected=new Set(values.admin_commands.map(name=>name.replace(/^\//,'')));
      const locked=new Set(items.filter(item=>selected.has(item.name)).map(item=>item.canonical));
      commands.replaceChildren(...items.map(item=>node('p','/'+item.name+(locked.has(item.canonical)?' 【仅管理员】':'')+' · '+item.description)));
    }catch(e){if(current!==commandCache)return;commandCache=null;commands.replaceChildren(node('p','命令列表加载失败：'+e.message));}

  }
  const models=card('模型提供商','原生联网仅用于主回复，优先于独立搜索。模型和接口均需支持所选搜索协议。联网测试可在保存或开启前单独试用，可能产生搜索和模型费用。');
  const searchModels=card('独立联网搜索提供商','仅接收检索词和搜索指令。需要启用工具，且主回复模型支持工具调用。联网测试只请求当前提供商，可能产生费用。');
  const searchList=node('div');searchModels.append(searchList);
  models.append(node('p','模型提供商列表与密钥为所有核心共享；当前模型选择仅当前核心使用。','muted'));
  const core={value:''};
  const list=node('div');models.append(list);
  function provider(p){
    const c=node('div',undefined,'provider');
    const fs=node('div',undefined,'fields');const refs={};
    for(const[k,l]of [['id','标识'],['model','模型名称'],['base_url','Base URL'],['key_env','密钥环境变量名（可选）']])refs[k]=field(fs,l,p[k]||'');
    refs.api_key=field(fs,'API Key（可选，本地 API 可留空）','','password');
    refs.api_key.placeholder=p.api_key_configured?'已保存；留空保留原密钥，切换本地无密钥 API 请勾选清除':'可留空（Ollama 等本地 API 通常无需密钥）';
    refs.api_key.autocomplete='new-password';refs.api_key.spellcheck=false;
    refs.key_env.placeholder='例如 DEEPSEEK_API_KEY';refs.key_env.autocomplete='off';
    const clearLabel=node('label',undefined,'switch-row');const clear=node('input');clear.type='checkbox';clear.className='plugin-switch';clear.setAttribute('role','switch');
    clearLabel.append(clear,document.createTextNode(' 清除已保存的 API Key（填写新值则替换）'));
    c.clearKey=clear;c.refs=refs;
    c.searchOnly=p.roles?.length===1&&p.roles[0]==='search';
    const group=c.searchOnly?searchList:list;
    if(!c.searchOnly){
      c.roleInputs=['main','auxiliary'].map(role=>{const input=switchField(fs,role==='main'?'主回复':'辅助',(p.roles||['main','auxiliary']).includes(role));input.value=role;return input;});
      c.nativeSearch=switchField(fs,'原生联网搜索',p.native_search);
      c.multimodal=switchField(fs,'支持多模态',p.multimodal);
    }
    const searchLabel=node('label','联网搜索协议');
    c.searchProtocol=node('select');
    for(const [value,label] of Object.entries({auto:'自动识别',deepseek:'DeepSeek',openai:'GPT · OpenAI Responses',gemini:'Gemini · Google Search',claude:'Claude · Messages',qwen:'Qwen · 百炼',compatible:'兼容接口 · 服务端自动联网'})){
      const option=node('option',label);option.value=value;c.searchProtocol.append(option);
    }
    c.searchProtocol.value=p.search_protocol||'auto';
    searchLabel.append(c.searchProtocol);fs.append(searchLabel);
    fs.append(node('p','按域名和模型名称识别。中转接口可手动选择。未知模型按服务端自动联网测试，不额外添加搜索参数。','muted'));
    c.thinkingConfigured=typeof p.thinking_enabled==='boolean';
    c.thinking=switchField(fs,'思考模式',p.thinking_enabled===true);
    c.thinking.indeterminate=!c.thinkingConfigured;
    c.thinkingStatus=node('span',c.thinkingConfigured?(p.thinking_enabled?'已开启':'已关闭'):'接口默认','muted');
    fs.append(c.thinkingStatus);
    c.thinking.addEventListener('change',()=>{c.thinkingConfigured=true;c.thinking.indeterminate=false;c.thinkingStatus.textContent=c.thinking.checked?'已开启':'已关闭';});
    const thinkingLabel=node('label','思考参数格式');
    const thinkingParameter=node('select');
    for(const[value,text]of [['auto','自动识别'],['enable_thinking','enable_thinking（通义 / 兼容服务）'],['thinking','thinking（DeepSeek）'],['reasoning_effort','reasoning_effort（OpenAI）']]){
      const option=node('option',text);option.value=value;thinkingParameter.append(option);
    }
    thinkingParameter.value=p.thinking_parameter||'auto';
    thinkingLabel.append(thinkingParameter);fs.append(thinkingLabel);c.thinkingParameter=thinkingParameter;
    fs.append(node('p','未设置的开关沿用接口默认行为，点击后明确开启或关闭；需要模型支持切换。中转服务识别不准时可选择参数格式。','muted'));
    fs.append(button('恢复接口默认思考设置',()=>{c.thinkingConfigured=false;c.thinking.checked=false;c.thinking.indeterminate=true;c.thinkingStatus.textContent='接口默认';state.dirty=true;revision++;result.textContent='已恢复接口默认，请重新测试。';}));
    fs.append(button('↑ 提高优先级',()=>{if(c.previousElementSibling)group.insertBefore(c,c.previousElementSibling);state.dirty=true;}),button('↓ 降低优先级',()=>{if(c.nextElementSibling)group.insertBefore(c.nextElementSibling,c);state.dirty=true;}));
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
    const searchResult=node('div',undefined,'search-probe');
    searchResult.setAttribute('role','status');
    c.addEventListener('input',()=>searchResult.replaceChildren());
    const searchTest=button('测试联网搜索',async()=>{
      const version=revision,started=Date.now();
      searchTest.disabled=true;
      searchResult.replaceChildren(node('p','正在联网查询 NASA 最新新闻…','muted'));
      try{
        const body={provider:readProvider(c),search:true};
        const seconds=Number(timeout.value);
        if(Number.isFinite(seconds)&&seconds>=1&&seconds<=120)body.timeout=seconds;
        const out=await api('/providers/test','POST',body);
        if(version!==revision)return;
        const title=!out.ok?'测试失败':out.verified?'已验证联网搜索':'未验证联网';
        searchResult.replaceChildren(node('strong',title+' · '+out.protocol+' · '+(out.elapsed_ms/1000).toFixed(2)+' 秒'));
        searchResult.append(node('p',out.error||out.evidence||'接口没有返回搜索记录或结构化来源，仅凭回答无法确认联网。','muted'));
        if(out.text)searchResult.append(node('p',out.text));
        for(const source of out.sources||[]){
          if(!/^https?:\/\//i.test(source.url))continue;
          const link=node('a',source.title||source.url);link.href=source.url;link.target='_blank';link.rel='noopener noreferrer';
          const row=node('div');row.append(link);searchResult.append(row);
        }
      }catch(e){
        if(version===revision)searchResult.replaceChildren(node('p','测试失败 · '+((Date.now()-started)/1000).toFixed(2)+' 秒 · '+e.message));
      }finally{searchTest.disabled=false;}
    });
    c.append(fs,node('p',p.api_key_configured?'密钥状态：已保存。直接填写的新密钥优先于环境变量。':'密钥状态：未保存。可填写密钥、设置环境变量，或留空连接无需密钥的本地服务。','muted'),clearLabel,
      test,result,searchTest,searchResult,button('移除此提供商',()=>{if(core.value===refs.id.value.trim())core.value='';c.remove();state.dirty=true;},'danger'));
    group.append(c);
  }
  values.llm.providers.forEach(provider);
  searchModels.append(button('＋ 添加联网搜索提供商',()=>{
    provider({id:'search-'+(searchList.children.length+1),roles:['search'],model:'',base_url:'',key_env:''});
    state.dirty=true;
  }));
  models.append(button('＋ 添加提供商',()=>{provider({id:'provider-'+(list.children.length+1),model:'',base_url:'https://api.openai.com/v1',key_env:''});state.dirty=true;}));
  models.append(node('p','直接填写的密钥保存在本机 config.yaml 中，请妥善保管配置文件。日志会自动脱敏密钥。','muted'));
  const embeddings=embeddingPanel(values);
  const settings=card('核心参数','同一用户跨会话共享身份；记忆、judge、主动开口等设置见对应管理页。');
  const fields=node('div',undefined,'fields');const refs={};
  const chatTimezone=field(fields,'对话时区（IANA，如 Asia/Shanghai）',values.timezone||'Asia/Shanghai');
  settings.append(node('p','模型收到的当前时间使用对话时区，默认 Asia/Shanghai（北京时间）；任务时区及主动回复时区仍在对应页面单独设置。','muted'));
  for(const[key,label]of [['total','总 token 预算'],['persona','人设预算（固定值，超出时提示）'],['history','历史预算'],['history_rounds','历史轮数'],['minimum_rounds','保底轮数']])refs[key]=field(fields,label,values.budget[key],'number');
  const skipSelfImages=switchField(fields,'不解析自己的图片（仍计入上下文轮数）',values.media.skip_self_images);
  const imageCount=field(fields,'图片上下文数量（仅用户图片计数）',values.media.image_count,'number');
  const prefixes=field(fields,'触发前缀（逗号分隔）',values.trigger.prefixes.join(','));
  const replyDelay=field(fields,'模拟回复延迟上限（秒）',values.trigger.reply_delay_s,'number');
  replyDelay.min='0';replyDelay.step='any';
  settings.append(node('p','触发回复后，在 0 到设定秒数之间随机等待，再开始主回复及后续插件动作。填 0 立即开始。','muted'));
  const timeout=field(fields,'模型超时（秒）',values.llm.timeout,'number');
  const blacklist=field(fields,'超时拉黑秒数',values.llm.blacklist_seconds,'number');
  const attempts=field(fields,'最多调用次数',values.llm.attempts,'number');settings.append(fields);settings.append(node('p','人设预算为固定提示值，不会自动扩容，也不会截断人设。长人设仍需足够的总预算，并为历史、动态上下文、工具及输出保留空间；预算采用区分中英文的 token 估计。','muted'));
  const advanced=card('高级配置','完整 JSON 中不返回已保存的密钥；省略或留空 api_key 保留原值，clear_api_key: true 可清除。');
  const details=node('details');details.append(node('summary','编辑完整配置'));
  const editor=node('textarea');editor.className='config-json';editor.value=JSON.stringify(values,null,2);let advancedChanged=false;
  editor.addEventListener('input',()=>{advancedChanged=true;state.dirty=true;});details.append(editor);advanced.append(details);
  const save=button('校验并保存',async()=>{
    let next;
    if(advancedChanged){next=JSON.parse(editor.value);}else{
      next=structuredClone(values);
      embeddings.read(next);
      next.admins=adminIds();
      next.admin_commands=[...new Set(restricted().map(s=>s.replace(/^\//,'')))];
      next.timezone=chatTimezone.value.trim();
      next.llm.providers=[...list.children,...searchList.children].map(readProvider);
      next.media.image_count=Number(imageCount.value);
      next.media.skip_self_images=skipSelfImages.checked;
      next.llm.primary='';
      next.llm.blacklist_seconds=Number(blacklist.value);
      for(const[k,input]of Object.entries(refs))next.budget[k]=Number(input.value);
      if(!Number.isFinite(replyDelay.valueAsNumber)||replyDelay.valueAsNumber<0)throw Error('模拟回复延迟请填写非负秒数');
      next.trigger.reply_delay_s=replyDelay.valueAsNumber;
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
  const cleanup=card('本地数据自动清理','所有核心共用。可设置每日清理时间，以及聊天记录、追踪、媒体原件和解析缓存的保留天数。');
  cleanup.append(button('打开清理设置',()=>{
    const panel=document.querySelector('#retention');
    document.querySelector('#core-switcher').click();
    panel.open=true;
    panel.querySelector('summary').focus();
    panel.scrollIntoView({block:'start'});
  }));
  stack.addEventListener('input',()=>state.dirty=true);stack.append(cleanup,models,searchModels,embeddings.panel,settings,access,advanced,save);host.append(stack);commandPanel=refreshCommands;refreshCommands(response.plugin_revision);
 },
 async personas(host){
  host.className='stack';personaCreateForm(host);
  const ps=await api('/personas');let def='';try{def=(await api('/personas/default')).default;}catch(e){def='';}
  const top=node('div',undefined,'card row between');const fs=node('div',undefined,'fields');
  const pick=selectField(fs,'默认人设',ps.map(p=>({value:p.id,label:p.name+' · '+p.id})),def);
  top.append(fs,button('保存默认人设',async()=>{const value=await api('/personas/default','PUT',{persona:pick.value});
  await render();notice('默认人设已更新为 '+value.default+'。');},'primary'));
  host.append(top);
  const config=await api('/config');
  host.append(retrievalPanel('persona',config),retrievalPanel('compact',config));
  const grid=node('div',undefined,'stack');
  for(const p of ps){const d=document.createElement('details');
    d.className='card persona-card';
    const summary=document.createElement('summary');
    summary.append(node('strong',p.name),node('span',' · '+p.id+' · v'+p.version,'muted'));
    if(p.id===def)summary.append(node('span','默认','pill'));
    p.modeLabel=node('span',personaModes[p.persona_mode],'pill persona-mode');summary.append(p.modeLabel);
    if(p.over_recommended)summary.append(node('span','超出建议字数（可正常保存）','pill demo'));
    d.append(summary);const body=node('div',undefined,'persona-body stack');d.append(body);
    d.addEventListener('toggle',async()=>{if(!d.open||d.dataset.loaded)return;d.dataset.loaded='1';
      body.append(node('p','加载中…','muted'));
      try{const info=await api('/personas/'+encodeURIComponent(p.id));
        body.replaceChildren();personaEditorBody(body,p,info);
      }catch(e){delete d.dataset.loaded;body.replaceChildren(node('p',e.message,'muted'));}});grid.append(d);}
  host.append(grid);await subjectsPanel(host);},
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
      const options=[{value:'默认人设',label:'默认人设（跟随核心默认设置）'},...pluginPersonas.map(p=>({value:p.id,label:p.name+' · '+p.id}))];
      if(value&&value!=='默认人设'&&!pluginPersonas.some(p=>p.id===value))options.push({value,label:value+'（已不可用，请重新选择）'});
      const input=selectField(parent,label,options,value||'默认人设');readers.push({path,read:()=>input.value});return;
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
    const scope=pluginConfig.scopes?.[p.id];
    if(scope){
      const text=scope.default==='shared'?'此插件配置为所有核心共享。':'部分字段为所有核心共享，其余仅当前核心使用；保存后其他核心的对应字段也会更新。';
      body.append(node('p',text,'muted'));
    }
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
  const diagram=node('div'),promptHost=node('div'),plugins=node('div'),liveHost=node('div');
  box.append(diagram,promptHost,plugins,liveHost);
  let prompt='',generation='',lastActive='';
  async function draw(){
    const data=await api('/flow?latest=1&prompt='+prompt+'&plugins='+generation);
    if(!box.isConnected)return;
    const active=new Set(data.active.map(x=>x.stage));
    if(generation!==data.plugin_revision){
      diagram.replaceChildren();plugins.replaceChildren();
      drawDiagram(data,active);drawPlugins(data);
      generation=data.plugin_revision;
    }
    if(prompt!==data.prompt_revision){
      drawPrompt(data);
      prompt=data.prompt_revision;
    }
    const key=JSON.stringify(data.active);
    if(key!==lastActive){
      for(const item of diagram.querySelectorAll('.flow-stage'))item.classList.toggle('active',active.has(item.querySelector('small').textContent));
      liveHost.replaceChildren();drawActive(data);lastActive=key;
    }
  }
  function drawDiagram(data,active){
    const intro=card('当前运行流程');
    diagram.append(intro);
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
    layout.append(output);diagram.append(layout);
  }
  function drawPrompt(data){
    const openPromptNodes=new Set([...promptHost.querySelectorAll('details[data-prompt-key][open]')].map(n=>n.dataset.promptKey));
    const promptCard=card('主回复 Prompt 拼接结构','这是交给主回复模型的消息顺序与内容布局。无任务运行时也可查看；planner、识图和其他辅助任务不会替换此视图。');
    const assembly=node('ol');
    for(const block of data.reply_prompt_assembly||[]){const li=node('li');li.append(node('strong',block.label));const children=node('ul');for(const label of block.children)children.append(node('li',label));li.append(children);assembly.append(li);}promptCard.append(assembly);
    const packet=data.main_prompt;
    if(!packet){promptCard.append(node('p','尚无主回复请求。上方为核心拼接布局；发送消息后，下方会展示最近一次实际请求。','muted'));}
    else {
      promptCard.append(node('h3',packet.is_demo?'最近一次主回复演示请求（未连接真实模型）':'最近一次主回复请求'),node('p','回合 '+packet.turn_id+' · 按 messages 数组顺序排列；工具定义与 messages 并列。','muted'));
      function detail(key,label){const d=node('details');d.dataset.promptKey=key;d.open=openPromptNodes.has(key);d.append(node('summary',label));return d;}
      promptCard.append(node('p','估算输入 · 消息 '+packet.structure.message_tokens+' token · 工具 '+packet.structure.tool_tokens+' token','muted'));
      for(const message of packet.structure.messages){const d=detail('message-'+message.index,'messages['+message.index+'] · '+message.role+' · 约 '+(message.estimated_tokens??'未知')+' tokens');
        for(const part of message.parts){const block=node('div',undefined,'card');block.append(node('strong',part.label),node('p','内容区间 '+part.start+'–'+part.end+' · 约 '+part.estimated_tokens+' tokens','muted'),node('pre',part.text));d.append(block);}
        if(!message.parts.length)d.append(node('pre',JSON.stringify(message.message.content,null,2)));
        if(message.message.tool_calls)d.append(node('pre',JSON.stringify({tool_calls:message.message.tool_calls},null,2)));
        if(message.message.tool_call_id)d.append(node('p','tool_call_id: '+message.message.tool_call_id,'muted'));
        promptCard.append(d);
      }
      const tools=detail('tools','tools · '+packet.tools.length+' 个工具定义');tools.append(node('pre',JSON.stringify(packet.tools,null,2)));promptCard.append(tools);
      const raw=detail('wire','完整 messages、tools 与生成参数');raw.append(node('pre',JSON.stringify({messages:packet.messages,tools:packet.tools,...packet.params},null,2)));promptCard.append(raw);
    }
    promptHost.replaceChildren(promptCard);
  }
  function drawPlugins(data){
    const pluginList=card('已启用插件的挂载点');for(const p of data.plugins.filter(p=>p.state==='enabled')){const row=node('div',undefined,'flow-plugin-row');row.append(node('strong',p.name));row.append(node('span',p.attach.length?p.attach.map(a=>a.stage+'/'+a.op+'/'+a.phase).join(' · '):'能力插件（channel/tool/memory）','muted'));pluginList.append(row);}if(!data.plugins.some(p=>p.state==='enabled'))pluginList.append(node('p','当前没有启用的插件。','muted'));plugins.append(pluginList);
    const links=card('插件连接关系');
    const stageIndex={ingress:0,normalize:1,session:2,trigger:3,context:4,'prompt.compile':5,'llm.invoke':6,validate:7,delivery:8,send:9,commit:10};
    let linkCount=0;for(const p of data.plugins.filter(p=>p.state==='enabled'))for(const a of p.attach){const index=stageIndex[a.stage];const from=index===0?'输入':'S'+(index-1);const to=index===10?'S10':index===9?'输出':'S'+index;links.append(node('div',p.name+'：'+from+' → '+to+'（'+a.op+' / '+a.phase+'）','flow-link'));linkCount++;}
    if(!linkCount)links.append(node('p','当前没有启用插件挂载。','muted'));plugins.append(links);
  }
  function drawActive(data){
    if(data.active&&data.active.length){const live=card('实时');for(const a of data.active)live.append(node('p','回合 '+a.turn_id.slice(0,10)+' 正在执行 '+a.stage,'muted'));liveHost.append(live);}
  }
  async function tick(){
    try{await draw();}catch(e){if(box.isConnected)notice(e.message);}
    if(box.isConnected)state.flowTimer=setTimeout(tick,2000);
  }
  host.append(box);await tick();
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
  layout.append(list,detail);host.append(layout);const selected=state.trace?(traces.find(t=>t.turn_id===state.trace)||{turn_id:state.trace,outcome:'',created_at:0}):traces[0];state.trace=null;if(selected)await show(selected);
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
  for(const m of msgs){const b=node('div',m.content,'bubble '+m.role);for(const a of m.attachments||[]){const media=node(a.type==='image'?'img':'audio');media.src=apiMediaPath(a.id);media.style.maxWidth='100%';if(a.type==='audio')media.controls=true;b.append(media);}b.append(node('small',(m.role==='user'?'你':m.persona)+' · '+new Date(m.created_at*1000).toLocaleTimeString()+(m.receipt?' · '+m.receipt.status+(m.source==='proactive'?' · 主动':'')+(m.emotion?' · '+m.emotion:''):'')));host.append(b);}
  for(const item of pending){const b=pendingBubble(item);b.id='pending-'+item.id;host.append(b);}
  host.scrollTop=host.scrollHeight;
}
async function sendMessage(){
  if(state.conversations.find(c=>c.key===state.conversation)?.can_send===false){notice('请从原通道发送消息。');return;}
  const input=$('#message');
  if(!input||(!input.value.trim()&&!pendingMedia.length)||state.active.has(state.conversation)){updateChatControls();return;}
  const cid=state.conversation;const text=input.value;
  const item={id:Date.now().toString(36)+Math.random().toString(36).slice(2,6),turnId:null,conversation:cid,text,failed:false};
  state.optimistic.push(item);state.active.set(cid,'submitting');
  input.value='';state.draft='';appendPending(item);updateChatControls();
  try{
    const r=await api('/turns','POST',{conversation_key:cid,text,attachments:pendingMedia});pendingMedia.length=0;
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
window.addEventListener('hashchange',render);window.addEventListener('beforeunload',e=>{if(state.dirty){e.preventDefault();e.returnValue='';}});window.addEventListener('DOMContentLoaded',async()=>{if(window.__coreReady)await window.__coreReady;await render();});
renderNavigation();
const m2State={conversation:null,actor:'local'};
function checkField(parent,label,value){const l=node('label');const input=node('input');input.type='checkbox';input.className='key-clear';input.checked=!!value;l.append(input,document.createTextNode(label));parent.append(l);return input;}
function switchField(parent,label,value){const input=checkField(parent,label,value);input.className='plugin-switch';input.setAttribute('role','switch');input.parentElement.classList.add('switch-row');return input;}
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
  const managed=section==='memory'?['embedding','retrieval','match_threshold','total_top_k']:[];
  for(const key of managed)delete values[section][key];
  const c=card(title,'编辑此模块配置；保存后新回合生效，后台任务使用执行时的配置。');
  const editor=node('textarea');editor.className='config-json';editor.value=JSON.stringify(values[section],null,2);c.append(editor);
  c.append(button('保存'+title,async()=>{const next=(await api('/config')).values;const edited=JSON.parse(editor.value);
    for(const key of managed)edited[key]=next[section][key];
    next[section]=edited;await api('/config','PUT',next);notice('配置已保存。');},'primary'));host.append(c);
}
function downloadJSON(value,name){const a=node('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);}
// Four-layer memory management is defined in memory.js.
views.identity=async host=>{
  host.className='stack';const context=await m2Context(host,render);const current=await api('/identity?'+contextQuery());
  const c=card('身份解析','同一平台账号跨会话使用相同用户身份、档案和用户记忆。会话历史及会话记忆保持独立；跨平台通过下方账号绑定关联。');c.append(jsonBox(current));host.append(c);
  const links=card('账号绑定','由本机管理员确认两个平台账号属于同一个人。');
  const tenant=field(links,'租户','default');const channel=field(links,'通道','web');const user=field(links,'平台用户 ID','local');const person=field(links,'共享 person_id','');const verified=checkField(links,'我已核实账号归属',false);
  links.append(button('确认绑定',async()=>{if(!verified.checked)throw Error('请先确认已核实账号归属');await api('/account-links','POST',{tenant_id:tenant.value,channel:channel.value,user_id:user.value,person_id:person.value,confirmed:true});await render();}),jsonBox(await api('/account-links')));host.append(links);await settingsEditor(host,'identity','身份默认与覆盖配置');
};
views.relationships=async host=>{
  host.className='stack';const context=await m2Context(host,render);const current=await api('/relationships?'+contextQuery());const c=card('关系与当前心情','关系按身份模式归属；心情只属于当前会话。无信号时不生成情绪。');const inputs={};
  for(const[k,l]of [['affection','好感'],['trust','信任'],['familiarity','熟悉度']])inputs[k]=field(c,l+'（0–100）',current[k],'number');
  const mood=selectField(c,'心情',['','happy','excited','soft','concerned','sad','hurt','annoyed','angry','shy','thoughtful','surprised','tired','calm'],current.mood);const intensity=field(c,'强度',current.mood_intensity,'number');
  c.append(button('保存关系',async()=>{await api('/relationships','PUT',{...context,...Object.fromEntries(Object.entries(inputs).map(([k,v])=>[k,Number(v.value)])),mood:mood.value,mood_intensity:Number(intensity.value)});await render();},'primary'));host.append(c);await settingsEditor(host,'relationship','关系预设与下限');
};
async function ruleScoringPanel(host){
  host.classList.add('stack');
  const response=await api('/config');const settings=response.values.proactive;
  const schema=response.schema.properties.proactive.properties.rule_scoring;
  if(!schema)throw Error('请重启 V2 后再打开规则开口评分页面。');
  const readers={};const scoreCard=card('规则开口加减分','仅在主动回复的放行规则选择“规则评分”时生效。正数加分、负数扣分、0 表示此项不加减分；最终分数限制为 0～100。触发概率、名单、间隔和静默时段仍然有效。');
  const grid=node('div',undefined,'fields');
  const threshold=field(grid,'放行阈值（达到或超过即放行）',settings.rule_score_threshold,'number');threshold.min=0;threshold.max=100;threshold.step=1;
  for(const [key,definition] of Object.entries(schema.properties)){
    if(definition.type==='array')continue;
    const item=node('div');const input=field(item,definition.title,settings.rule_scoring[key],'number');input.min=definition.minimum;input.max=definition.maximum;input.step=1;
    item.append(node('p',definition.description,'muted'));grid.append(item);readers[key]=()=>Number(input.value);
  }
  scoreCard.append(grid);host.append(scoreCard);
  for(const [key,definition] of Object.entries(schema.properties)){
    if(definition.type!=='array')continue;
    const c=card(definition.title,definition.description);const area=node('textarea');area.rows=8;area.value=settings.rule_scoring[key].join('\n');area.setAttribute('aria-label',definition.title);c.append(area);host.append(c);
    readers[key]=()=>[...new Set(area.value.split(/\r?\n/).map(value=>value.trim()).filter(Boolean))];
  }
  host.addEventListener('input',()=>state.dirty=true);
  host.append(button('保存评分与词库',async()=>{const next=(await api('/config')).values;next.proactive.rule_score_threshold=Number(threshold.value);next.proactive.rule_scoring=Object.fromEntries(Object.entries(readers).map(([key,read])=>[key,read()]));await api('/config','PUT',next);state.dirty=false;notice('规则分值和词库已保存，新回合及下一次主动检查生效。');},'primary'));
};
views.proactive=async host=>{
  host.className='stack';
  const response=await api('/config');const values=response.values;const readers=[];
  const nav=node('div',undefined,'row');nav.setAttribute('role','tablist');nav.setAttribute('aria-label','主动回复设置');
  const panels={};const tabButtons={};
  const selected=state.proactiveTab||({rules:'rules',llmplanner:'planner'})[values.proactive.release_mode]||'general';
  for(const [key,title] of [['general','通用设置'],['rules','规则开口'],['planner','LLM planner']]){
    const panel=node('div',undefined,'stack proactive-panel');panel.id='proactive-'+key;panel.setAttribute('role','tabpanel');panels[key]=panel;
    const tab=button(title,()=>showTab(key));tab.setAttribute('role','tab');tab.setAttribute('aria-controls',panel.id);tab.id='proactive-tab-'+key;panel.setAttribute('aria-labelledby',tab.id);tabButtons[key]=tab;nav.append(tab);
  }
  function showTab(key){state.proactiveTab=key;for(const [name,panel] of Object.entries(panels)){panel.hidden=name!==key;tabButtons[name].classList.toggle('primary',name===key);tabButtons[name].setAttribute('aria-selected',String(name===key));}}
  host.append(nav,...Object.values(panels));showTab(selected);
  const general=panels.general;
  const ids=card('会话 ID 格式','统一填写“通道:类型:编号”，每行一个；黑名单优先。QQ 私聊填对方 QQ 号，QQ群填群号；Web 填实际会话编号。');
  ids.append(node('pre','QQ 私聊：napcatqq:private:123456789\nQQ 群聊：napcatqq:group:987654321\nWeb 会话：web:private:实际会话编号'));
  const conversations=await api('/conversations');
  for(const conv of conversations){const row=node('div',undefined,'row');const id=conv.policy_id||JSON.parse(conv.key)[1]+':'+JSON.parse(conv.key)[3];row.append(node('span',conv.title),node('code',id),button('复制 ID',async()=>{await navigator.clipboard.writeText(id);notice('已复制会话 ID。');}));ids.append(row);}general.append(ids);
  const c=card('核心主动回复','冷场、观察和会话接话各自设置名单；空白名单默认不放行。planner 默认使用辅助模型池，可改用主回复并要求多模态。');
  c.append(button('打开规则开口设置',()=>showTab('rules')),button('打开 LLM planner 设置',()=>showTab('planner')));
  function fields(parent,schema,settings,path=[],outputs=readers){
    for(const [key,definition] of Object.entries(schema.properties||{})){
      const value=settings[key], label=definition.title||key, childPath=[...path,key];
      if(definition.type==='object'){const group=node('fieldset');group.append(node('legend',label));fields(group,definition,value,childPath,outputs);parent.append(group);continue;}
      let input,read;
      if(definition.type==='boolean'){input=checkField(parent,label,value);input.className='plugin-switch';input.setAttribute('role','switch');input.parentElement.classList.add('switch-row');read=()=>input.checked;}
      else if(definition.enum){input=selectField(parent,label,definition.enum.map(v=>({value:v,label:({auxiliary:'辅助模型池',main:'主回复模型池',llmplanner:'LLM planner 判断',direct:'直接放行',rules:'规则评分'})[v]||v})),value);read=()=>input.value;}
      else if(definition.type==='array'){const l=node('label',label);input=node('textarea');input.value=value.join('\n');l.append(input);parent.append(l);read=()=>input.value.split(/\r?\n/).map(v=>v.trim()).filter(Boolean);}
      else {input=field(parent,label,value,['number','integer'].includes(definition.type)?'number':'text');if(definition.minimum!==undefined)input.min=definition.minimum;if(definition.maximum!==undefined)input.max=definition.maximum;if(definition.type==='number')input.step='any';read=()=>['number','integer'].includes(definition.type)?Number(input.value):input.value;}
      if(definition.description)parent.append(node('p',definition.description,'muted'));
      outputs.push({path:childPath,read});
    }
  }
  const form=node('div',undefined,'fields');fields(form,{properties:Object.fromEntries(Object.entries(response.schema.properties.proactive.properties).filter(([key])=>!key.startsWith('planner_')&&!['rule_scoring','rule_score_threshold'].includes(key)))},values.proactive);c.append(form);
  c.append(button('保存通用设置',async()=>{const next=(await api('/config')).values;const settings=structuredClone(next.proactive);for(const reader of readers){let parent=settings;for(const key of reader.path.slice(0,-1))parent=parent[key];parent[reader.path.at(-1)]=reader.read();}next.proactive=settings;await api('/config','PUT',next);notice('主动回复配置已保存，新回合和下一次调度检查生效。');},'primary'));general.append(c);
  await ruleScoringPanel(panels.rules);
  const modeNames={rules:'规则开口',llmplanner:'LLM planner',direct:'直接放行'};
  for(const [key,mode] of [['rules','rules'],['planner','llmplanner']]){
    const modeBox=card('当前放行模式',modeNames[values.proactive.release_mode]||values.proactive.release_mode);
    modeBox.querySelector('p').dataset.proactiveMode='true';
    modeBox.append(button('使用'+modeNames[mode]+'模式',async()=>{const next=(await api('/config')).values;next.proactive.release_mode=mode;await api('/config','PUT',next);notice('已选择'+modeNames[mode]+'。主动回复总开关、名单和触发条件继续生效。');host.querySelectorAll('[data-proactive-mode]').forEach(n=>n.textContent=modeNames[mode]);},'primary'));
    panels[key].prepend(modeBox);
  }
  const planner=card('LLM planner 设置','此界面只配置模型规划；规则加减分和词库位于“规则开口”页签。');
  const plannerReaders=[];const plannerFields=node('div',undefined,'fields');
  fields(plannerFields,{properties:Object.fromEntries(Object.entries(response.schema.properties.proactive.properties).filter(([key])=>key.startsWith('planner_')))},values.proactive,[],plannerReaders);
  planner.append(plannerFields,button('保存 planner 设置',async()=>{const next=(await api('/config')).values;for(const reader of plannerReaders)next.proactive[reader.path[0]]=reader.read();await api('/config','PUT',next);notice('planner 设置已保存，新判断生效。');},'primary'));panels.planner.append(planner);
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
  host.className='stack';
  host.append(button('刷新任务',render));
  for(const job of await api('/jobs')){
    const c=card(job.kind,job.state+' · 尝试 '+job.attempts+' · '+job.id);
    if(job.error)c.append(node('p',job.error,'muted'));
    const path='/jobs/'+encodeURIComponent(job.id);
    const details=node('details'), body=node('div');
    details.append(node('summary','任务追踪'),body);
    let loading=false,loaded=false;
    details.addEventListener('toggle',async()=>{
      if(!details.open||loading||loaded)return;
      loading=true;body.textContent='加载中…';
      try{
        body.replaceChildren(jsonBox(await api(path+'/trace')));
        loaded=true;
      }catch(e){body.textContent='追踪加载失败，请重新展开重试。';}
      finally{loading=false;}
    });
    c.append(details);
    if(job.state==='failed')c.append(button('重试',async()=>{await api(path+'/retry','POST');await render();}));
    host.append(c);
  }
  await settingsEditor(host,'aux','辅助模型路由');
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
