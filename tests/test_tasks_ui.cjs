// Render the actual task page and exercise generic/timed details and versioned writes.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
class Element{
 constructor(tag,text='',cls=''){this.tag=tag;this.text=text??'';this.className=cls;this.children=[];this.attributes={};this.events={};}
 append(...items){this.children.push(...items);}
 replaceChildren(...items){this.children=items;}
 setAttribute(k,v){this.attributes[k]=v;}
 addEventListener(k,fn){this.events[k]=fn;}
 get childNodes(){return this.children;}
}
const node=(...args)=>new Element(...args),host=node('div');
function field(p,label,value){const l=node('label',label),i=node('input');i.value=String(value);l.append(i);p.append(l);return i;}
function selectField(p,label,options,value){return field(p,label,value);}
function card(t,d){const c=node('div',undefined,'card');c.append(node('h2',t),node('p',d));return c;}
function button(t,fn){const b=node('button',t);b.click=fn;return b;}
const target={tenant_id:'default',channel_id:'web',conversation_type:'private',conversation_id:'private:r',thread_id:null};
const timed={id:'timed',title:'提醒',source_tool:'scheduled',task_type:'scheduled',creator:'web:alice',target,state:'active',version:3,next_run:123,remaining:2,controls:['pause','resume','cancel','update'],payload:{count:3,interval_min_s:5,interval_max_s:5,actions:[]},runs:[{slot:0,state:'success',due:100,actions:[{action_id:'a',attempt:1,state:'success',result:{turn_id:'trace1'}}],result:{}}]};
const generic={id:'generic',title:'导出',source_tool:'task:demo:export',task_type:'task:demo:export',creator:'web:alice',target,state:'active',version:1,next_run:null,remaining:null,controls:['cancel'],payload:{data:{}},runs:[]};
let writes=[];const state={};
const api=async(url,method='GET',body)=>{
 if(method!=='GET'){writes.push({url,body});return {};}
 if(url==='/tasks')return structuredClone([timed,generic]);
 if(url==='/tasks/timed')return structuredClone(timed);
 if(url==='/tasks/generic')return structuredClone(generic);
 if(url==='/task-settings')return {admins:[],timezone:'Asia/Shanghai',random_min_s:1,random_max_s:86400,poll_s:.5,max_active:32};
 if(url==='/conversations')return [{key:JSON.stringify(Object.values(target)),title:'会话'}];
 throw Error(url);
};
const context={views:{},api,state,node,card,field,selectField,button,notice(){},crypto:{randomUUID:()=> 'op-id'},location:{hash:''}};
vm.createContext(context);vm.runInContext(fs.readFileSync(path.join(__dirname,'../core/web/tasks.js'),'utf8'),context);
const all=e=>[e,...e.children.flatMap(all)];
(async()=>{
 await context.views.tasks(host);
 assert.ok(all(host).some(e=>e.text==='导出 · 进行中'));
 const details=all(host).filter(e=>e.text==='计划与执行详情');
 await details[1].click();
 const genericCard=all(host).find(e=>e.tag==='h2'&&e.text.startsWith('导出')).text;
 assert.ok(genericCard);
 assert.equal(all(host).filter(e=>e.tag==='button'&&e.text==='暂停').length,0);
 await details[0].click();
 const trace=all(host).find(e=>e.tag==='button'&&e.text==='查看 trace');await trace.click();
 assert.equal(state.trace,'trace1');assert.equal(context.location.hash,'trace');
 await all(host).find(e=>e.tag==='button'&&e.text==='暂停').click();
 assert.equal(writes[0].url,'/tasks/timed');assert.equal(writes[0].body.expected_version,3);
 assert.equal(writes[0].body.operation,'pause');assert.equal(writes[0].body.operation_id,'op-id');
 console.log('Task management page checks passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
