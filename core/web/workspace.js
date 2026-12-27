'use strict';
(function(){
 const q=s=>document.querySelector(s), dialog=q('#core-dialog');
 const state={id:null,cores:[],revision:null,epoch:0};
 if(q('#retention-form')) setupRetention();
 function setupRetention(){
 const retention=q('#retention-form'), notice=q('#retention-status');
 const retentionPath='/workspace/retention';
 const days={chat:'聊天消息保留',interval:'聊天清理间隔',trace:'Trace 文件',details:'数据库追踪详情',tools:'工具调用历史',
   media:'媒体原件和元数据',success:'解析成功缓存',failed:'解析失败缓存',temp:'解析临时文件'};
 for(const [name,title] of Object.entries(days)){
   const label=document.createElement('label'),input=document.createElement('input');
   label.textContent=title+'（天）';
   Object.assign(input,{type:'number',name,min:name==='interval'?1:0,max:36500,required:true});
   label.append(input);retention.querySelector('.fields').append(label);
 }
 q('#retention').ontoggle=async e=>{
   if(!e.target.open)return;
   retention.hidden=true;notice.textContent='正在读取…';
   try{
     const {policy,status}=await call(retentionPath);
     for(const [key,value] of Object.entries(policy))retention.elements.namedItem(key).value=value;
     notice.textContent=status;retention.hidden=false;
   }catch(err){notice.textContent=err.message;}
 };
 retention.onsubmit=async e=>{
   e.preventDefault();
   const policy=Object.fromEntries(new FormData(retention));
   for(const key of Object.keys(days))policy[key]=Number(policy[key]);
   if(policy.chat && !confirm('所有核心超过 '+policy.chat+' 天的聊天消息将在清理时永久删除。确认保存？'))return;
   try{await call(retentionPath,'PUT',policy);notice.textContent='已保存，下次清理生效。';}
   catch(err){notice.textContent=err.message;}
 };
 }
 const label={running:'运行中',stopped:'已停止',starting:'启动中',stopping:'停止中',failed:'失败'};
 label.deleting='删除中';
 const idPath=id=>'/cores/'+encodeURIComponent(id);
 window.__coreApiPath=path=>state.id?idPath(state.id)+path:path;
 function current(){return state.cores.find(c=>c.id===state.id);}
 function feedback(t){q('#core-feedback').textContent=t||'';}
 function selectedUrl(id){return '/?core='+encodeURIComponent(id)+'#'+(location.hash.slice(1)||'overview');}
 async function call(path,method='GET',body){const r=await fetch('/api/v1'+path,{method,headers:method==='GET'?{}:{'Content-Type':'application/json'},body:method==='GET'?undefined:JSON.stringify(body||{})});const v=(r.headers.get('content-type')||'').includes('json')?await r.json():{};if(!r.ok)throw Error(v.error||'请求失败');return v;}
 function action(text,fn,cls=''){const b=document.createElement('button');b.textContent=text;b.className=cls;b.type='button';b.onclick=fn;return b;}
 function draw(){
   const list=q('#core-list'); if(!list)return; list.replaceChildren();
   q('#core-count').textContent='本地工作空间 · '+state.cores.filter(c=>c.state==='running').length+' / '+state.cores.length+' 运行中';
   const c=current();q('#sidebar-core-name').textContent=c?.name||'选择核心';
   q('#core-info').hidden=!c||c.state==='running';
   if(c&&c.state!=='running')q('#core-info').textContent=(label[c.state]||c.state)+' · 可编辑静态设置和查看历史。'+(c.error||'');
   for(const item of state.cores){
     const row=document.createElement('div');row.className='core-row';
     if(item.id===state.id)row.dataset.selected='true';
     const info=document.createElement('div'), name=document.createElement('strong');
     name.textContent=item.name;
     const st=document.createElement('span');st.textContent=label[item.state]||item.state;
     st.className='core-state '+item.state;info.append(name,st);
     if(item.error){const er=document.createElement('div');er.textContent=item.error;er.className='danger';info.append(er);}
     const buttons=document.createElement('div');buttons.className='row';
     if(item.id!==state.id)buttons.append(action('切换',()=>location.href=selectedUrl(item.id)));
     const running=item.state==='running';
     buttons.append(action(running?'停止':'启动',async()=>{
       try{await call(idPath(item.id)+(running?'/stop':'/start'),'POST',{});feedback((running?'已停止 ':'已启动 ')+item.name);await refresh();}
       catch(e){feedback(e.message);}
     },running?'danger':'primary'));
     buttons.append(action('改名',()=>form(item)),action('重建 BAT',async()=>{
       try{await call(idPath(item.id)+'/launcher','POST',{});feedback('启动脚本已重建');await refresh();}
       catch(e){feedback(e.message);}
     }));
     row.append(info,buttons);list.append(row);
     const remove=action('删除',async()=>{
       if(!confirm('确定删除核心“'+item.name+'”？\n将先停止该核心，并删除其私有设置、聊天记录、任务、追踪文件及启动脚本。共享配置、人设库、共享记忆和其他核心的文件将保留。此操作不可撤销。'))return;
       remove.disabled=true;
       try{
         const result=await call(idPath(item.id),'DELETE');
         feedback(result.warning||'已删除 '+item.name);
         q('#core-form').hidden=true;
         await refresh();
       }catch(e){feedback(e.message);remove.disabled=false;}
     },'danger');
     remove.disabled=state.cores.length<=1||['starting','stopping','deleting'].includes(item.state);
     remove.title=state.cores.length<=1?'至少保留一个核心':'删除该核心及其私有文件';
     buttons.append(remove);
   }
 }
 async function refresh(){
   const epoch=++state.epoch, previous=state.cores.length?state.id:null;
   try{
     const v=await call('/cores');if(epoch!==state.epoch)return;
     const previousPlugins=current()?.plugin_revision;
     state.cores=v.cores||[];state.revision=v.shared_revision;
     if(v.warnings?.length)feedback(v.warnings.join('；'));
     const wanted=new URLSearchParams(location.search).get('core')||state.id||sessionStorage.getItem('bandori.core');
     if(!state.id||!state.cores.some(c=>c.id===state.id))state.id=(state.cores.find(c=>c.id===wanted)||state.cores.find(c=>c.state==='running')||state.cores[0])?.id||null;
     if(state.id)sessionStorage.setItem('bandori.core',state.id);
     if(previous&&previous!==state.id){location.href=selectedUrl(state.id);return;}
     draw();
     const revision=current()?.plugin_revision;
     if(revision&&revision!==previousPlugins)window.dispatchEvent(new CustomEvent('plugins-changed',{detail:revision}));
   }catch(e){feedback(e.message);}
 }

 function form(item){const f=q('#core-form');f.hidden=false;q('#core-form-title').textContent=item?'修改核心名称':'创建核心';q('#core-submit').textContent=item?'保存名称':'创建核心';q('#copy-field').hidden=!!item;q('#core-input').value=item?.name||'';const sel=q('#copy-from');sel.replaceChildren(new Option('内置默认值',''),...state.cores.map(c=>new Option(c.name,c.id)));q('#core-input').focus();f.dataset.edit=item?.id||'';}
 q('#core-switcher').onclick=()=>{dialog.showModal();refresh();};q('#core-close').onclick=()=>dialog.close();q('#core-cancel').onclick=()=>q('#core-form').hidden=true;q('#core-create').onclick=()=>form();
 q('#core-form').onsubmit=async e=>{e.preventDefault();const name=q('#core-input').value.trim();if(!name)return feedback('请填写核心名称。');const id=e.currentTarget.dataset.edit;try{const v=id?await call(idPath(id),'PATCH',{name}):await call('/cores','POST',{name,copy_from:q('#copy-from').value||undefined});feedback('已保存 '+(v.name||name));q('#core-form').hidden=true;await refresh();}catch(x){feedback(x.message);}};
 q('#core-shutdown').onclick=async()=>{if(!confirm('退出管理服务并停止全部核心？'))return;try{await call('/workspace/shutdown','POST',{});dialog.close();document.body.innerHTML='<main class="offline-shell"><h1>管理服务已退出</h1><p>运行任一核心启动脚本后即可重新访问。</p></main>';}catch(e){feedback(e.message);}};
 // Resolve the tab's core before app.js renders its first view. A server-issued
 // /?core= link always wins over a selection remembered from another tab.
 const initialSeed=new URLSearchParams(location.search).get('core')||sessionStorage.getItem('bandori.core');
 if(initialSeed)state.id=initialSeed;
 window.__coreReady=refresh();
 window.addEventListener('DOMContentLoaded',()=>{setInterval(()=>{if(!document.hidden)refresh();},4000);});
})();
