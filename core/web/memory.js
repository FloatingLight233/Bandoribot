'use strict';
const memoryLayers={world:'世界观',persona:'角色自身',persona_person:'角色 × 用户',persona_session:'角色 × 会话'};
const memoryUI={layer:'world',persona:'',person:'',conversation:'',actor:'local',audience:'private',q:''};
function memoryOwner(layer){
  if(layer==='world')return {layer};
  const value={layer,persona_id:memoryUI.persona};
  if(layer==='persona_person')value.person_id=memoryUI.person;
  if(layer==='persona_session'){value.conversation_key=memoryUI.conversation;value.actor_id=memoryUI.audience==='group'?'':memoryUI.actor;}
  return value;
}
function memoryImportPanel(host,layer,summary,refresh){
  const panel=card('导入 / 草稿确认','JSON 文档最大 1 MB、500 条。先预览归属和冲突，再确认写入；预览 10 分钟有效，配置变更后需重新预览。');
  const editor=node('textarea');editor.className='config-json';editor.setAttribute('aria-label','导入 JSON 或生成草稿');
  editor.placeholder=JSON.stringify({schema_version:1,items:[{...memoryOwner(layer),kind:'note',content:'记忆正文',audience:layer==='persona_person'||layer==='persona_session'?'private':'shareable'}]},null,2);
  const file=node('input');file.type='file';file.accept='.json,application/json';file.setAttribute('aria-label','导入记忆文件');
  const output=node('div');let preview=null,source='import';
  const invalidate=()=>{preview=null;execute.disabled=true;};
  const policy=selectField(panel,'重复冲突策略',['skip','replace','supersede'],'skip');
  const execute=button('确认导入已预览条目',async()=>{
    if(!preview)throw Error('请先预览');
    const result=await api('/memory/import','POST',{token:preview.token,hash:preview.hash,on_conflict:policy.value});
    output.replaceChildren(jsonBox(result));invalidate();notice('导入已提交；外部后端请查看后台任务。');await refresh();
  },'primary');execute.disabled=true;
  editor.addEventListener('input',invalidate);
  file.addEventListener('change',async()=>{try{const chosen=file.files[0];if(!chosen)return;if(chosen.size>1024*1024)throw Error('文件不能超过 1 MB');const text=await chosen.text();JSON.parse(text);source='import';editor.value=text;invalidate();output.replaceChildren(node('p','文件已解析，请核对正文并点击服务端预览。'));}catch(e){notice(e.message);}});
  panel.append(file,editor,button('服务端预览',async()=>{
    const documentValue=JSON.parse(editor.value);preview=await api('/memory/import/preview','POST',{document:documentValue,source});
    output.replaceChildren(jsonBox(preview));execute.disabled=false;
  }),execute,output);host.append(panel);
  if(layer==='world'||layer==='persona'){
    const compose=card('自然语言生成'+memoryLayers[layer],'只生成描述中已有的设定；角色自身请勿包含具体用户隐私。草稿可编辑、删除条目，确认导入前不写入数据库。');
    const description=node('textarea');description.setAttribute('aria-label','生成记忆的自然语言描述');
    const generate=button('生成草稿',async()=>{
      const owner=memoryOwner(layer);const result=await api('/memory/compose','POST',{layer,persona_id:owner.persona_id||'',description:description.value});
      if(!result.items.length){notice('模型未生成可导入条目');return;}
      const fixed={layer:result.layer,...(result.persona_id?{persona_id:result.persona_id}:{}),audience:'shareable'};
      editor.value=JSON.stringify({schema_version:1,items:result.items.map(item=>({...fixed,...item}))},null,2);
      source='compose';invalidate();output.replaceChildren(node('p','草稿已生成。请在上方 JSON 中编辑或删除条目，再预览并确认导入。'));editor.focus();
    },'primary');generate.disabled=!summary.compose_available;
    compose.append(description,generate);if(generate.disabled)compose.append(node('p','需要配置真实模型提供商','muted'));host.append(compose);
  }
}
views.memory=async host=>{
  host.className='stack';
  const [personas,conversations,summary]=await Promise.all([api('/personas'),api('/admin/conversations'),api('/memory/summary')]);
  if(!personas.some(p=>p.id===memoryUI.persona))memoryUI.persona=personas[0]?.id||'';
  if(!conversations.some(c=>c.key===memoryUI.conversation))memoryUI.conversation=conversations[0]?.key||'';
  const tabs=node('div',undefined,'fields');for(const [layer,label]of Object.entries(memoryLayers)){
    const tab=button(label+'（'+summary.layers[layer]+'）',async()=>{memoryUI.layer=layer;await render();},memoryUI.layer===layer?'primary':'');tab.setAttribute('aria-pressed',String(memoryUI.layer===layer));tabs.append(tab);
  }host.append(tabs);
  const layer=memoryUI.layer;
  const intro={world:'租户内共享，所有角色可见。',persona:'当前角色自身的跨聊天设定；不写入静态人格文件。',persona_person:'角色对稳定用户的跨聊天记忆；separate/hybrid/same 不控制此层。private 只在该用户私聊，shareable 可在该用户发言的群聊使用。',persona_session:'只属于当前角色和完整会话。群内共享对群内发言者可见；仅发言人记忆不会用于其他用户。'};
  const controls=card(memoryLayers[layer],intro[layer]);const fs=node('div',undefined,'fields');
  if(layer!=='world'){const persona=selectField(fs,'角色',personas.map(p=>({value:p.id,label:p.name})),memoryUI.persona);persona.onchange=()=>{memoryUI.persona=persona.value;render();};}
  if(layer==='persona_person'){const person=field(fs,'稳定用户 person_id（如 web:alice）',memoryUI.person);person.onchange=()=>{memoryUI.person=person.value.trim();};}
  if(layer==='persona_session'){
    const conversation=selectField(fs,'会话',conversations.map(c=>({value:c.key,label:c.title+' · '+JSON.parse(c.key)[2]+' · '+JSON.parse(c.key)[3]})),memoryUI.conversation);
    conversation.onchange=()=>{memoryUI.conversation=conversation.value;memoryUI.audience='private';render();};
    const group=memoryUI.conversation&&JSON.parse(memoryUI.conversation)[2]==='group';
    if(group){const audience=selectField(fs,'会话可见性',[{value:'private',label:'仅发言人'},{value:'group',label:'群内共享'}],memoryUI.audience);audience.onchange=()=>{memoryUI.audience=audience.value;render();};}else memoryUI.audience='private';
    if(memoryUI.audience==='private'){const actor=field(fs,'发言人 actor_id',memoryUI.actor);actor.onchange=()=>{memoryUI.actor=actor.value.trim();};}
  }
  const q=field(fs,'搜索正文',memoryUI.q);q.onchange=()=>{memoryUI.q=q.value;};controls.append(fs);host.append(controls);
  const listing=card('已有'+memoryLayers[layer]+'记忆','');const listHost=node('div',undefined,'stack');
  async function refresh(){
    const filters={layer,q:memoryUI.q};if(layer!=='world')filters.persona_id=memoryUI.persona;if(layer==='persona_person'&&memoryUI.person)filters.person_id=memoryUI.person;
    if(layer==='persona_session'&&memoryUI.conversation)filters.conversation_key=memoryUI.conversation;
    const items=await api('/memory?'+new URLSearchParams(filters));listHost.replaceChildren();
    if(!items.length)listHost.append(node('p','本层暂无符合条件的记忆。','muted'));
    for(const item of items){
      const label=layer==='world'?'全租户共享':layer==='persona'?'角色：'+item.persona_name:layer==='persona_person'?'角色：'+item.persona_name+' · 用户：'+item.person_id+' · 来源会话：'+(item.origin_conversation_title||'跨会话/未记录来源'):'角色：'+item.persona_name+' · 会话：'+item.conversation_title+' · '+item.conversation_key+' · '+(item.audience==='group'?'群内共享':'仅发言人：'+item.actor_label);
      const row=card(item.kind,label);row.append(node('p',item.source+' · 置信度 '+item.confidence+' · 重要度 '+(item.importance??'—')+'（'+(item.importance_source||'default')+'） · 衰减 '+(item.decay_preview??'—')+' · '+(item.age_days??0)+' 天 · '+item.audience+' · '+new Date(item.created_at*1000).toLocaleString(),'muted'));
      const content=node('textarea');content.value=item.content;content.maxLength=500;content.setAttribute('aria-label','编辑记忆 '+item.id);
      const fields=node('div',undefined,'fields');const kind=selectField(fields,'类型',['note','profile','preference','relationship','manual','favorite'],item.kind);const confidence=field(fields,'置信度',item.confidence,'number');const importance=field(fields,'重要度（0–1，不绕过权限/证据）',item.importance??0.5,'number');const pinned=checkField(fields,'置顶（仅衰减下限）',item.pinned);
      const audience=layer==='persona_person'?selectField(fields,'用户可见性',['private','shareable'],item.audience):null;
      row.append(content,fields,button('保存修改',async()=>{await api('/memory/'+encodeURIComponent(item.id),'PUT',{content:content.value,kind:kind.value,confidence:Number(confidence.value),importance:Number(importance.value),pinned:pinned.checked,...(audience?{audience:audience.value}:{})});notice('记忆已更新');await refresh();}),button('删除',async()=>{
        if(!confirm('删除这条'+memoryLayers[layer]+'记忆？'))return;
        if((layer==='world'||layer==='persona')&&!confirm('此操作影响跨聊天的共享设定，确认删除？'))return;
        await api('/memory/'+encodeURIComponent(item.id),'DELETE',{});await refresh();
      },'danger'));
      if(layer==='persona_session'&&item.actor_id)row.append(button('提升为角色 × 用户',async()=>{if(!confirm('将该事实作为此角色对该用户的跨聊天记忆？默认仍仅私聊可见，原记录保留。'))return;await api('/memory/'+encodeURIComponent(item.id)+'/promote','POST',{target_layer:'persona_person',confirm:true});notice('已提升，原记录保留');}));
      listHost.append(row);
    }
    const updated=await api('/memory/summary');for(const tab of tabs.children){const key=Object.keys(memoryLayers)[[...tabs.children].indexOf(tab)];tab.textContent=memoryLayers[key]+'（'+updated.layers[key]+'）';}
  }
  controls.append(button('应用筛选 / 刷新',refresh));listing.append(button('导出当前层 JSON',async()=>downloadJSON(await api('/memory/export?'+new URLSearchParams({layer,...(layer==='world'?{}:{persona_id:memoryUI.persona})})),'memory-'+layer+'.json')),button('导出全部四层',async()=>downloadJSON(await api('/memory/export'),'memory-four-layers.json')),listHost);host.append(listing);await refresh();
  const create=card('新增'+memoryLayers[layer],'归属由当前选择固定。正文最多 500 字符；置信度 0–1；重要度只影响排序，不绕过权限与证据。');const text=node('textarea');text.maxLength=500;text.setAttribute('aria-label','新增记忆正文');const fields=node('div',undefined,'fields');const kind=selectField(fields,'类型',['note','profile','preference','relationship','manual','favorite'],'note');const confidence=field(fields,'置信度',1,'number');const importance=field(fields,'重要度（0–1）',0.5,'number');const pinned=checkField(fields,'置顶',false);
  const audience=layer==='persona_person'?selectField(fields,'用户可见性',['private','shareable'],'private'):null;
  const origin=layer==='persona_person'?selectField(fields,'来源会话（可选）',[{value:'',label:'跨会话/未记录来源'},...conversations.map(c=>({value:c.key,label:c.title}))],''):null;
  create.append(text,fields,button('保存新增记忆',async()=>{await api('/memory','POST',{...memoryOwner(layer),audience:audience?audience.value:layer==='persona_session'?memoryUI.audience:'shareable',content:text.value,kind:kind.value,confidence:Number(confidence.value),importance:Number(importance.value),pinned:pinned.checked,...(origin?{origin_conversation:origin.value}:{})});text.value='';await refresh();},'primary'));
  if(layer==='persona_session')create.append(button('后台抽取当前发言人最近对话',async()=>{const result=await api('/memory-extract','POST',{conversation_key:memoryUI.conversation,actor_id:memoryUI.actor});notice('已加入后台任务：'+result.job_id);}));host.append(create);
  memoryImportPanel(host,layer,summary,refresh);
  const preview=card('真实可见性检索预览','选择会话与当前发言人；预览经过角色、用户、会话、证据、置信度和预算过滤后的当前层结果。');const pc=selectField(preview,'预览会话',conversations.map(c=>({value:c.key,label:c.title})),memoryUI.conversation);const pa=field(preview,'当前发言人',memoryUI.actor);const query=field(preview,'查询文本','');const result=node('div');preview.append(button('检索预览',async()=>{result.replaceChildren(jsonBox(await api('/memory/preview','POST',{conversation_key:pc.value,actor_id:pa.value,persona_id:memoryUI.persona,layer,text:query.value})));}),result);host.append(preview);
  const legacyItems=await api('/memory/legacy');const legacy=card('旧数据待迁移（'+legacyItems.length+'）','旧记录不参与注入。逐条选择目标归属，预览后确认导入。原表保留；回滚请停止服务并恢复升级前备份。');
  for(const old of legacyItems){const row=card(old.kind,old.scope+' · '+old.scope_key);row.append(node('p',old.content));const target=selectField(row,'目标层',Object.entries(memoryLayers).map(([value,label])=>({value,label})),old.suggested_layer);const owner=node('textarea');owner.className='config-json';owner.value=JSON.stringify({...memoryOwner(layer),audience:layer==='persona_session'?memoryUI.audience:layer==='persona_person'?'private':'shareable'},null,2);owner.setAttribute('aria-label','旧记录目标归属');const output=node('div');let plan=null;const execute=button('确认分配',async()=>{if(!plan)throw Error('请先预览');await api('/memory/import','POST',{token:plan.token,hash:plan.hash,on_conflict:'skip'});plan=null;execute.disabled=true;await refresh();notice('分配完成；旧记录保留，重复导入默认跳过');},'primary');execute.disabled=true;owner.oninput=()=>{plan=null;execute.disabled=true;};target.onchange=()=>{plan=null;execute.disabled=true;};row.append(owner,button('预览分配',async()=>{plan=await api('/memory/legacy/preview','POST',{assignments:[{legacy_id:old.id,...JSON.parse(owner.value),layer:target.value}]});output.replaceChildren(jsonBox(plan));execute.disabled=false;}),execute,output);legacy.append(row);}host.append(legacy);
  const migration=card('关系数据迁移报告','关系 key 已加入 persona；旧 key 只有 tenant+person 摘要，无法安全还原到具体角色，因此隔离保存并保留审计，不做跨角色继承。');
  migration.append(jsonBox(await api('/relationships/migration')));host.append(migration);
  const backend=card('记忆后端','当前可用后端；切换前先导出，切换后使用四层文件预览导入。Provider 不静默迁移旧数据。');backend.append(jsonBox(await api('/memory-backends')));host.append(backend);
  const values=(await api('/config')).values;const aux=values.aux||{};
  const modelCard=card('记忆模型','记忆抽取与「自然语言生成草稿」可使用不同提供商；未选择时跟随核心配置中的核心模型。');
  const extract=selectField(modelCard,'记忆抽取模型',providerChoiceOptions(values,'跟随核心模型',aux.extract||''),aux.extract||'');
  const compose=selectField(modelCard,'自然语言生成草稿模型',providerChoiceOptions(values,'跟随核心模型',aux.compose||''),aux.compose||'');
  const coreName=values.llm?.primary||values.llm?.providers?.[0]?.id||'未配置（演示模式）';
  modelCard.append(node('p','当前核心模型：'+coreName+'。抽取失败不会写入记忆；草稿生成失败不会写入数据库。保存后下一次后台任务或草稿生成生效。','muted'));
  modelCard.append(button('保存记忆模型',async()=>{const next=(await api('/config')).values;next.aux.extract=extract.value;next.aux.compose=compose.value;await api('/config','PUT',next);notice('记忆模型已保存。');},'primary'));
  host.append(modelCard);await settingsEditor(host,'memory','记忆配置');
};
