// Exercise actual page rendering and saves without starting plugins or network services.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
class Element {
  constructor(tag,text='',cls=''){this.tag=tag;this.text=text??'';this.className=cls;this.children=[];this.dataset={};this.attributes={};}
  append(...items){for(const item of items){item.parentElement=this;this.children.push(item);}}
  prepend(item){item.parentElement=this;this.children.unshift(item);}
  setAttribute(key,value){this.attributes[key]=value;}
  addEventListener(){}
  get classList(){return {add:(name)=>{if(!this.className.split(' ').includes(name))this.className+=' '+name;},toggle:(name,on)=>{const classes=new Set(this.className.split(' ').filter(Boolean));on?classes.add(name):classes.delete(name);this.className=[...classes].join(' ');}};}
  querySelectorAll(selector){const all=this.children.flatMap(c=>[c,...c.querySelectorAll(selector)]);return all.filter(c=>selector==='[data-proactive-mode]'?c.dataset.proactiveMode!==undefined:c.tag===selector);}
  querySelector(selector){return this.querySelectorAll(selector)[0];}
  set textContent(text){this.text=text;this.children=[];}
}
const node=(...args)=>new Element(...args);
function card(title,description){const c=node('div',undefined,'card');c.append(node('h2',title),node('p',description));return c;}
function button(label,fn,cls=''){const b=node('button',label,cls);b.click=fn;return b;}
function field(parent,label,value,type='text'){const l=node('label',label),i=node('input');i.value=String(value);i.type=type;l.append(i);parent.append(l);return i;}
function selectField(parent,label,options,value){const i=field(parent,label,value);i.options=options;return i;}
function checkField(parent,label,value){const i=field(parent,label,'','checkbox');i.checked=!!value;return i;}
const root=path.resolve(__dirname,'..');
const schema=JSON.parse(fs.readFileSync(path.join(root,'core/config/config.schema.json'),'utf8')).properties.proactive;
function defaults(s){return s.type==='object'?Object.fromEntries(Object.entries(s.properties).map(([k,v])=>[k,defaults(v)])):structuredClone(s.default);}
let config={proactive:defaults(schema)};config.proactive.release_mode='rules';
const state={};
const context={state,views:{},node,card,button,field,checkField,selectField,notice(){},structuredClone,
  api:async(url,method='GET',data)=>{if(url==='/conversations')return [];if(method==='PUT'){config=structuredClone(data);return {};}return {values:structuredClone(config),schema:{properties:{proactive:schema}}};}};
vm.createContext(context);
const source=fs.readFileSync(path.join(root,'core/web/app.js'),'utf8');
vm.runInContext(source.slice(source.indexOf('async function ruleScoringPanel'),source.indexOf('views.summaries=')),context);
function byText(parent,tag,text){return parent.querySelectorAll(tag).find(n=>n.text===text);}
(async()=>{
  const host=node('div');await context.views.proactive(host);
  const [nav,general,rules,planner]=host.children;
  assert.deepEqual(nav.children.map(b=>b.text),['通用设置','规则开口','LLM planner']);
  assert.equal(rules.hidden,false);assert.equal(general.hidden,true);assert.equal(planner.hidden,true);
  assert.ok(rules.className.includes('proactive-panel'));
  assert.equal(byText(general,'label','planner 模型类型'),undefined);
  assert.equal(byText(planner,'label','基础分'),undefined);
  assert.equal(byText(rules,'label','planner 模型类型'),undefined);
  await nav.children[2].click();assert.equal(planner.hidden,false);assert.equal(rules.hidden,true);
  byText(planner,'label','planner 模型类型').children[0].value='main';
  await byText(planner,'button','保存 planner 设置').click();assert.equal(config.proactive.planner_role,'main');
  await nav.children[1].click();byText(rules,'label','基础分').children[0].value='61';
  await byText(rules,'button','保存评分与词库').click();assert.equal(config.proactive.rule_scoring.base_score,61);
  assert.equal(config.proactive.planner_role,'main');
  await nav.children[0].click();assert.equal(general.hidden,false);assert.equal(rules.hidden,true);assert.equal(planner.hidden,true);
  await byText(general,'button','保存通用设置').click();assert.equal(config.proactive.rule_scoring.base_score,61);assert.equal(config.proactive.planner_role,'main');
  assert.ok(!source.slice(0,source.indexOf('function node(')).includes("rule_scoring:'规则开口评分'"));
  console.log('Proactive tabs, visibility and independent saves passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
