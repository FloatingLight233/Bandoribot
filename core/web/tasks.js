'use strict';
const taskLabels={active:'进行中',paused:'已暂停',cancelled:'已取消',completed:'已结束',failed:'失败',unknown:'结果未知',skipped:'已跳过',success:'成功',partial:'部分成功',running:'执行中',pending:'待处理'};
const taskTime=value=>value?new Date(value*1000).toLocaleString():'—';
views.tasks=async function(host){
  const [items,settings,conversations]=await Promise.all([api('/tasks'),api('/task-settings'),api('/conversations')]);
  const header=card('任务管理','展示所有工具登记的计划任务。仅在程序运行期间执行，错过的执行不补发。此页面以本地管理员身份管理。');
  header.append(button('刷新',()=>views.tasksReload(host)));host.append(header);
  const options=node('details',undefined,'card');options.append(node('summary','调度与管理员设置'));
  const admins=field(options,'管理员稳定用户 ID（逗号分隔，如 napcatqq:123456）',settings.admins.join(','));
  const timezone=field(options,'任务时区',settings.timezone);
  const min=field(options,'允许的最小间隔（秒）',settings.random_min_s,'number');
  const max=field(options,'允许的最大间隔（秒）',settings.random_max_s,'number');
  const poll=field(options,'调度检查间隔（秒）',settings.poll_s,'number');
  const active=field(options,'最大并行执行数',settings.max_active,'number');
  options.append(button('保存设置',async()=>{await api('/task-settings','PUT',{admins:admins.value.split(/[,，\n]/).map(s=>s.trim()).filter(Boolean),timezone:timezone.value,random_min_s:Number(min.value),random_max_s:Number(max.value),poll_s:Number(poll.value),max_active:Number(active.value)});notice('已保存');}));host.append(options);
  const create=node('details',undefined,'card');create.append(node('summary','创建任务'));
  const target=selectField(create,'创建所在会话',conversations.map(c=>({value:c.key,label:c.title})),conversations[0]?.key||'');
  const description=node('textarea');description.rows=3;description.placeholder='例如：明天早上八点提醒我起床';description.setAttribute('aria-label','任务描述');create.append(description);
  create.append(button('创建任务',async()=>{if(!target.value||!description.value.trim())throw Error('请选择会话并填写任务描述');await api('/tasks','POST',{conversation:target.value,description:description.value,operation_id:crypto.randomUUID()});await views.tasksReload(host);notice('任务已创建');},'primary'));host.append(create);
  const filters=card('任务列表');
  const source=selectField(filters,'来源工具',[{value:'',label:'全部'},...new Set(items.map(i=>i.source_tool))],'');
  const status=selectField(filters,'状态',[{value:'',label:'全部'},...Object.entries(taskLabels).map(([value,label])=>({value,label}))],'');
  const list=node('div');host.append(filters,list);
  async function showDetails(id,container){
    const item=await api('/tasks/'+id);container.replaceChildren();
    const info=node('pre',JSON.stringify(item.payload,null,2));container.append(info);
    if(item.state!=='cancelled'&&item.state!=='completed'){
      for(const op of item.controls.filter(o=>o!=='update')){
        if((op==='resume'&&item.state!=='paused')||(op==='pause'&&item.state!=='active'))continue;
        container.append(button(({pause:'暂停',resume:'恢复',cancel:'取消'})[op]||op,async()=>{await api('/tasks/'+id,'POST',{operation:op,operation_id:crypto.randomUUID(),expected_version:item.version});await views.tasksReload(host);}));
      }
      if(item.controls.includes('update')){
        const editor=node('textarea');editor.rows=10;editor.setAttribute('aria-label','修改任务计划');editor.value=JSON.stringify(item.task_type==='scheduled'?item.payload:item.payload.data,null,2);
        container.append(editor,button('保存计划修改',async()=>{await api('/tasks/'+id,'POST',{operation:'update',operation_id:crypto.randomUUID(),expected_version:item.version,plan:JSON.parse(editor.value)});await views.tasksReload(host);}));
      }
    }
    if(item.control_requests?.length){const c=card('来源工具控制回执');for(const r of item.control_requests)c.append(node('p',r.operation+' · '+(taskLabels[r.state]||r.state)),node('pre',JSON.stringify(r.result,null,2)));container.append(c);}
    for(const run of item.runs||[]){
      const c=card('第 '+(run.slot+1)+' 次 · '+(taskLabels[run.state]||run.state),'计划 '+taskTime(run.due)+'；开始 '+taskTime(run.started)+'；结束 '+taskTime(run.finished));
      for(const action of run.actions||[]){const a=card(action.action_id+' · 尝试 '+action.attempt+' · '+(taskLabels[action.state]||action.state));a.append(node('pre',JSON.stringify(action.result,null,2)));if(action.result.turn_id)a.append(button('查看 trace',async()=>{state.trace=action.result.turn_id;location.hash='trace';}));c.append(a);}c.append(node('pre',JSON.stringify(run.result,null,2)));container.append(c);
    }
  }
  function draw(){list.replaceChildren();for(const item of items.filter(i=>(!source.value||i.source_tool===source.value)&&(!status.value||i.state===status.value))){
    const c=card(item.title+' · '+(taskLabels[item.state]||item.state),item.id+' · '+item.source_tool+' · 创建者 '+item.creator);
    const target=item.target;c.append(node('p','目标：'+target.channel_id+':'+target.conversation_id));
    if(item.task_type==='scheduled')c.append(node('p','下次：'+taskTime(item.next_run)+'；剩余 '+item.remaining+' / '+item.payload.count+' 次；间隔 '+item.payload.interval_min_s+'–'+item.payload.interval_max_s+' 秒'));
    const body=node('div');c.append(button('计划与执行详情',()=>showDetails(item.id,body)),body);list.append(c);
  }if(!list.childNodes.length)list.append(node('p','没有符合条件的任务。','muted'));}
  source.addEventListener('change',draw);status.addEventListener('change',draw);draw();
};
views.tasksReload=async host=>{host.replaceChildren();await views.tasks(host);};
