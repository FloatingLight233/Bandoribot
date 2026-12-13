const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
class Element{
 constructor(tag,text,cls=''){this.tag=tag;this.textContent=text;this.className=cls;this.children=[];this.dataset={};this.value='';this.isConnected=true;this.hidden=false;this.listeners={};this.classList={contains:n=>this.className.split(' ').includes(n)};}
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
 const api=async(...args)=>{requests.push(args);if(args[0]==='/config')return {values:{llm:{providers:[{id:'cheap',model:'qwen-flash',roles:['auxiliary']}]}}};if(args[0]==='/channels')return ['web'];if(args[0].endsWith('/editor'))return {motions:{'ui_motion_body:motion_000':{}},expressions:{smile:0}};return {ok:true};};
 await sandbox.mount({host,plugin:{id:'luvpet',state:'disabled',config_schema:schema,config:{active_profile:'a',active_costume:'1',profiles:{a:{costumes:{'1':{name:'衣装1',model_path:'model.json',mappings:{default:{}},resource_meanings:''}}}}}},signal:controller.signal,onCleanup:fn=>cleanups.push(fn),node,api,notice(){},state:{},assetURL:p=>'/assets/'+p,button:(text,fn,cls)=>Object.assign(node('button',text,cls),{click:fn})});
 await new Promise(setImmediate);
 assert(core.hidden);
 assert(coreActions.hidden);
 for(const el of [core,coreActions,coreStatus])assert.equal(el.dataset.luvpetSuppressed,'true');
 const css=fs.readFileSync(path.join(__dirname,'../web/style.css'),'utf8');
 assert(css.includes('var(--surface-alpha,.5)'));
 assert(!css.includes('#f3f6ff'));
 assert(!css.includes('#f8faff'));
 assert(css.includes('[data-plugin-id="luvpet"] > .plugin-body > [data-luvpet-suppressed="true"]{display:none!important}'));
 const all=[];function walk(n){all.push(n);n.children.forEach(walk);}walk(host);
 for(const label of ['按服装分类','测试所选动作','测试所选表情','测试说话（文字＋音频）','用 LLM 生成 JSON 预览'])assert(all.some(n=>n.textContent===label),label);
 await all.find(n=>n.tag==='button'&&n.textContent==='保存设置并应用').click();
 const saved=requests.find(r=>r[0]==='/plugins'&&r[1]==='PUT')[2];assert.equal(saved.config.active_profile,'a');assert.equal(saved.config.active_costume,'1');assert.equal(saved.config.profiles.a.costumes['1'].model_path,'model.json');
 // Add another profile, then delete the current original profile.
 const nodes=()=>{const out=[];const visit=n=>{out.push(n);n.children.forEach(visit);};visit(host);return out;};
 const save=()=>nodes().find(n=>n.tag==='button'&&n.textContent==='保存设置并应用').click();
 const latest=()=>requests.filter(r=>r[0]==='/plugins'&&r[1]==='PUT').at(-1)[2].config;
 const profileSelect=()=>nodes().find(n=>n.tag==='select'&&n.parentElement.textContent==='当前使用的配置');
 const outfitSelect=()=>nodes().find(n=>n.tag==='select'&&n.parentElement.textContent==='当前使用的服装');
 await nodes().find(n=>n.tag==='button'&&n.textContent==='新增配置').click();
 let other=profileSelect().value;
 await nodes().filter(n=>n.tag==='button'&&n.textContent==='删除配置').at(-1).click();
 assert.notEqual(profileSelect().value,other);
 assert.equal(outfitSelect().value,'1'); // active deletion falls back to the remaining costume
 await save();assert.equal(latest().active_profile,'a');
 await nodes().find(n=>n.tag==='button'&&n.textContent==='新增配置').click();
 other=profileSelect().value;
 await nodes().find(n=>n.tag==='button'&&n.textContent==='删除配置').click();
 assert.equal(profileSelect().value,other); // deleting an unselected profile preserves selection
 await save();assert(!Object.hasOwn(latest().profiles,'a'));
 assert.equal(Object.keys(latest().profiles).length,1);
 await nodes().find(n=>n.tag==='button'&&n.textContent==='删除配置').click();
 assert.equal(profileSelect().value,'');assert.equal(outfitSelect().value,'');
 await save();assert.equal(Object.keys(latest().profiles).length,0);
 assert.equal(latest().active_profile,'');assert.equal(latest().active_costume,'');
 await nodes().find(n=>n.tag==='button'&&n.textContent==='新增配置').click();
 await save();assert.equal(Object.keys(latest().profiles).length,1);

 controller.abort();cleanups.reverse().forEach(fn=>fn());assert(!core.hidden);assert(!coreActions.hidden);assert(coreStatus.hidden);for(const el of [core,coreActions,coreStatus])assert.equal(el.dataset.luvpetSuppressed,undefined);assert.equal(timers.size,0);
 console.log('LuvPet extension mounts without core globals, saves costume configuration and cleans up.');
})().catch(e=>{console.error(e);process.exitCode=1;});
