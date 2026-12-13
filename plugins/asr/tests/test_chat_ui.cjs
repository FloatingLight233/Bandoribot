const fs=require('node:fs');
const assert=require('node:assert/strict');
class Element {
  constructor(tag,text){this.tag=tag;this.textContent=text;this.children=[];this.dataset={};}
  append(...items){for(const item of items){item.parentElement=this;this.children.push(item);}}
  insertBefore(item,before){item.parentElement=this;this.children.splice(this.children.indexOf(before),0,item);}
  setAttribute(){}
  remove(){if(this.parentElement)this.parentElement.children=this.parentElement.children.filter(x=>x!==this);}
}
(async()=>{
  const composer=new Element('div'), actions=new Element('div'),send=new Element('button','发送');
  actions.append(send);composer.append(actions);
  global.document={querySelector:s=>s==='#send'?send:s==='.composer'?composer:null};
  global.window={addEventListener(){},removeEventListener(){}};
  let polling;
  global.setInterval=fn=>{polling=fn;return 1;};global.clearInterval=()=>{};
  const source=fs.readFileSync(require('node:path').join(__dirname,'../web/ui.js'),'utf8');
  const module=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
  const calls=[],cleanup=[];
  let status={active:true,dependencies:{faster_whisper:true,sounddevice:true},mode:'',partial_text:'你好',connected:false};
  const context={slot:'chat',host:new Element('div'),state:{conversation:'room',conversations:[]},
    node:(tag,text)=>new Element(tag,text),button:(text,fn)=>{const el=new Element('button',text);el.click=fn;return el;},
    api:async(path,method,data)=>{calls.push(data);if(data.operation==='start')status={...status,mode:data.mode,capture_owner:data.owner,connected:true};if(data.operation==='stop')status={...status,mode:''};return status;},
    notice:message=>{throw Error(message);},onCleanup:fn=>cleanup.push(fn)};
  await module.mount(context);
  assert.deepEqual(actions.children.map(x=>x.textContent),['语音输入','持续监听','发送']);
  assert.equal(context.host.children.length,0);
  assert.equal(composer.children[1].children[1].textContent,'实时识别：你好');
  await actions.children[0].click();
  assert(calls.some(x=>x.operation==='start'&&x.target_key==='room'&&x.mode==='manual'));
  await polling();
  assert(composer.children[1].children[0].textContent.includes('麦克风已连接'));
  await actions.children[0].click();
  assert(calls.some(x=>x.operation==='stop'&&x.submit===true));
  cleanup.forEach(fn=>fn());
  assert.deepEqual(actions.children,[send]);
  assert.equal(composer.children.length,1);
  console.log('asr chat: button placement, status, preview, capture and cleanup passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
