const fs=require('fs'),path=require('path'),assert=require('assert');
class Element{constructor(tag,text){this.tag=tag;this.textContent=text;this.children=[];this.value='';this.events={};this.dataset={};this.hidden=false;}get value(){return this._value;}set value(value){this._value=String(value);}get parentElement(){return this.parent;}get classList(){return {contains:name=>(this.className||'').split(' ').includes(name)};}append(...xs){for(const x of xs){this.children.push(x);if(x&&typeof x==='object')x.parent=this;}if(this.tag==='select'&&!this.value&&xs[0])this.value=xs[0].value;}replaceChildren(){this.children=[];this.value='';}remove(){this.parent.children=this.parent.children.filter(x=>x!==this);}addEventListener(n,f){this.events[n]=f;}setAttribute(){}}
function node(tag,text,cls){const e=new Element(tag,text);e.className=cls;return e;}
function field(parent,label,value){const e=node('input');e.label=label;e.value=value??'';parent.append(e);return e;}
function selectField(parent,label,options,value){const e=node('select');e.value=value||'';parent.append(e);return e;}
function button(label,fn){const e=node('button',label);e.click=fn;return e;}
function schemaField(parent,key,definition,value,p,readers){const e=field(parent,key,value);readers.push({path:p,read:()=>e.value});}
const source=fs.readFileSync(path.join(__dirname,'../web/ui.js'),'utf8');eval(source.slice(source.indexOf('  function namedProfileEditor('),source.indexOf('  const readers=[],fields=',source.indexOf('  function namedProfileEditor('))));
const schema=JSON.parse(fs.readFileSync(path.join(__dirname,'../config.schema.json')));
const fields=Object.keys(schema.properties.voice_profiles.additionalProperties.properties);
const profile={gpt_weights_path:'a.ckpt',sovits_weights_path:'a.pth',ref_audio_path:'ref.wav',prompt_text:'hello',prompt_lang:'en'};
function setup(values){const parent=node('div'),readers=[];schemaFields(parent,schema,values,readers);return {parent,readers,box:parent.children[0]};}
let {parent,readers,box}=setup({active_profile:'B',voice_profiles:{A:profile,B:{...profile,prompt_text:'world'}}});
assert.equal(readValues(readers).active_profile,'B');assert.equal(readValues(readers).voice_profiles.B.prompt_text,'world');
// Old fields have no standalone input outside the named configuration manager.
for(const child of parent.children.slice(1)){assert(!fields.includes(child.label));}
const active=box.children[2],list=box.children[3];assert.equal(list.children.length,2);
box.children[4].click();assert.equal(Object.keys(readValues(readers).voice_profiles).length,3);assert.equal(readValues(readers).active_profile,'新配置');
const added=list.children[2];added.children[1].value='C';added.children[1].events.input();assert.equal(readValues(readers).active_profile,'C');
added.children[2].children[3].value='updated';assert.equal(readValues(readers).voice_profiles.C.prompt_text,'updated');
added.children[3].click();assert.equal(Object.keys(readValues(readers).voice_profiles).length,2);assert.equal(readValues(readers).active_profile,'A');
active.value='2';active.events.change();assert.equal(readValues(readers).active_profile,'B');assert(list.children[1].open);
list.children[1].children[1].value='A';assert.throws(()=>readValues(readers),/重复/);
const fresh=setup({active_profile:'',voice_profiles:{}});assert.equal(readValues(fresh.readers).voice_profiles['默认配置'].prompt_text,'');
assert(!Object.hasOwn(readValues(fresh.readers),'prompt_text'));
assert.throws(()=>fresh.box.children[3].children[0].children[3].click(),/至少保留/);
console.log('Named profiles: selection, CRUD and validation passed');


(async()=>{
  const module=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
  const body=node('div'),host=node('div'),coreFields=node('div',undefined,'fields'),coreActions=node('div',undefined,'row'),coreStatus=node('p',undefined,'plugin-save-status');
  body.append(host,coreFields,coreActions,coreStatus);
  const cleanups=[],calls=[];
  const config=Object.fromEntries(Object.entries(schema.properties).map(([k,d])=>[k,d.default]));
  config.voice_profiles={'默认配置':profile};
  module.mount({host,plugin:{id:'gptsovits_voice',state:'disabled',config_schema:schema,config},
    node,button,signal:{aborted:false},onCleanup:fn=>cleanups.push(fn),assetURL:file=>'/assets/'+file,
    notice:()=>{},api:async(...args)=>{calls.push(args);}});
  assert(coreFields.hidden&&coreActions.hidden&&coreStatus.hidden);
  function all(e){return [e,...e.children.filter(x=>x instanceof Element).flatMap(all)];}
  const save=all(host).find(e=>e.tag==='button'&&e.textContent==='保存设置并应用');
  await save.click();
  assert.equal(calls[0][0],'/plugins');assert.equal(calls[0][1],'PUT');
  assert.equal(calls[0][2].enabled,false);
  assert.deepEqual(calls[0][2].config.voice_profiles['默认配置'],profile);
  assert.equal(calls[0][2].config.active_profile,'默认配置');
  for(const cleanup of cleanups)cleanup();
  assert(!coreFields.hidden&&!coreActions.hidden&&!coreStatus.hidden);
  console.log('Plugin UI mount, save and cleanup passed');
})().catch(e=>{console.error(e.message);process.exitCode=1;});
