const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
class Element {
 constructor(tag,text){this.tag=tag;this.textContent=text;this.children=[];this.dataset={};this.value='';this.isConnected=true;}
 append(...nodes){this.children.push(...nodes);}
 prepend(n){this.children.unshift(n);}
 replaceChildren(...nodes){this.children=nodes;}
 setAttribute(){}
 addEventListener(){}
 get options(){return this.children;}
}
const body=new Element('body');
const host={querySelector(selector){assert.equal(selector,'[data-plugin-id="asr"] .plugin-body');return body;}};
const status={active:false,dependencies:{sounddevice:false,faster_whisper:false},test_results:[],mode:'',paused:false,job:{state:'idle'},playbacks:[]};
const sandbox={crypto:{randomUUID:()=> 'browser'},window:{addEventListener(){}},
 setInterval(){return 1;},clearInterval(){},notice(){},
 node:(tag,text)=>new Element(tag,text),card:()=>new Element('section'),
 button:(text,fn)=>Object.assign(new Element('button',text),{click:fn}),
 views:{async plugins(){},async chat(){}},
 api:async(path)=>path==='/plugins'?[{id:'asr',config:{device:-1}}]:path==='/conversations'?[]:status};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync('plugins/asr/web/ui.js','utf8').replace('export async function mount','async function mount'),sandbox);
(async()=>{
 await sandbox.mount({...sandbox,host:body,slot:'settings',onCleanup(){},state:{page:'plugins'}});
 await new Promise(setImmediate);
 assert.equal(body.children[0].dataset.asrPanel,'true');
 const all=[];function walk(n){all.push(n);n.children?.forEach(walk);}walk(body);
 const labels=all.map(n=>n.textContent);
 assert(labels.includes('一键安装依赖'));
 assert(labels.includes('开始录音转文字测试'));
 assert(labels.includes('开始持续监听转文字测试'));
 assert(all.some(n=>n.tag==='textarea'&&n.readOnly));
 console.log('ASR panel mounts inside its plugin card; both test modes remain visible without dependencies.');
})().catch(e=>{console.error(e);process.exitCode=1;});
