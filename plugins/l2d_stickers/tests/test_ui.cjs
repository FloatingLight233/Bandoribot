const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
class Element{
 constructor(tag,text,cls=''){this.tag=tag;this.style={};this.textContent=text;this.className=cls;this.children=[];this.dataset={};this.value='';this.isConnected=true;this.hidden=false;this.listeners={};this.classList={contains:n=>this.className.split(' ').includes(n)};}
 append(...nodes){for(const n of nodes){n.parentElement=this;this.children.push(n);}}
 prepend(n){n.parentElement=this;this.children.unshift(n);}
 replaceChildren(...ns){this.children=[];this.append(...ns);}
 remove(){if(this.parentElement)this.parentElement.children=this.parentElement.children.filter(n=>n!==this);this.isConnected=false;}
 setAttribute(){}
 addEventListener(event,fn){this.listeners[event]=fn;}
 get options(){return this.children;}
 querySelector(q){return this.querySelectorAll(q)[0]||null;}
 querySelectorAll(q){const all=[];const visit=n=>{for(const c of n.children){if(q.startsWith('[data-config-key=')?c.dataset.configKey===q.match(/"(.*?)"/)[1]:q==='textarea.config-json'?c.tag==='textarea'&&c.className.includes('config-json'):q==='button,p'?['button','p'].includes(c.tag):false)all.push(c);visit(c);}};visit(this);return all;}
}
const node=(...args)=>new Element(...args),cleanups=[],timers=new Set(),requests=[];
const body=node('section'),core=node('div','','fields'),coreActions=node('div','','row'),coreStatus=node('p','','plugin-save-status'),host=node('div');coreStatus.hidden=true;body.append(core,coreActions,coreStatus,host);
const schema=JSON.parse(fs.readFileSync(path.join(__dirname,'../config.schema.json')));
const sandbox={DOMException,console,document:{createTextNode:text=>node('text',text)},globalThis:{setInterval(){const id=timers.size+1;timers.add(id);return id;},clearInterval:id=>timers.delete(id)}};
vm.createContext(sandbox);vm.runInContext(fs.readFileSync(path.join(__dirname,'../web/ui.js'),'utf8').replace('export async function mount','async function mount'),sandbox);
(async()=>{
 const controller=new AbortController();
 const source={source_path:'actor.lpk',workshop_config:'config.json',costumes:{
   '7':{name:'夏装',model_path:'summer.json',mappings:{happy:{expression:'smile'}},resource_meanings:'smile:开心'}
 }};
 const savedPlugins=[{id:'luvpet',state:'disabled',config:{active_profile:'b',profiles:{a:source,b:source}}}];
 let environment={phase:'running',progress:65,message:'下载并安装 Chromium',enabled:true};
 const api=async(...args)=>{
   requests.push(args);
   if(args[0]==='/plugins'&&!args[1])return savedPlugins;
   if(args[0]==='/config')return {values:{llm:{providers:[{id:'cheap',model:'qwen-flash',roles:['auxiliary']}]}}};
   if(['environment','check_environment'].includes(args[2]?.operation))return environment;
   if(args[0].endsWith('/editor'))return {motions:{'ui_motion_body:motion_000':{}},expressions:{smile:0}};
   return {ok:true};
 };
 await sandbox.mount({host,plugin:{id:'l2d_stickers',state:'disabled',config_schema:schema,config:{active_profile:'a',profiles:{a:{costumes:{'1':{name:'衣装1',model_path:'model.json',mappings:{default:{}},resource_meanings:''}}}}}},signal:controller.signal,onCleanup:fn=>cleanups.push(fn),node,api,notice(){},state:{},assetURL:p=>'/assets/'+p,button:(text,fn,cls)=>Object.assign(node('button',text,cls),{click:fn})});
 await new Promise(setImmediate);
 assert(core.hidden);
 assert.equal(timers.size,1);
 environment={phase:'ready',progress:100,enabled:true,chromium:'130',message:'运行环境已就绪'};
 assert(coreActions.hidden);
 for(const el of [core,coreActions,coreStatus])assert.equal(el.dataset.luvpetSuppressed,'true');
 const css=fs.readFileSync(path.join(__dirname,'../web/style.css'),'utf8');
 assert(css.includes('var(--surface-alpha,.5)'));
 assert(!css.includes('#f3f6ff'));
 assert(!css.includes('#f8faff'));
 assert(css.includes('[data-plugin-id="l2d_stickers"] > .plugin-body > [data-luvpet-suppressed="true"]{display:none!important}'));
 const all=[];function walk(n){all.push(n);n.children.forEach(walk);}walk(host);
 for(const label of ['按服装分类','截图 PNG','录制 GIF','用 LLM 生成 JSON 预览'])assert(all.some(n=>n.textContent===label),label);
 await all.find(n=>n.tag==='button'&&n.textContent==='保存设置并应用').click();
 const saved=requests.find(r=>r[0]==='/plugins'&&r[1]==='PUT')[2];assert.equal(saved.config.active_profile,'a');assert.equal(saved.config.active_costume,undefined);assert.equal(saved.config.profiles.a.costumes['1'].model_path,'model.json');

 assert.equal(saved.config.profiles.a.costumes['1'].enabled,true);
 assert.equal(saved.config.mode,undefined);
 assert.equal(saved.config.profiles.a.mode,'随机');
 const mode=all.find(n=>n.tag==='select'&&n.parentElement.textContent==='衣装模式');
 const outfit=all.find(n=>n.tag==='select'&&n.parentElement.textContent==='固定衣装');
 assert(outfit.parentElement.hidden);
 mode.value='固定';mode.listeners.change();
 assert(!outfit.parentElement.hidden);
 assert.equal(outfit.value,'1');
 assert.equal(saved.config.willingness,30);
 assert.equal(saved.config.follow,true);
 assert.deepEqual(all.filter(n=>n.tag==='legend').map(n=>n.textContent),['私有设置','公共设置']);
 assert.equal(saved.config.channels.join(),'*');
 assert.equal(saved.config.conversation_whitelist,'*');
 const lines=key=>all.find(n=>n.tag==='textarea'&&n.dataset.configKey===key);
 lines('channels').value='web\nnapcatqq';
 lines('conversation_whitelist').value='web:123\n!web:456';
 assert.equal(saved.config.framing,'全身');
 assert.equal(saved.config.gif_size,384);
 assert.equal(saved.config.gif_frames,undefined);
 assert.equal(saved.config.gif_mode,'自动时长');
 assert.equal(saved.config.gif_compression,'高清');
 all.find(n=>n.tag==='select'&&n.parentElement.textContent?.startsWith('GIF 压缩等级')).value='均衡';
 assert.equal(saved.config.gif_default_duration,2);
 assert.equal(saved.config.gif_max_duration,6);
 all.find(n=>n.tag==='input'&&n.parentElement.textContent?.startsWith('GIF 帧率')).value='16';
 all.find(n=>n.tag==='select'&&n.parentElement.textContent?.startsWith('GIF 录制模式')).value='固定时长';
 assert.equal(saved.config.png_size,512);
 all.find(n=>n.tag==='select'&&n.parentElement.textContent?.startsWith('人物取景')).value='上半身';
 all.find(n=>n.tag==='input'&&n.parentElement.textContent?.startsWith('GIF 长边')).value='256';
 for(const [label,size] of [['录制 GIF',256],['截图 PNG',512]]){
   await all.find(n=>n.tag==='button'&&n.textContent===label).click();
   const preview=requests.filter(r=>r[2]?.operation==='preview').at(-1)[2];
   assert.equal(preview.framing,'上半身');
   assert.equal(preview.size,size);
    assert.equal(preview.gif_fps,label==='录制 GIF'?16:undefined);
    assert.equal(preview.gif_compression,label==='录制 GIF'?'均衡':undefined);
   assert.equal(preview.gif_mode,label==='录制 GIF'?'固定时长':undefined);
 }
 assert(requests.some(r=>r[0]==='/plugins/l2d_stickers/editor'&&r[2].operation==='catalog'));
 const click=async label=>{
   all.length=0;walk(host);
   await all.find(n=>n.tag==='button'&&n.textContent===label).click();
 };
 const original=JSON.stringify(savedPlugins);
 const mapping=host.querySelector('textarea.config-json');
 mapping.value=JSON.stringify({pending:{motion:'original'}});
 await click('从 LuvPet 导入配置');
 await click('新增「a」 · 1 件衣装');
 await click('全部新增（2）');
 assert.equal(requests.filter(r=>r[1]==='PUT').length,1);
 await click('保存设置并应用');
 const updated=requests.filter(r=>r[1]==='PUT').at(-1)[2].config;
 assert.deepEqual(Object.keys(updated.profiles),['a','a（LuvPet）','a（LuvPet 2）','b']);
 assert.equal(updated.profiles.a.costumes['1'].mappings.pending.motion,'original');
 assert.equal(updated.active_profile,'a');
 assert.equal(updated.channels.join(),'web,napcatqq');
 assert.equal(updated.conversation_whitelist,'web:123\n!web:456');
 assert.equal(updated.profiles.a.active_costume,'1');
 assert.equal(updated.profiles.a.mode,'固定');
 assert.equal(updated.profiles.b.mode,'随机');
 assert.equal(updated.profiles.b.active_costume,'7');
 assert.equal(updated.willingness,30);
 for(const name of ['a（LuvPet）','a（LuvPet 2）','b']){
   const imported=updated.profiles[name];
   assert.equal(imported.source_path,'actor.lpk');
   assert.equal(imported.workshop_config,'config.json');
   const costume=imported.costumes['7'];
   assert.equal(costume.model_path,'summer.json');
   assert.equal(costume.mappings.happy.expression,'smile');
   assert.equal(costume.resource_meanings,'smile:开心');
   assert.equal(costume.enabled,true);
 }
 assert.equal(JSON.stringify(savedPlugins),original);
 await new Promise(setImmediate);
 assert.equal(timers.size,0);
 assert(all.some(n=>n.tag==='small'&&n.textContent.includes('Chromium 130')));
 environment={phase:'running',progress:65,message:'下载并安装 Chromium',enabled:true};
 await click('重新检测并补装缺失组件');
 assert.equal(all.find(n=>n.tag==='progress').value,65);
 assert.equal(timers.size,1);
 cleanups.forEach(fn=>fn());
 assert.equal(timers.size,0);
 assert(!core.hidden);
})().catch(e=>{console.error(e);process.exitCode=1;});
