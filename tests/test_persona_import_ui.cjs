const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../core/web/app.js'), 'utf8');

class Element {
  constructor(tag, text) { this.tag=tag;this.textContent=text;this.children=[];this.attrs={};this.value='';this.listeners={}; }
  get childNodes(){ return this.children; }
  append(...items){for(const item of items){item.parent=this;this.children.push(item);}}
  replaceChildren(...items){this.children=[];this.append(...items);}
  setAttribute(k,v){this.attrs[k]=v;}
  addEventListener(k,fn){this.listeners[k]=fn;}
  before(item){item.parent=this.parent;this.parent.children.splice(this.parent.children.indexOf(this),0,item);}
  all(){return [this,...this.children.flatMap(c=>c.all())];}
  querySelector(selector){return this.all().find(c=>selector.includes('data-persona-import-count')?'data-persona-import-count' in c.attrs:c.attrs['aria-label']==='待转写的人设文本');}
}

test('import stays available after consecutive imports and saving, with source and count retained',async()=>{
  const body=new Element('div');
  const info={files:[],units:[],persona_mode:'legacy'};
  let savedUnits=[],imports=0,renders=0;
  const context={
    state:{dirty:false},
    node:(tag,text)=>new Element(tag,text),
    card:(title)=>new Element('card',title),
    field:(parent,label,value)=>{const input=new Element('input');input.value=String(value);input.label=label;parent.append(input);return input;},
    selectField:(parent,label,options,value)=>{const input=new Element('select');input.value=value;parent.append(input);return input;},
    button:(label,fn)=>{const b=new Element('button',label);b.click=fn;return b;},
    unitEditor:(holder,units)=>{const drafts=[...units];return {get value(){return drafts;},addDrafts(items){drafts.push(...items);}};},
    notice:()=>{},render:async()=>{renders++;},encodeURIComponent,
    api:async(url,method,data)=>{
      if(url.endsWith('/transcribe'))return {units:[{id:'import-'+(++imports),type:'baseline',text:data.text}]};
      assert.equal(method,'PUT');savedUnits=data.units;return {...info,units:savedUnits};
    },
  };
  vm.runInNewContext(source.slice(source.indexOf('function personaEditorBody('),source.indexOf('async function subjectsPanel(')),context);
  context.personaEditorBody(body,{id:'test'},info);
  const button=label=>body.all().find(c=>c.tag==='button'&&c.textContent===label);
  const input=()=>body.querySelector('[aria-label="待转写的人设文本"]');
  const count=()=>body.querySelector('[data-persona-import-count]');
  input().value='persona source';count().value='1';
  const importLabel='由 LLM 转写并导入待审核单元';
  await button(importLabel).click();
  await button(importLabel).click();
  assert.equal(imports,2);
  await button('保存人格').click();
  assert.equal(renders,0);
  assert.equal(savedUnits.length,2);
  assert.equal(input().value,'persona source');
  assert.equal(count().value,'1');
  assert.ok(button(importLabel));
  await button(importLabel).click();
  await button('保存人格').click();
  assert.equal(savedUnits.length,3);
});
