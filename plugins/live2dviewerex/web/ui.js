function resourceMeaningsValue(input){
  const empty=new Set((input.resourceNames||[]).flatMap(name=>[name+':',name+'：']));
  return input.value.split('\n').filter(line=>line.trim()&&!empty.has(line.trim())).join('\n');
}
function pluginModelOptions(response,value){
  const values=response.values;
  const providers=values.llm.providers;
  const planner=values.aux?.planner;
  const fallback=planner?'跟随核心 planner（'+planner+'）':'跟随核心默认模型路由';
  const options=[{value:'',label:fallback},...providers.map(p=>({value:p.id,label:p.id+' · '+p.model}))];
  if(value&&!providers.some(p=>p.id===value))options.push({value,label:value+'（已不可用）'});
  return options;
}
function selectField(parent,label,options,value){const l=node('label',label);const input=node('select');input.setAttribute('aria-label',label);for(const item of options){const o=node('option',typeof item==='string'?item:item.label);o.value=typeof item==='string'?item:item.value;input.append(o);}input.value=value;l.append(input);parent.append(l);return input;}
export async function mount(ctx){
 const {host,plugin,signal,onCleanup,node,button,notice}=ctx;
 const api=async(...args)=>{const result=await ctx.api(...args);if(signal.aborted)throw new DOMException("界面已卸载","AbortError");return result;};
 const timers=new Set();
 const setInterval=(fn,ms)=>{const id=globalThis.setInterval(()=>{if(!signal.aborted)fn();},ms);timers.add(id);return id;};
 const clearInterval=id=>{globalThis.clearInterval(id);timers.delete(id);};
 onCleanup(()=>{for(const id of timers)globalThis.clearInterval(id);});
 const body=host.parentElement;
 const hidden=[...body.children].filter(el=>el!==host&&(el.classList.contains('fields')||el.classList.contains('row')||el.classList.contains('plugin-save-status')));
 const displays=hidden.map(el=>el.style.display);
 for(const el of hidden)el.style.display='none';
 onCleanup(()=>{hidden.forEach((el,i)=>el.style.display=displays[i]);});
 const style=node('link');style.rel='stylesheet';style.href=ctx.assetURL('web/style.css');host.append(style);
 const pluginPersonas=await api('/personas');const pluginConfig=await api('/config');
 if(signal.aborted)return;
function field(parent,label,value,type='text'){const l=node('label',label);const input=node('input');input.type=type;input.value=value; l.append(input);parent.append(l);return input;}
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
      const l=node('label',label);const input=node('textarea');input.dataset.configKey=key;input.value=value??'';if(definition.maxLength)input.maxLength=definition.maxLength;l.append(input);parent.append(l);readers.push({path,read:()=>key==='resource_meanings'?resourceMeaningsValue(input):input.value});return;
    }
    if(type==='array'||type==='object'){
      const l=node('label',label+'（JSON）');const input=node('textarea');input.className='config-json';input.value=JSON.stringify(value??(type==='array'?[]:{}),null,2);l.append(input);parent.append(l);readers.push({path,read:()=>JSON.parse(input.value)});return;
    }
    const input=field(parent,label,value??'');input.dataset.configKey=key;if(definition.maxLength)input.maxLength=definition.maxLength;readers.push({path,read:()=>input.value});
  }
  function modelMappingEditor(box,inner,pluginId="live2dviewerex"){
    const layout=node('div',undefined,'l2d-editor-layout');const side=node('section',undefined,'l2d-model-resources');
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
    function options(input,names){input.replaceChildren();for(const name of names){const option=node('option',name);option.value=name;input.append(option);}}
    async function load(){const version=++generation;status.textContent='读取中…';try{const data=await request('catalog');if(version!==generation)return;syncMeanings(data);options(motion,Object.keys(data.motions));options(expression,Object.keys(data.expressions));all.textContent='动作：\n'+Object.keys(data.motions).join('\n')+'\n\n表情：\n'+Object.keys(data.expressions).join('\n');status.textContent=Object.keys(data.motions).length+' 个动作，'+Object.keys(data.expressions).length+' 个表情'+(data.entry_path?' · 经解包主入口转发；加载按钮会加载该主入口。':'');}catch(e){if(version===generation){options(motion,[]);options(expression,[]);all.textContent='';status.textContent=e.message;}}}
    side.prepend(node('strong','所选模型资源'));side.append(status,button('刷新模型列表',load));
    const testStatus=node('p','测试先检查气泡，确认目标槽位后再测试动画。','muted');testStatus.setAttribute('role','status');
    async function test(operation,extra={}){
      testStatus.textContent='正在发送测试…';
      try{const data=await request(operation,extra);testStatus.textContent='已传输到 '+data.endpoint+'，ExAPI id='+data.slot+'（EX 第 '+(data.slot+1)+' 槽）。这只表示传输完成，请观察 EX。';notice(testStatus.textContent);}
      catch(e){testStatus.textContent='测试失败：'+e.message;throw e;}
    }
    side.append(button('将所选 JSON 加载到 EX（替换当前槽位）',()=>test('load_model')),button('测试连接（显示文字气泡）',()=>test('test_connection')),testStatus);
    for(const [kind,input,label] of [['motion',motion,'测试所选动作'],['expression',expression,'测试所选表情']])side.append(button(label,async()=>{if(!input.value)throw Error('请先读取并选择资源');await test('test',{kind,name:input.value});}));
    side.append(listing,node('p','测试会立即控制 EX；请确保 EX 加载同一模型。','muted'));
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
        generated=result;generatedPath=path;preview.value=JSON.stringify(result,null,2);composeStatus.textContent='生成成功，请检查下方 JSON，再点击导入。';
      }catch(e){composeStatus.textContent='生成失败：'+e.message;throw e;}finally{generateButton.textContent='用 LLM 生成 JSON 预览';}
    });
    inner.append(node('strong','自然语言生成映射'),description,generateButton,composeStatus,preview,button('将预览导入当前方案',()=>{if(!generated||generatedPath!==modelPath.value)throw Error('请先为当前模型生成预览');mapping.value=JSON.stringify(generated,null,2);notice('已替换当前方案映射，保存设置并应用后生效。');}));
    const lpkPath=inner.querySelector('[data-config-key="lpk_path"]');
    const workshop=inner.querySelector('[data-config-key="workshop_config"]');
    let restorePackageModels=async()=>{};
    if(lpkPath&&workshop){
      const tools=node('div',undefined,'l2d-package-tools');tools.append(node('strong','从 LPK 导入角色'),node('p','填写本机 LPK 及配套 config.json 路径，解包后默认选择主入口；子模型自动生成转发动作。已有 JSON 模型可跳过。','muted'),lpkPath.parentElement,workshop.parentElement);
      const result=node('p','','muted');const choose=selectField(tools,'解包模型 / 服装',[],'');choose.disabled=true;
      let packageVersion=0;
      function showPackageModels(models,selectedPath){
        choose.replaceChildren();
        for(const item of models){const option=node('option',(item.entry?'主入口 · ':'')+item.file+' · '+item.motions+' 动作 / '+item.expressions+' 表情');option.value=item.path;choose.append(option);}
        if(selectedPath&&!models.some(item=>item.path===selectedPath)){
          const unavailable=node('option','当前模型已不可用：'+selectedPath);unavailable.value=selectedPath;unavailable.disabled=true;choose.prepend(unavailable);
        }
        choose.disabled=!models.length;choose.value=selectedPath;
      }
      restorePackageModels=async()=>{
        const version=++packageVersion;const path=modelPath.value;
        if(!path.trim()){choose.replaceChildren();choose.disabled=true;result.textContent='尚未选择解包模型。';return;}
        try{
          const data=await request('package_models');
          if(version!==packageVersion||modelPath.value!==path)return;
          if(!data.directory){choose.replaceChildren();choose.disabled=true;result.textContent='当前为普通 JSON 或未找到解包清单。';return;}
          showPackageModels(data.models,data.selected_path);
          result.textContent='已从本地解包清单恢复 '+data.models.length+' 个模型：'+data.directory;
          if(data.unavailable?.length)result.textContent+='；有 '+data.unavailable.length+' 个模型文件缺失，请检查解包目录。';
        }catch(e){if(version===packageVersion){choose.replaceChildren();choose.disabled=true;result.textContent='恢复解包列表失败：'+e.message;}}
      };
      choose.addEventListener('change',()=>{modelPath.value=choose.value;generated=null;preview.value='';load();});
      const unpackButton=button('解包并读取动作',async()=>{
        ++packageVersion;unpackButton.disabled=true;result.textContent='正在解包，请稍候…';
        try{
          const data=await request('unpack',{lpk_path:lpkPath.value,workshop_config:workshop.value});
          showPackageModels(data.models,data.model_path);modelPath.value=data.model_path;generated=null;preview.value='';
          result.textContent='已解包 '+data.files+' 个资源，输出：'+data.directory+'。请点击右侧加载按钮让 EX 使用新主入口；原映射保留，请按新名称调整并保存应用。';
          const warnings=(data.forwarding||[]).flatMap(item=>item.warnings||[]);if(warnings.length)result.textContent+=' 警告：'+warnings.join('；');
          await load();
        }catch(e){result.textContent='解包失败：'+e.message;throw e;}finally{unpackButton.disabled=false;}
      });
      tools.append(unpackButton,result);inner.prepend(tools);
    }
    modelPath.addEventListener('change',()=>{generated=null;preview.value='';restorePackageModels();load();});
    layout.append(inner,side);box.append(layout);
    restorePackageModels();load();
  }
  function profileEditor(parent,definition,values,readers,prefix,key){
    const selectorKey=definition['x-profile-selector'];
    const legacyKeys=definition['x-legacy-fields']||[];
    const path=k=>prefix?prefix+'.'+k:k;
    const group=node('fieldset');if(definition['x-model-editor'])group.className='l2d-profile-group';group.append(node('legend',definition.title||key));
    group.append(node('p','新增或修改配置后，选择当前使用的配置，再点击“保存设置并应用”。','muted'));
    const rows=[];const list=node('div',undefined,'stack');
    const selected=selectField(group,'当前使用的配置',[],values[selectorKey]||'');
    function refresh(){
      const previous=selected.value;selected.replaceChildren();
      for(const row of rows){const option=node('option',row.name.value||'未命名配置');option.value=row.id;selected.append(option);}
      if(rows.some(r=>r.id===previous))selected.value=previous;
    }
    let serial=0;
    function add(name,config){
      const row={id:String(++serial),readers:[]};
      const box=node('fieldset');if(definition['x-model-editor'])box.className='l2d-profile-row';row.name=field(box,'配置名称',name);row.name.maxLength=100;
      row.name.addEventListener('input',refresh);
      const inner=node('div',undefined,definition['x-model-editor']?'l2d-mapping-fields':'fields');
      for(const [k,def] of Object.entries(definition.additionalProperties.properties))schemaField(inner,k,def,config[k]??def.default??'',k,row.readers);
      if(definition['x-model-editor'])modelMappingEditor(box,inner);else box.append(inner);box.append(button('删除配置',()=>{const index=rows.indexOf(row);rows.splice(index,1);box.remove();refresh();},'danger'));
      rows.push(row);list.append(box);refresh();return row;
    }
    const profiles=values[key]??(legacyKeys.some(k=>Object.hasOwn(values,k))?{}:(definition.default||{}));
    for(const [name,config] of Object.entries(profiles)){const row=add(name,config);if(name===values[selectorKey])selected.value=row.id;}
    // Older installations become a normal editable configuration on first save.
    if(!rows.length){const config=Object.fromEntries(legacyKeys.map(k=>[k,values[k]]));add('默认配置',config);}
    group.append(list,button('新增配置',()=>{const row=add('新配置 '+(serial+1),{});selected.value=row.id;}));parent.append(group);
    function collect(){
      const entries=[];const names=new Set();
      for(const row of rows){const name=row.name.value.trim();if(!name)throw new Error('请填写配置名称');if(names.has(name))throw new Error('配置名称不能重复：'+name);names.add(name);entries.push([name,readValues(row.readers)]);}
      if(!rows.length)throw new Error('请至少保留一条配置');return Object.fromEntries(entries);
    }
    readers.push({path:path(key),read:collect});
    readers.push({path:path(selectorKey),read:()=>{collect();return rows.find(r=>r.id===selected.value)?.name.value.trim()||rows[0].name.value.trim();}});
    for(const k of legacyKeys)readers.push({path:path(k),read:()=>values[k]??definition.additionalProperties.properties[k].default});
  }
  function schemaFields(parent,schema,values,readers,prefix=''){
    const properties=schema&&schema.properties?schema.properties:{};
    const hidden=new Set();
    for(const [key,definition] of Object.entries(properties))if(definition['x-profile-selector']){
      profileEditor(parent,definition,values,readers,prefix,key);
      hidden.add(key);hidden.add(definition['x-profile-selector']);for(const k of definition['x-legacy-fields']||[])hidden.add(k);
    }
    for(const [key,definition] of Object.entries(properties)){
      if(hidden.has(key))continue;
      const path=prefix?prefix+'.'+key:key;
      if(definition.type==='object'&&definition.properties){const group=node('fieldset');if(definition['x-model-editor'])group.className='l2d-profile-group';group.append(node('legend',definition.title||key));const inner=node('div',undefined,'fields');schemaFields(inner,definition,values?.[key]??{},readers,path);group.append(inner);parent.append(group);}
      else schemaField(parent,key,definition,values?.[key]??definition.default??'',path,readers);
    }
  }
  function readValues(readers){const result={};for(const item of readers){const parts=item.path.split('.');let target=result;for(const part of parts.slice(0,-1))target=target[part]=target[part]||{};target[parts[parts.length-1]]=item.read();}return result;}

 const readers=[];const fields=node('div',undefined,'fields');
 schemaFields(fields,plugin.config_schema,plugin.config||{},readers);host.append(fields);
 const status=node('p','','plugin-save-status');status.setAttribute('role','status');
 let enabled=plugin.state==='enabled';
 async function save(next){
   status.textContent='正在保存并应用配置…';saveButton.disabled=toggle.disabled=true;
   try{const config=readValues(readers);await api('/plugins','PUT',{id:plugin.id,enabled:next,config});if(signal.aborted)return;enabled=next;status.textContent='设置已保存并应用。';toggle.textContent=enabled?'停用':'启用';}
   catch(e){if(!signal.aborted)status.textContent='保存失败：'+e.message;throw e;}
   finally{saveButton.disabled=toggle.disabled=false;}
 }
 const saveButton=button('保存设置并应用',()=>save(enabled),'primary');
 const toggle=button(enabled?'停用':'启用',()=>save(!enabled));
 const actions=node('div',undefined,'row');actions.append(saveButton,toggle);host.append(actions,status);
}
