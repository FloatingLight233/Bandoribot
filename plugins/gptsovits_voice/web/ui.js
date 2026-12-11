export function mount(ctx) {
  const {host,plugin,node,button,signal,onCleanup,notice}=ctx;
  const body=host.parentElement;
  const suppressed=[...body.children].filter(el=>el!==host&&(el.classList.contains('fields')||el.classList.contains('row')||el.classList.contains('plugin-save-status'))).map(el=>({el,hidden:el.hidden,marker:el.dataset.gsvSuppressed}));
  for(const {el} of suppressed){el.hidden=true;el.dataset.gsvSuppressed="true";}
  onCleanup(()=>{for(const {el,hidden,marker} of suppressed){el.hidden=hidden;if(marker===undefined)delete el.dataset.gsvSuppressed;else el.dataset.gsvSuppressed=marker;}});
  const style=node('link');style.rel='stylesheet';style.href=ctx.assetURL('web/style.css');host.append(style);
  function field(parent,label,value,type='text'){
    const l=node('label',label),input=node('input');input.type=type;input.value=value??'';l.append(input);parent.append(l);return input;
  }
  function selectField(parent,label,options,value){
    const l=node('label',label),input=node('select');
    for(const o of options){const option=node('option',typeof o==='string'?o:o.label);option.value=typeof o==='string'?o:o.value;input.append(option);}
    input.value=value??'';l.append(input);parent.append(l);return input;
  }
  function schemaField(parent,key,definition,value,path,readers){
    const label=definition.title||key;
    if(definition.description)parent.append(node('p',definition.description,'muted'));
    let input,read;
    if(definition.type==='boolean'){
      const l=node('label',undefined,'switch-row');input=node('input');input.type='checkbox';input.className='plugin-switch';input.setAttribute('role','switch');input.checked=!!value;l.append(input,node('span',label));parent.append(l);read=()=>input.checked;
    }else if(definition.enum){input=selectField(parent,label,definition.enum,value);read=()=>input.value;
    }else if(['integer','number'].includes(definition.type)){
      input=field(parent,label,value,'number');input.min=definition.minimum??'';input.max=definition.maximum??'';input.step=definition.type==='integer'?'1':'any';
      read=()=>{const n=Number(input.value);if(!input.value.trim()||!Number.isFinite(n)||(definition.type==='integer'&&!Number.isInteger(n)))throw Error(label+'必须为有效数字');return n;};
    }else if(['object','array'].includes(definition.type)){
      const l=node('label',label);input=node('textarea');input.value=JSON.stringify(value,null,2);l.append(input);parent.append(l);read=()=>JSON.parse(input.value);
    }else{
      const l=node('label',label);input=node((definition.maxLength||0)>200?'textarea':'input');input.value=value??'';if(definition.maxLength)input.maxLength=definition.maxLength;l.append(input);parent.append(l);read=()=>input.value;
    }
    input.dataset.configKey=key;readers.push({path,read});
  }
  function namedProfileEditor(parent,key,definition,values,readers,prefix){
    const selectorKey=definition['x-profile-selector'],legacy=definition['x-legacy-fields']||[];
    const properties=definition.additionalProperties.properties;
    const path=k=>prefix?prefix+'.'+k:k;
    const box=node('fieldset');box.className='named-profile-editor';box.append(node('legend',definition.title||'配置管理'));
    box.append(node('p','在此新增、修改或删除配置，通过下拉框选择当前启用的一条；点击插件的“保存设置并应用”后生效。','muted'));
    const active=selectField(box,'当前启用的配置',[],'');active.setAttribute('aria-label','当前启用的配置');
    const list=node('div',undefined,'stack'),rows=[];let serial=0;
    function refresh(){
      const previous=active.value;active.replaceChildren();
      for(const row of rows){const option=node('option',row.name.value.trim()||'未命名配置');option.value=row.id;active.append(option);row.summary.textContent=row.name.value.trim()||'未命名配置';}
      active.value=rows.some(r=>r.id===previous)?previous:(rows[0]?.id||'');
    }
    function add(name,config){
      const row={id:String(++serial),readers:[]},card=node('details');row.card=card;
      row.summary=node('summary',name);card.append(row.summary);
      row.name=field(card,'配置名称',name);row.name.maxLength=100;row.name.addEventListener('input',refresh);
      const fields=node('div',undefined,'fields');
      for(const [k,def] of Object.entries(properties))schemaField(fields,k,def,config[k]??def.default??'',k,row.readers);
      card.append(fields,button('删除此配置',()=>{
        if(rows.length===1)throw Error('请至少保留一条配置');
        rows.splice(rows.indexOf(row),1);card.remove();refresh();
      },'danger'));
      rows.push(row);list.append(card);refresh();return row;
    }
    const profiles=values[key]||{};let chosen='';
    for(const [name,config] of Object.entries(profiles)){const row=add(name,config);if(name===values[selectorKey])chosen=row.id;}
    // Preserve legacy effective values when no named profile was selected.
    if(!values[selectorKey]){
      let name='默认配置',n=1;while(rows.some(r=>r.name.value===name))name='默认配置 '+(++n);
      chosen=add(name,Object.fromEntries(legacy.map(k=>[k,values[k]??properties[k].default]))).id;
    }
    if(!rows.length)chosen=add('默认配置',{}).id;
    if(chosen)active.value=chosen;
    if(values[selectorKey]&&!chosen){const row=add(values[selectorKey],{});active.value=row.id;}
    const showActive=()=>{for(const row of rows)row.card.open=row.id===active.value;};
    active.addEventListener('change',showActive);showActive();
    box.append(list,button('新增配置',()=>{let name='新配置',n=1;while(rows.some(r=>r.name.value===name))name='新配置 '+(++n);const row=add(name,{});active.value=row.id;showActive();}));parent.append(box);
    function collect(){
      const entries=[],names=new Set();
      for(const row of rows){const name=row.name.value.trim();if(!name)throw Error('请填写配置名称');if(names.has(name))throw Error('配置名称不能重复：'+name);names.add(name);entries.push([name,readValues(row.readers)]);}
      return Object.fromEntries(entries);
    }
    readers.push({path:path(key),read:collect});
    readers.push({path:path(selectorKey),read:()=>{collect();return rows.find(r=>r.id===active.value).name.value.trim();}});
    // Keep old serialized keys for compatibility; they no longer have standalone inputs.
    for(const k of legacy)readers.push({path:path(k),read:()=>values[k]??properties[k].default});
  }
  function schemaFields(parent,schema,values,readers,prefix=''){
    const hidden=new Set();
    for(const [key,def] of Object.entries(schema.properties||{}))if(def['x-profile-selector']){
      namedProfileEditor(parent,key,def,values,readers,prefix);
      for(const k of [key,def['x-profile-selector'],...(def['x-legacy-fields']||[])])hidden.add(k);
    }
    for(const [key,def] of Object.entries(schema.properties||{})){
      if(hidden.has(key))continue;
      schemaField(parent,key,def,values[key]??def.default??'',prefix?prefix+'.'+key:key,readers);
    }
  }
  function readValues(readers){const result={};for(const item of readers){const parts=item.path.split('.');let target=result;for(const part of parts.slice(0,-1))target=target[part]=target[part]||{};target[parts.at(-1)]=item.read();}return result;}
  const readers=[],fields=node('div',undefined,'fields');
  schemaFields(fields,plugin.config_schema,plugin.config||{},readers);host.append(fields);
  let enabled=plugin.state==='enabled',saving=false;
  const status=node('p','','plugin-save-status');status.setAttribute('role','status');
  async function save(next){
    if(saving||signal.aborted)return;saving=true;saveButton.disabled=toggle.disabled=true;
    try{
      const config=readValues(readers);status.textContent='正在保存并应用配置…';
      await ctx.api('/plugins','PUT',{id:plugin.id,enabled:next,config});
      if(signal.aborted)return;
      enabled=next;toggle.textContent=enabled?'停用':'启用';status.textContent='设置已保存，下一回合生效。';notice('语音配置已保存。');
    }catch(e){if(!signal.aborted){status.textContent='保存失败：'+e.message;throw e;}}
    finally{saving=false;if(!signal.aborted)saveButton.disabled=toggle.disabled=false;}
  }
  const saveButton=button('保存设置并应用',()=>save(enabled),'primary');
  const toggle=button(enabled?'停用':'启用',()=>save(!enabled));
  const actions=node('div',undefined,'row');actions.append(saveButton,toggle);host.append(actions,status);
}
