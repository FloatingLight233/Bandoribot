'use strict';
// Trusted plugin modules run with the same authority as the core WebUI.
const pluginUI = {cleanups:[], epoch:0, host:null, slot:null, signature:''};
function clearPluginUI(){
  pluginUI.epoch++;
  for(const cleanup of pluginUI.cleanups.splice(0).reverse()){
    try{cleanup();}catch(e){console.error('Plugin UI cleanup failed',e);}
  }
}
function pluginUISignature(plugins){
  return JSON.stringify(plugins.filter(p=>p.web_ui).map(p=>[p.id,p.state,p.web_ui,p.config]));
}
async function mountPluginUI(host,slot,plugins){
  clearPluginUI();const epoch=pluginUI.epoch;
  pluginUI.host=host;pluginUI.slot=slot;pluginUI.signature=pluginUISignature(plugins);
  for(const plugin of plugins){
    const ui=plugin.web_ui;
    if(!ui||!ui.slots.includes(slot)||(plugin.state!=='enabled'&&!(slot==='settings'&&ui.settings_when_disabled)))continue;
    const parent=slot==='settings'?[...host.querySelectorAll('[data-plugin-id]')].find(el=>el.dataset.pluginId===plugin.id)?.querySelector('.plugin-body'):host;
    if(!parent)continue;
    const container=node('div');container.dataset.pluginExtension=plugin.id;parent.prepend(container);
    const controller=new AbortController();const callbacks=[];
    let disposed=false;
    const cleanup=()=>{if(disposed)return;disposed=true;controller.abort();for(const cb of callbacks.reverse()){try{cb();}catch(e){console.error(e);}}container.remove();};
    pluginUI.cleanups.push(cleanup);
    const assetURL=file=>{const path='/plugins/'+encodeURIComponent(plugin.id)+'/assets/'+file.split('/').map(encodeURIComponent).join('/');return '/api/v1'+(window.__coreApiPath?window.__coreApiPath(path):path)+'?v='+ui.revision;};
    try{
      const module=await import(assetURL(ui.entry));
      if(epoch!==pluginUI.epoch||!host.isConnected){cleanup();continue;}
      if(typeof module.mount!=='function')throw Error('Missing mount export');
      const teardown=await module.mount({host:container,slot,plugin,signal:controller.signal,
        api,node,card,button,notice,state,assetURL,
        editor:(operation,data={})=>api('/plugins/'+encodeURIComponent(plugin.id)+'/editor','POST',{...data,operation}),
        apiURL:path=>window.__coreApiPath?'/api/v1'+window.__coreApiPath(path):'/api/v1'+path,
        onCleanup:fn=>{if(disposed)fn();else callbacks.push(fn);}});
      if(typeof teardown==='function'){if(disposed)teardown();else callbacks.push(teardown);}
    }catch(e){cleanup();notice(plugin.name+' 界面扩展加载失败：'+e.message);}
  }
}
for(const [view,slot] of [['chat','chat'],['plugins','settings']]){
  const original=views[view];
  views[view]=async host=>{clearPluginUI();await original(host);await mountPluginUI(host,slot,await api('/plugins'));};
}
window.addEventListener('hashchange',()=>{if(!['chat','plugins'].includes(location.hash.slice(1)))clearPluginUI();});
let checkingPluginUI=false;
setInterval(async()=>{
  if(checkingPluginUI||!pluginUI.host?.isConnected||!['chat','plugins'].includes(state.page))return;
  checkingPluginUI=true;
  try{const plugins=await api('/plugins');if(pluginUISignature(plugins)!==pluginUI.signature)await mountPluginUI(pluginUI.host,pluginUI.slot,plugins);}
  catch(e){console.error('Plugin UI refresh failed',e);}finally{checkingPluginUI=false;}
},2000);
