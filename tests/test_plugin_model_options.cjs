const assert=require('node:assert/strict');
const test=require('node:test');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../core/web/app.js'),'utf8');
const context={};
vm.runInNewContext(source.slice(source.indexOf('function pluginModelOptions('),source.indexOf('function card(')),context);
test('reads every provider from config API values envelope',()=>{
 const response={values:{llm:{providers:[{id:'ds',model:'deepseek-chat'},{id:'other',model:'another-model'}]},aux:{planner:'ds'}}};
 const options=context.pluginModelOptions(response,'other');
 assert.equal(options.length,3);
 assert.equal(options[1].value,'ds');assert.equal(options[2].value,'other');
 assert.match(options[0].label,/ds/);
 assert.ok(source.includes('pluginModelOptions(pluginConfig,value)'));
 assert.ok(source.includes("const pluginConfig=await api('/config')"));
});
test('empty routes and removed provider remain understandable',()=>{
 const options=context.pluginModelOptions({values:{llm:{providers:[]},aux:{planner:''}}},'deleted');
 assert.equal(options[0].label,'跟随核心默认模型路由');
 assert.equal(options[1].value,'deleted');assert.match(options[1].label,/已不可用/);
});
