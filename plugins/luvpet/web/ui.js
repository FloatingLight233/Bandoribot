export async function mount(ctx) {
  const {host, plugin, signal, onCleanup, node, button, notice, state} = ctx;
  const api = async (...args) => {
    if(signal.aborted)throw new DOMException('界面已卸载','AbortError');
    const value=await ctx.api(...args);
    if(signal.aborted)throw new DOMException('界面已卸载','AbortError');
    return value;
  };
  const timers=new Set();
  const setInterval=(fn,ms)=>{const id=globalThis.setInterval(()=>{if(!signal.aborted)fn();},ms);timers.add(id);return id;};
  const clearInterval=id=>{globalThis.clearInterval(id);timers.delete(id);};
  onCleanup(()=>{for(const id of timers)globalThis.clearInterval(id);});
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
  const pluginPersonas=[];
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
  function modelMappingEditor(box,inner,pluginId="luvpet"){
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
    function options(input,names){input.replaceChildren();for(const name of names){const option=node('option',name);option.value=name;input.append(option);}}
    async function load(){const version=++generation;status.textContent='读取中…';try{const data=await request('catalog');if(version!==generation)return;syncMeanings(data);options(motion,Object.keys(data.motions));options(expression,Object.keys(data.expressions));all.textContent='动作：\n'+Object.keys(data.motions).join('\n')+'\n\n表情：\n'+Object.keys(data.expressions).join('\n');status.textContent=Object.keys(data.motions).length+' 个动作，'+Object.keys(data.expressions).length+' 个表情'+(data.entry_path?' · 经解包主入口转发；加载按钮会加载该主入口。':'');}catch(e){if(version===generation){options(motion,[]);options(expression,[]);all.textContent='';status.textContent=e.message;}}}
    side.prepend(node('strong','所选模型资源'));side.append(status,button('刷新模型列表',load));
    const testStatus=node('p','测试先检查气泡，确认目标槽位后再测试动画。','muted');testStatus.setAttribute('role','status');
    async function test(operation,extra={}){
      testStatus.textContent='正在发送测试…';
      try{const data=await request(operation,extra);testStatus.textContent='已传输到 '+data.endpoint+'，ExAPI id='+data.slot+'（模型第 '+(data.slot+1)+' 槽）。这只表示传输完成，请观察 LuvPet。';notice(testStatus.textContent);}
      catch(e){testStatus.textContent='测试失败：'+e.message;throw e;}
    }
    side.append(button('将所选 JSON 加载到 LuvPet（替换当前槽位）',()=>test('load_model')),button('测试连接（显示文字气泡）',()=>test('test_connection')),testStatus);
    for(const [kind,input,label] of [['motion',motion,'测试所选动作'],['expression',expression,'测试所选表情']])side.append(button(label,async()=>{if(!input.value)throw Error('请先读取并选择资源');await test('test',{kind,name:input.value});}));
    if(pluginId==='luvpet'){
      const speech=node('details');speech.append(node('summary','测试说话（文字＋音频）'));
      const speechText=field(speech,'测试文字','你好，这是 BandoriBotV2 说话测试。');speechText.maxLength=4000;
      const audioPath=field(speech,'本机音频绝对路径（WAV / MP3 / OGG）','');audioPath.placeholder='例如 G:\\Audio\\test.wav';
      speech.append(node('p','发送已有音频，最大 8 MiB，使用当前槽位和音量。不会切换模型。','muted'),button('发送音频测试说话',async()=>{
        if(!audioPath.value.trim())throw Error('请填写本机音频路径');
        await test('test_speech',{text:speechText.value,audio_path:audioPath.value.trim()});
      }));side.append(speech);
    }
    side.append(listing,node('p','测试会立即控制 LuvPet；请确保已手动加载匹配模型。','muted'));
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
    if(pluginId==='luvpet')for(const item of side.querySelectorAll('button,p'))item.textContent=item.textContent.replaceAll('EX','LuvPet');
    load();
  }
  function luvpetEditor(parent,schema,values,readers,prefix){
    const rows=[];const group=node('div',undefined,'stack luvpet-config-editor');
    const selected=selectField(group,'当前使用的配置',[],values.active_profile||'');
    const outfit=selectField(group,'当前使用的服装',[],values.active_costume||'');
    function refresh(){
      const previous=selected.value;selected.replaceChildren();
      for(const row of rows){const o=node('option',row.name.value);o.value=row.id;selected.append(o);}
      selected.value=rows.some(r=>r.id===previous)?previous:(rows[0]?.id||'');
      outfits();
    }
    function outfits(){const previous=outfit.value;outfit.replaceChildren();const row=rows.find(r=>r.id===selected.value);for(const c of row?.costumes||[]){const o=node('option',c.name);o.value=c.id;outfit.append(o);}outfit.value=[...outfit.options].some(o=>o.value===previous)?previous:(row?.costumes[0]?.id||'');}
    selected.addEventListener('change',outfits);
    function add(name,config){
      const row={id:String(rows.length+1)+Math.random(),costumes:[]};const box=node('details',undefined,'card');const summary=node('summary',name);box.append(summary);row.name=field(box,'配置名称',name);row.name.addEventListener('input',()=>{summary.textContent=row.name.value;refresh();});
      const imports=node('details');imports.append(node('summary','导入界面'));const source=field(imports,'LPK / WPK / 模型 JSON 本机路径',config.source_path||'');const workshop=field(imports,'LPK 配套 config.json（可选）',config.workshop_config||'');box.append(imports);
      const categorized=node('details');categorized.append(node('summary','按服装分类'));const list=node('div');categorized.append(list);box.append(categorized);
      function show(costumes){list.replaceChildren();row.costumes=[];for(const[id,c]of Object.entries(costumes)){
        const panel=node('details');panel.append(node('summary',c.name||'服装 '+id));const inner=node('div',undefined,'luvpet-l2d-mapping-fields');const cr=[];
        const defs=schema.properties.profiles.additionalProperties.properties.costumes.additionalProperties.properties;
        for(const k of ['model_path','mappings','resource_meanings'])schemaField(inner,k,defs[k],c[k]??defs[k].default??'',k,cr);
        modelMappingEditor(panel,inner,'luvpet');list.append(panel);row.costumes.push({id,name:c.name||'服装 '+id,read:()=>({...readValues(cr),name:c.name||'服装 '+id})});
      }outfits();}
      imports.append(button('解析并分类',async()=>{const result=await api('/plugins/luvpet/editor','POST',{operation:'parse',source_path:source.value,workshop_config:workshop.value});if(row.removed||signal.aborted)return;const previous=Object.fromEntries(row.costumes.map(c=>[c.id,c.read()]));for(const[id,c]of Object.entries(result.costumes)){if(previous[id]?.name===c.name){c.mappings=previous[id].mappings;c.resource_meanings=previous[id].resource_meanings;}}show(result.costumes);notice('解析完成：'+result.directory+'；请选择配置和服装，保存设置并应用。');}));
      box.append(button('删除配置',()=>{
        const index=rows.indexOf(row);
        if(index<0)return;
        row.removed=true;rows.splice(index,1);box.remove();refresh();
        state.dirty=true;
        notice('已删除配置「'+row.name.value+'」，点击保存设置并应用后生效；本地模型文件保留。');
      },'danger'));
      row.read=()=>({source_path:source.value,workshop_config:workshop.value,costumes:Object.fromEntries(row.costumes.map(c=>[c.id,c.read()]))});rows.push(row);group.append(box);show(config.costumes||{});refresh();return row;
    }
    for(const[name,c]of Object.entries(values.profiles||{})){const row=add(name,c);if(name===values.active_profile)selected.value=row.id;}
    if(!rows.length)add('默认配置',{});outfits();if(values.active_costume)outfit.value=values.active_costume;
    group.append(button('新增配置',()=>{const row=add('新配置 '+(rows.length+1),{});selected.value=row.id;outfits();}));parent.append(group);
    function collect(){const result={};for(const row of rows){const name=row.name.value.trim();if(!name||Object.hasOwn(result,name))throw Error('配置名称不能为空或重复');result[name]=row.read();}return result;}
    const path=k=>prefix?prefix+'.'+k:k;
    readers.push({path:path('profiles'),read:collect},{path:path('active_profile'),read:()=>rows.find(r=>r.id===selected.value)?.name.value.trim()||''},{path:path('active_costume'),read:()=>outfit.value});
  }
  function schemaFields(parent,schema,values,readers,prefix=''){
    const hidden=new Set();
    if(schema?.properties?.profiles?.['x-luvpet-editor']){luvpetEditor(parent,schema,values,readers,prefix);for(const k of ['profiles','active_profile','active_costume'])hidden.add(k);}
    for(const [key,definition] of Object.entries(schema?.properties||{})){
      if(hidden.has(key))continue;
      const path=prefix?prefix+'.'+key:key;
      if(definition.type==='object'&&definition.properties){const group=node('fieldset');group.append(node('legend',definition.title||key));const inner=node('div',undefined,'fields');schemaFields(inner,definition,values?.[key]??{},readers,path);group.append(inner);parent.append(group);}
      else schemaField(parent,key,definition,values?.[key]??definition.default??'',path,readers);
    }
  }
  function readValues(readers){const result={};for(const item of readers){const parts=item.path.split('.');let target=result;for(const part of parts.slice(0,-1))target=target[part]=target[part]||{};target[parts[parts.length-1]]=item.read();}return result;}

  const readers=[],fields=node('div',undefined,'fields');
  schemaFields(fields,plugin.config_schema,plugin.config||{},readers);host.append(fields);
  const status=node('p','','plugin-save-status');status.setAttribute('role','status');
  let enabled=plugin.state==='enabled';
  async function save(next){
    status.textContent='正在保存并应用配置…';saveButton.disabled=toggle.disabled=true;
    try{await api('/plugins','PUT',{id:plugin.id,enabled:next,config:readValues(readers)});if(signal.aborted)return;enabled=next;status.textContent='设置已保存并应用。';toggle.textContent=enabled?'停用':'启用';state.dirty=false;}
    catch(e){if(!signal.aborted)status.textContent='保存失败：'+e.message;throw e;}
    finally{saveButton.disabled=toggle.disabled=false;}
  }
  const saveButton=button('保存设置并应用',()=>save(enabled),'primary');
  const toggle=button(enabled?'停用':'启用',()=>save(!enabled));
  const actions=node('div',undefined,'row');actions.append(saveButton,toggle);host.append(actions,status);
}
