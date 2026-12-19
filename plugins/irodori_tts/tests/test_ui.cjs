const fs=require('fs'),path=require('path'),assert=require('assert');
class Element{constructor(tag,text){this.tag=tag;this.textContent=text;this.children=[];this.value='';this.events={};this.dataset={};this.hidden=false;}get value(){return this._value;}set value(value){this._value=String(value);}get parentElement(){return this.parent;}get classList(){return {contains:name=>(this.className||'').split(' ').includes(name)};}append(...xs){for(const x of xs){this.children.push(x);if(x&&typeof x==='object')x.parent=this;}if(this.tag==='select'&&!this.value&&xs[0])this.value=xs[0].value;}replaceChildren(){this.children=[];this.value='';}remove(){this.parent.children=this.parent.children.filter(x=>x!==this);}addEventListener(n,f){this.events[n]=f;}setAttribute(){}removeAttribute(k){delete this[k];}}
function node(tag,text,cls){const e=new Element(tag,text);e.className=cls;return e;}
function button(label,fn){const e=node('button',label);e.click=fn;return e;}
function all(e){return [e,...e.children.filter(x=>x instanceof Element).flatMap(all)];}
Element.prototype.querySelector=function(q){return all(this).find(e=>e.dataset.configKey===q.split('"')[1]);};
const source=fs.readFileSync(path.join(__dirname,'../web/ui.js'),'utf8');
const schema=JSON.parse(fs.readFileSync(path.join(__dirname,'../config.schema.json')));
(async()=>{
  const ui=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
  const body=node('div'),host=node('div'),original=node('div',undefined,'fields');
  body.append(host,original);
  let saved;const cleanups=[],operations=[];
  const config=Object.fromEntries(Object.entries(schema.properties).map(([k,d])=>[k,d.default]));
  ui.mount({host,plugin:{id:'irodori_tts',state:'disabled',config_schema:schema,config},
    node,button,signal:{aborted:false},onCleanup:fn=>cleanups.push(fn),assetURL:file=>file,
    editor:async(op,data)=>{operations.push([op,data.device]);return op==='install'?{running:true,message:'下载 torch',downloaded:12500000,total:50000000}:{running:false,message:'ok'};},
    notice:()=>{},api:async(path,method,body)=>{saved=body.config;}});
  const find=label=>all(host).find(e=>e.textContent===label);
  const field=key=>all(host).find(e=>e.dataset.configKey===key);
  assert(original.hidden);
  await find('补全环境').click();
  assert.deepEqual(operations,[['status','cuda'],['install','cuda']]);
  const bar=all(host).find(e=>e.tag==='progress');
  assert.equal(bar.max,50000000);
  assert.equal(bar.value,12500000);
  assert(!bar.hidden);
  assert(find('下载 torch 12.5 / 50.0 MB · 25.0%'));
  assert(!field('python'));
  for(const k of ['groups','users']){
    assert.equal(field(k).tag,'textarea');
    field(k).value='123\n456';
  }
  assert(field('merged').parent.hidden);
  field('weights').value='合并';field('weights').events.change();
  assert(field('lora').parent.hidden&&!field('merged').parent.hidden);
  field('engine').value='RSVK';field('engine').events.change();
  for(const key of ['weights','lora','device','cuda_graph','fast_load','codec_precision','model_precision'])
    assert(field(key).parent.hidden,key);
  for(const key of ['rust','rust_backend','rust_device','rust_precision','rust_weights','base','port'])
    assert(!field(key).parent.hidden,key);
  assert(find('补全环境').hidden);
  field('rust_weights').value='合并';field('rust_weights').events.change();
  assert(!field('merged').parent.hidden&&field('base').parent.hidden);
  field('engine').value='原版';field('engine').events.change();
  assert(!field('weights').parent.hidden&&field('weights').value==='合并');
  const picker=field('root').parent.children.find(x=>x.webkitdirectory);
  picker.files=[{webkitRelativePath:'project/file'}];picker.onchange();
  assert.equal(field('root').value,'project');
  find('新增配置').click();
  const row=all(host).filter(e=>e.tag==='details').at(-1);
  row.children[1].children[0].value='P';row.children[1].children[0].events.input();
  await find('保存设置').click();
  assert.equal(saved.active,'P');
  assert.equal(saved.users,'123\n456');
  assert.equal(saved.groups,'123\n456');
  assert.equal(saved.profiles['默认'].weights,'合并');
  assert(!('num_steps' in saved.profiles.P));
  assert.equal(saved.num_steps,24);
  assert.equal(saved.seed,'');
  assert.equal(saved.pitch_check,false);
  field('seed').value='0';
  field('pitch_check').checked=true;
  row.children.at(-1).click();
  await find('保存设置').click();
  assert.equal(saved.active,'默认');
  assert.equal(saved.seed,0);
  assert.equal(saved.pitch_check,true);
  assert.equal(Object.keys(saved.profiles).length,1);
  cleanups.reverse().forEach(fn=>fn());assert(!original.hidden);
  console.log('Irodori UI passed');
})().catch(err=>{console.error(err.message);process.exitCode=1;});

