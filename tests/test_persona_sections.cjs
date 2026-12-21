const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(require('node:path').join(__dirname,'../core/web/app.js'),'utf8');
class Element{
  constructor(tag,text){Object.assign(this,{tag,textContent:text,children:[],dataset:{},events:{},classList:{add(){}},value:''});}
  get childNodes(){return this.children;}
  append(...nodes){for(const n of nodes){n.parentElement=this;this.children.push(n);}}
  replaceChildren(...nodes){this.children=[];this.append(...nodes);}
  setAttribute(){}
  addEventListener(name,fn){this.events[name]=fn;}
  reportValidity(){return true;}
}
const node=(tag,text)=>new Element(tag,text),all=n=>[n,...n.children.flatMap(all)];
const find=(n,text)=>all(n).find(e=>e.textContent===text);
const info={persona_mode:'legacy',files:[],unit_sets:{unitized:[],compact:[]}};
const writes=[];
const response={values:{persona:{retrieval:{algorithm:'bm25'},match_threshold:.15},memory:{
  retrieval:{algorithm:'bm25',k1:1.2,b:.75,vector_weight:.5,vector_limit:8},match_threshold:0,total_top_k:12}}};
const context={node,setTimeout,clearTimeout,state:{},notice(){},document:{createElement:node,createTextNode:t=>node('text',t),querySelector:()=>null},
  button(label,fn){const b=node('button',label);b.click=fn;return b;},
  async api(path,method,body){
    if(path==='/config'&&!method)return structuredClone(response);
    writes.push(body);
    if(path.endsWith('/transcribe'))return {units:[{type:'baseline',text:body.target}]};
    return {...info,...body,files:[]};
  }};
const lines=source.split('\n').filter(l=>/^function (field|selectField|checkField|card)\(/.test(l));
vm.runInNewContext(lines.join('\n')+source.slice(source.indexOf('const unitTypes='),source.indexOf('async function subjectsPanel')),context);
(async()=>{
  const body=node('div'),persona={id:'test',modeLabel:node('span')};
  const {sections,units}=context.personaEditorBody(body,persona,info);
  assert.deepEqual(Object.keys(sections),['legacy','unitized','compact']);
  for(const kind of ['compact','unitized']){
    sections[kind].open=true;
    assert.ok(find(sections[kind],'已保存单元'));
    await find(sections[kind],'由 LLM 转写并导入待审核单元').click();
    assert.equal(units[kind].editor.value[0].text,kind);
  }
  await find(body,'保存人设').click();
  assert.equal(writes[2].persona_mode,'legacy');
  assert.equal(writes[2].unit_sets.compact[0].text,'compact');
  assert.equal(writes[2].unit_sets.unitized[0].text,'unitized');
  assert.ok(body.children[1].open&&body.children[2].open);
  const config={persona:{embedding:{provider:'local',model:'multilingual-e5-small',threads:2}},memory:{embedding:null}};
  const view=context.embeddingPanel(config);
  const share=find(view.panel,'记忆沿用人设向量模型和 API 参数').parentElement.children[0];
  share.checked=false;share.events.change();
  const groups=view.panel.children.filter(n=>n.tag==='details');
  find(groups[1],'CPU 线程').children[0].value='6';
  view.read(config);
  assert.equal(config.persona.embedding.threads,2);
  assert.equal(config.memory.embedding.threads,6);
  share.checked=true;view.read(config);assert.equal(config.memory.embedding,null);
  const panel=context.retrievalPanel('memory',response);
  const algorithm=find(panel,'检索算法').children[0];
  algorithm.value='hybrid';algorithm.events.change();
  find(panel,'混合检索向量权重').children[0].value='0.8';
  await find(panel,'保存记忆检索设置').click();
  assert.equal(writes.at(-1).memory.retrieval.vector_weight,.8);
  assert.equal(writes.at(-1).memory.retrieval.algorithm,'hybrid');
  assert.deepEqual(writes.at(-1).persona,response.values.persona);
  response.values.persona.compact={retrieval:{...response.values.memory.retrieval,max_matches:4},
    match_threshold:.15,resident_tokens:256,unit_tokens:96,total_tokens:1200,compression_percent:60};
  const compact=context.retrievalPanel('compact',response);
  find(compact,'匹配阈值（0–1）').children[0].value='0.32';
  find(compact,'常驻目标（token）').children[0].value='160';
  await find(compact,'保存精简单元化检索与转写设置').click();
  const saved=writes.at(-1).persona;
  assert.equal(saved.compact.match_threshold,.32);
  assert.equal(saved.compact.resident_tokens,160);
  assert.equal(saved.match_threshold,.15);
  assert.deepEqual(writes.at(-1).memory,response.values.memory);
  const timers=[],requests=[];
  context.setTimeout=fn=>timers.push(fn);
  context.api=async(path,method)=>{
    requests.push([path,method]);
    const i=requests.length-1;
    return {state:['idle','downloading','ready'][i],downloaded:i*50,total:100,file:'model.onnx'};
  };
  const host=node('div'),local={value:'multilingual-e5-small'};
  const show=context.modelDownload(host,local);
  const box=host.children[0],[download,bar,message]=box.children;
  box.isConnected=true;
  show(true);await timers.shift()();
  assert.equal(download.disabled,false);
  timers.length=0;
  download.click();await timers.shift()();
  assert.equal(requests[1][1],'POST');
  assert.equal(bar.value,50);
  assert.equal(download.disabled,true);
  await timers.shift()();
  assert.match(message.textContent,/100%/);
  assert.equal(timers.length,0);
  show(false);assert.equal(box.hidden,true);
})().catch(e=>{console.error(e);process.exitCode=1;});
