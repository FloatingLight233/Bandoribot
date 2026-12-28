export async function mount(ctx) {
  const {host, plugin, signal, onCleanup, node, button, notice, state} = ctx;
  const api = async (...args) => {
    if(signal.aborted)throw new DOMException('界面已卸载','AbortError');
    const value=await ctx.api(...args);
    if(signal.aborted)throw new DOMException('界面已卸载','AbortError');
    return value;
  };
  const body=host.parentElement;
  const hidden=[...body.children].filter(el=>el!==host&&(el.classList.contains('fields')||el.classList.contains('row')||el.classList.contains('plugin-save-status')));
  const originalVisibility=hidden.map(el=>({el,hidden:el.hidden,marker:el.dataset.luvpetSuppressed}));
  for(const el of hidden){el.hidden=true;el.dataset.luvpetSuppressed='true';}
  onCleanup(()=>{for(const item of originalVisibility){
    item.el.hidden=item.hidden;
    if(item.marker===undefined)delete item.el.dataset.luvpetSuppressed;
    else item.el.dataset.luvpetSuppressed=item.marker;
  }});
  const style=node('link');style.rel='stylesheet';style.href=ctx.assetURL('web/style.css');host.append(style);
  const pluginConfig=await api('/config');
  function field(parent,label,value,type='text'){const l=node('label',label);const input=node('input');input.type=type;input.value=value;l.append(input);parent.append(l);return input;}
function resourceMeaningsValue(input){
  const empty=new Set((input.resourceNames||[]).flatMap(name=>[name+':',name+'：']));
  return input.value.split('\n').filter(line=>line.trim()&&!empty.has(line.trim())).join('\n');
}
function pluginModelOptions(response,value){
  const values=response.values;
  const providers=values.llm.providers.filter(p=>(p.roles||[]).includes('auxiliary'));
  const fallback='跟随核心辅助模型路由';
  const options=[{value:'',label:fallback},...providers.map(p=>({value:p.id,label:p.id+' · '+p.model}))];
  if(value&&!providers.some(p=>p.id===value))options.push({value,label:value+'（已不可用）'});
  return options;
}
function selectField(parent,label,options,value){const l=node('label',label);const input=node('select');input.setAttribute('aria-label',label);for(const item of options){const o=node('option',typeof item==='string'?item:item.label);o.value=typeof item==='string'?item:item.value;input.append(o);}input.value=value;l.append(input);parent.append(l);return input;}
  function schemaField(parent,key,definition,value,path,readers){
    const label=definition.title||key;const type=definition.type;
    if(definition['x-options-source']==='models'){
      const options=pluginModelOptions(pluginConfig,value);
      if(definition['x-model-default-label'])options[0].label=definition['x-model-default-label'];
      const input=selectField(parent,label,options,value||'');readers.push({path,read:()=>input.value});return;
    }
    if(type==='boolean'){const l=node('label',undefined,'switch-row');const input=node('input');input.type='checkbox';input.className='plugin-switch';input.setAttribute('role','switch');input.checked=!!value;l.append(input,node('span',label));parent.append(l);readers.push({path,read:()=>input.checked});return;}
    if(type==='integer'||type==='number'){const input=field(parent,label,value,'number');if(definition.minimum!==undefined)input.min=definition.minimum;if(definition.maximum!==undefined)input.max=definition.maximum;input.step=type==='integer'?'1':'any';readers.push({path,read:()=>type==='integer'?parseInt(input.value,10):Number(input.value)});return;}
    if(definition.enum){const input=selectField(parent,label,definition.enum,value);readers.push({path,read:()=>input.value});return;}
    if(type==='string'&&((definition.maxLength||0)>200||['addition','reply','prompt','description','content'].includes(key))){
      const l=node('label',label);const input=node('textarea');input.dataset.configKey=key;input.value=value??'';if(definition.maxLength)input.maxLength=definition.maxLength;l.append(input);parent.append(l);readers.push({path,read:()=>key==='resource_meanings'?resourceMeaningsValue(input):input.value});return;
    }
    if(type==='array'||type==='object'){
      const l=node('label',label+'（JSON）');const input=node('textarea');input.className='config-json';input.value=JSON.stringify(value??(type==='array'?[]:{}),null,2);l.append(input);parent.append(l);readers.push({path,read:()=>JSON.parse(input.value)});return;
    }
    const input=field(parent,label,value??'');input.dataset.configKey=key;if(definition.maxLength)input.maxLength=definition.maxLength;readers.push({path,read:()=>input.value});
  }
  function modelMappingEditor(box,inner,pluginId){
    const layout=node('div',undefined,'luvpet-l2d-editor-layout');const side=node('section',undefined,'luvpet-l2d-model-resources');
    const modelPath=inner.querySelector('[data-config-key="model_path"]');const mapping=inner.querySelector('textarea.config-json');const meanings=inner.querySelector('[data-config-key="resource_meanings"]');
    const status=node('p','读取模型后可选择资源测试。','muted');
    const motion=selectField(side,'模型动作',[],''),expression=selectField(side,'模型表情',[],'');
    const listing=node('details');listing.append(node('summary','展开完整动作、表情列表'));const all=node('pre');listing.append(all);
    let generation=0;
    const request=(operation,extra={})=>api('/plugins/'+pluginId+'/editor','POST',{operation,model_path:modelPath.value,...extra});
    function syncMeanings(data){
      if(!meanings)return;
      const lines=meanings.value.split('\n');const names=[...new Set([...Object.keys(data.motions),...Object.keys(data.expressions)])];meanings.resourceNames=names;
      for(const name of names){if(!lines.some(line=>line.startsWith(name+':')||line.startsWith(name+'：')))lines.push(name+':');}
      meanings.value=lines.filter(line=>line.trim()).join('\n');
    }
    function options(input,names){const empty=node("option","无");empty.value="";input.replaceChildren(empty);for(const name of names){const option=node('option',name);option.value=name;input.append(option);}}
    async function load(){const version=++generation;status.textContent='读取中…';try{const data=await request('catalog');if(version!==generation)return;syncMeanings(data);options(motion,Object.keys(data.motions));options(expression,Object.keys(data.expressions));all.textContent='动作：\n'+Object.keys(data.motions).join('\n')+'\n\n表情：\n'+Object.keys(data.expressions).join('\n');status.textContent=Object.keys(data.motions).length+' 个动作，'+Object.keys(data.expressions).length+' 个表情';}catch(e){if(version===generation){options(motion,[]);options(expression,[]);all.textContent='';status.textContent=e.message;}}}
    side.prepend(node('strong','所选模型资源'));side.append(status,button('刷新模型列表',load));
    const image=node('img');
    image.alt='衣装预览';
    image.hidden=true;
    image.style.maxWidth='100%';
    const previewSticker=async format=>{
      status.textContent='正在后台渲染…';
      try{
        const read=key=>readers.find(item=>item.path===key).read();
        const framing=read('framing'),size=read(format.toLowerCase()+'_size');
        const limit=format==='GIF'?768:1536;
        if(!Number.isInteger(size)||size<128||size>limit)throw Error(format+' 长边像素须为 128–'+limit+' 的整数');
        const timing={};
        if(format==='GIF'){
          for(const key of ['gif_mode','gif_fps','gif_compression','gif_default_duration','gif_fixed_duration','gif_max_duration'])
            timing[key]=read(key);
        }
        const result=await request('preview',{motion:motion.value,expression:expression.value,format,framing,size,...timing});
        image.src=result.url;image.hidden=false;
        const details=[framing,format+' 长边 '+size+' px'];
        if(format==='GIF')details.push(timing.gif_fps+' FPS',timing.gif_compression);
        if(result.bytes)details.push(result.bytes>=1048576?(result.bytes/1048576).toFixed(2)+' MiB':(result.bytes/1024).toFixed(1)+' KiB');
        status.textContent=[...details,result.cached?'已复用缓存':'已生成并保存'].join(' · ');
      }catch(e){status.textContent=e.message;throw e;}
    };
    side.append(button('截图 PNG',()=>previewSticker('PNG')),button('录制 GIF',()=>previewSticker('GIF')),image,listing);
    const description=node('textarea');description.placeholder='例如：高兴时从微笑和大笑中随机选，难过时哭泣。';description.maxLength=8000;
    const preview=node('textarea');preview.className='config-json';preview.readOnly=true;preview.setAttribute('aria-label','LLM 映射预览');
    let generated=null,generatedPath='';
    const composeStatus=node('p','使用核心 LLM；生成时会附带当前映射及动作含义，成功后可导入预览。','muted');composeStatus.setAttribute('role','status');
    const generateButton=button('用 LLM 生成 JSON 预览',async()=>{
      generated=null;preview.value='';const path=modelPath.value;const semantics=meanings?resourceMeaningsValue(meanings):'';
      composeStatus.textContent='正在请求 LLM，请稍候（最长 120 秒）…';generateButton.textContent='LLM 正在生成…';
      try{
        if(!description.value.trim())throw Error('请先填写自然语言匹配描述。');
        let mappings;try{mappings=JSON.parse(mapping.value);}catch(e){throw Error('当前映射 JSON 格式无效，请先修正。');}
        const result=await request('compose',{description:description.value,mappings,resource_meanings:semantics});
        if(modelPath.value!==path||(meanings?resourceMeaningsValue(meanings):'')!==semantics)throw Error('模型或含义已改变，请重新生成');
        generated=result.mappings||result;generatedPath=path;preview.value=JSON.stringify(generated,null,2);composeStatus.textContent='生成成功，请检查下方 JSON，再点击导入。';
      }catch(e){composeStatus.textContent='生成失败：'+e.message;throw e;}finally{generateButton.textContent='用 LLM 生成 JSON 预览';}
    });
    inner.append(node('strong','自然语言生成映射'),description,generateButton,composeStatus,preview,button('将预览导入当前方案',()=>{if(!generated||generatedPath!==modelPath.value)throw Error('请先为当前模型生成预览');mapping.value=JSON.stringify(generated,null,2);notice('已替换当前方案映射，保存设置并应用后生效。');}));
    modelPath.addEventListener('change',()=>{generated=null;preview.value='';load();});
    layout.append(inner,side);box.append(layout);
    if(modelPath.value)load();
  }
  function luvpetEditor(parent,personal,schema,values,readers,prefix){
    const rows=[];const group=node('div',undefined,'stack luvpet-config-editor');
    group.append(node('strong','人设与衣装库'),node('p','配置名称请填写人设显示名。预览使用已保存的运行库设置。','muted'));
    const selected=selectField(personal,'回退人设（关闭跟随时直接使用）',[],values.active_profile||'');
    function refresh(){
      const previous=selected.value;selected.replaceChildren();
      for(const row of rows){const o=node('option',row.name.value);o.value=row.id;selected.append(o);}
      selected.value=rows.some(r=>r.id===previous)?previous:(rows[0]?.id||'');
    }
    const sources=node('div',undefined,'stack');
    const importStatus=node('p','','muted');
    function appendProfiles(entries){
      const used=new Set(rows.map(row=>row.name.value.trim()));
      const added=[];
      for(const [name,profile] of entries){
        const base=name.trim()||'LuvPet';
        let title=base;
        if(used.has(title)){
          title=base+'（LuvPet）';
          for(let i=2;used.has(title);i++)title=base+'（LuvPet '+i+'）';
        }
        used.add(title);
        add(title,profile);
        added.push(title);
      }
      state.dirty=true;
      importStatus.textContent='已新增 '+added.join('、')+'。保存设置并应用后生效。';
    }
    group.append(button('从 LuvPet 导入配置',async()=>{
      sources.replaceChildren();
      importStatus.textContent='正在读取已保存的 LuvPet 配置…';
      try{
        const plugins=await api('/plugins');
        const source=plugins.find(item=>item.id==='luvpet');
        const entries=Object.entries(source?.config?.profiles||{});
        if(!entries.length){
          importStatus.textContent='没有可导入的配置，请先在 LuvPet 插件中保存人设和衣装。';
          return;
        }
        importStatus.textContent='每次导入均新增独立配置，同名自动改名。模型文件与 LuvPet 共用。';
        if(entries.length>1)sources.append(button('全部新增（'+entries.length+'）',()=>appendProfiles(entries)));
        for(const [name,profile] of entries){
          const count=Object.keys(profile.costumes||{}).length;
          sources.append(button('新增「'+name+'」 · '+count+' 件衣装',()=>appendProfiles([[name,profile]])));
        }
      }catch(error){
        importStatus.textContent='读取 LuvPet 配置失败：'+error.message;
        throw error;
      }
    }),importStatus,sources);
    function add(name,config){
      const row={id:String(rows.length+1)+Math.random(),costumes:[]};const box=node('details',undefined,'card');const summary=node('summary',name);box.append(summary);row.name=field(box,'配置名称',name);row.name.addEventListener('input',()=>{summary.textContent=row.name.value;refresh();});
      const mode=selectField(box,'衣装模式',['随机','固定'],config.mode||'随机');
      const outfit=selectField(box,'固定衣装',[],'');
      function refreshOutfits(){
        const previous=outfit.value||config.active_costume;
        const available=row.costumes.filter(c=>c.enabled());
        outfit.replaceChildren();
        for(const c of available){
          const option=node('option',c.id+' · '+c.name);
          option.value=c.id;
          outfit.append(option);
        }
        outfit.value=available.some(c=>c.id===previous)?previous:(available[0]?.id||'');
        outfit.disabled=!available.length;
        outfit.parentElement.hidden=mode.value!=='固定';
      }
      mode.addEventListener('change',refreshOutfits);
      const imports=node('details');imports.append(node('summary','导入界面'));const source=field(imports,'LPK / WPK / 模型 JSON 本机路径',config.source_path||'');const workshop=field(imports,'LPK 配套 config.json（可选）',config.workshop_config||'');box.append(imports);
      const categorized=node('details');categorized.append(node('summary','按服装分类'));const list=node('div');categorized.append(list);box.append(categorized);
      function show(costumes){list.replaceChildren();row.costumes=[];for(const[id,c]of Object.entries(costumes)){
        const panel=node('details');panel.append(node('summary',c.name||'服装 '+id));const inner=node('div',undefined,'luvpet-l2d-mapping-fields');const cr=[];
        const defs=schema.properties.profiles.additionalProperties.properties.costumes.additionalProperties.properties;
        for(const k of ['enabled','model_path','mappings','resource_meanings'])schemaField(inner,k,defs[k],c[k]??defs[k].default??'',k,cr);
        const enabled=cr.find(item=>item.path==='enabled').read;
        inner.addEventListener('change',refreshOutfits);
        modelMappingEditor(panel,inner,'l2d_stickers');list.append(panel);row.costumes.push({id,enabled,name:c.name||'服装 '+id,read:()=>({...readValues(cr),name:c.name||'服装 '+id})});
      }refreshOutfits();}
      imports.append(button('解析并分类',async()=>{const result=await api('/plugins/l2d_stickers/editor','POST',{operation:'parse',source_path:source.value,workshop_config:workshop.value});if(row.removed||signal.aborted)return;const previous=Object.fromEntries(row.costumes.map(c=>[c.id,c.read()]));for(const[id,c]of Object.entries(result.costumes)){if(previous[id]?.name===c.name){c.enabled=previous[id].enabled;c.mappings=previous[id].mappings;c.resource_meanings=previous[id].resource_meanings;}}show(result.costumes);notice('解析完成：'+result.directory+'；请选择配置和服装，保存设置并应用。');}));
      box.append(button('删除配置',()=>{
        const index=rows.indexOf(row);
        if(index<0)return;
        row.removed=true;rows.splice(index,1);box.remove();refresh();
        state.dirty=true;
        notice('已删除配置「'+row.name.value+'」，点击保存设置并应用后生效；本地模型文件保留。');
      },'danger'));
      row.read=()=>({mode:mode.value,active_costume:outfit.value,source_path:source.value,workshop_config:workshop.value,costumes:Object.fromEntries(row.costumes.map(c=>[c.id,c.read()]))});rows.push(row);group.append(box);show(config.costumes||{});refresh();return row;
    }
    for(const[name,c]of Object.entries(values.profiles||{})){const row=add(name,c);if(name===values.active_profile)selected.value=row.id;}
    if(!rows.length)add('默认配置',{});
    group.append(node('p','固定编号不可用时，选择同一人设的首件可用衣装；无人设匹配或没有可用衣装时使用回退人设。','muted'));
    group.append(button('新增配置',()=>{const row=add('新配置 '+(rows.length+1),{});selected.value=row.id;}));parent.append(group);
    function collect(){const result=Object.create(null);for(const row of rows){const name=row.name.value.trim();if(!name||Object.hasOwn(result,name))throw Error('配置名称不能为空或重复');result[name]=row.read();}return result;}
    const path=k=>prefix?prefix+'.'+k:k;
    readers.push({path:path('profiles'),read:collect},{path:path('active_profile'),read:()=>rows.find(r=>r.id===selected.value)?.name.value.trim()||''});
  }
  function readValues(readers){const result={};for(const item of readers){const parts=item.path.split('.');let target=result;for(const part of parts.slice(0,-1))target=target[part]=target[part]||{};target[parts[parts.length-1]]=item.read();}return result;}

  const readers=[],schema=plugin.config_schema,values={...plugin.config};
  if(values.gif_fps==null&&values.gif_frames)values.gif_fps=Math.round(values.gif_frames/2);
  function section(title,hint){
    const box=node('fieldset',undefined,'stack l2d-section'),fields=node('div',undefined,'fields');
    box.append(node('legend',title),node('p',hint,'muted'),fields);host.append(box);
    return fields;
  }
  const personal=section('私有设置','仅对当前核心生效。输出通道和对应白名单须同时匹配。支持换行、逗号或空格分隔。空为禁用，* 全部，! 排除优先。通道如 *, !napcatqq，会话如 web:xxx, napcatqq:group:123。');
  const shared=section('公共设置','所有核心共用以下输出参数、模型和衣装配置。');
  const runtime=node('section',undefined,'stack luvpet-config-editor');
  const runtimeStatus=node('p','正在读取运行环境…'),components=node('small','','muted');
  const progress=node('progress');
  progress.max=100;
  progress.style.width='100%';
  progress.setAttribute('aria-label','运行环境准备进度');
  runtimeStatus.setAttribute('role','status');
  const retry=button('重新检测',()=>refreshEnvironment(true));
  runtime.append(node('strong','运行环境'),runtimeStatus,progress,components,retry);
  shared.append(runtime);
  let timer=null,busy=false;
  function stopPolling(){
    if(timer!==null)globalThis.clearInterval(timer);
    timer=null;
  }
  onCleanup(stopPolling);
  async function refreshEnvironment(check=false){
    if(busy||signal.aborted)return;
    busy=true;
    try{
      const operation=check?'check_environment':'environment';
      const info=await api('/plugins/l2d_stickers/editor','POST',{operation});
      const running=info.phase==='running';
      progress.hidden=!running;
      progress.value=info.progress||0;
      runtimeStatus.textContent=info.message+(running?' · 阶段进度 '+progress.value+'%':'');
      components.textContent=['Pillow','Playwright','Chromium'].map(name=>name+' '+(info[name.toLowerCase()]||'待检测')).join('  ·  ');
      retry.disabled=running;
      retry.textContent=info.enabled?'重新检测并补装缺失组件':'重新检测';
      if(running&&timer===null)timer=globalThis.setInterval(()=>refreshEnvironment(),1500);
      if(!running)stopPolling();
    }catch(error){
      stopPolling();
      retry.disabled=false;
      runtimeStatus.textContent='无法读取运行环境：'+error.message;
    }finally{busy=false;}
  }
  refreshEnvironment();
  for(const [key,definition] of Object.entries(schema.properties)){
    if(['profiles','active_profile','gif_frames'].includes(key))continue;
    const value=values[key]??definition.default??'';
    if(definition['x-line-separated']){
      const label=node('label',definition.title),input=node('textarea');
      input.rows=5;input.dataset.configKey=key;
      input.value=Array.isArray(value)?value.join('\n'):value;
      label.append(input);personal.append(label);
      readers.push({path:key,read:()=>key==='channels'
        ?[...new Set(input.value.split(/[,，\s]+/).filter(Boolean))]:input.value});
      continue;
    }
    const parent=['follow','willingness'].includes(key)?personal:shared;
    schemaField(parent,key,definition,value,key,readers);
  }
  luvpetEditor(shared,personal,schema,values,readers,'');
  const status=node('p','','plugin-save-status');status.setAttribute('role','status');
  let enabled=plugin.state==='enabled';
  async function save(next){
    status.textContent='正在保存并应用配置…';saveButton.disabled=toggle.disabled=true;
    try{await api('/plugins','PUT',{id:plugin.id,enabled:next,config:readValues(readers)});if(signal.aborted)return;enabled=next;status.textContent='设置已保存并应用。';toggle.textContent=enabled?'停用':'启用';state.dirty=false;}
    catch(e){if(!signal.aborted)status.textContent='保存失败：'+e.message;throw e;}
    finally{saveButton.disabled=toggle.disabled=false;refreshEnvironment();}
  }
  const saveButton=button('保存设置并应用',()=>save(enabled),'primary');
  const toggle=button(enabled?'停用':'启用',()=>save(!enabled));
  const actions=node('div',undefined,'row');actions.append(saveButton,toggle);host.append(actions,status);
}
