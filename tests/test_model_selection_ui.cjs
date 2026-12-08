const assert=require('node:assert/strict');
const test=require('node:test');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const appSource=fs.readFileSync(path.join(__dirname,'../core/web/app.js'),'utf8');
const memorySource=fs.readFileSync(path.join(__dirname,'../core/web/memory.js'),'utf8');
const context={};
vm.runInNewContext(appSource.slice(appSource.indexOf('function providerChoiceOptions('),appSource.indexOf('function personaCreateForm(')),context);

const plain=value=>JSON.parse(JSON.stringify(value));

test('provider choices keep an explicit auto option and every provider',()=>{
  const options=plain(context.providerChoiceOptions({llm:{providers:[{id:'main',model:'deepseek-chat'},{id:'helper',model:''}]}},'自动（使用列表第一个提供商）','main'));
  assert.equal(options[0].value,'');
  assert.equal(options[0].label,'自动（使用列表第一个提供商）');
  assert.deepEqual(options.slice(1).map(o=>o.value),['main','helper']);
  assert.match(options[1].label,/deepseek-chat/);
  assert.match(options[2].label,/未命名模型/);
});

test('a deleted provider selection is shown as invalid instead of silently lost',()=>{
  const options=plain(context.providerChoiceOptions({llm:{providers:[{id:'main',model:'m'}]}},'跟随核心模型','gone'));
  assert.equal(options.at(-1).value,'gone');
  assert.match(options.at(-1).label,/不存在/);
});

test('core config page selects and saves the core model',()=>{
  assert.ok(appSource.includes("'核心模型（主对话）'"));
  assert.ok(appSource.includes('next.llm.primary=core.value'));
  assert.ok(appSource.includes("if(core.value===refs.id.value.trim())core.value=''"));
  assert.match(appSource,/next\.llm\?\.primary&&!next\.llm\.providers\?\.some/);
});

test('memory page exposes separate extraction and draft models',()=>{
  assert.ok(memorySource.includes("'记忆抽取模型'"));
  assert.ok(memorySource.includes("'自然语言生成草稿模型'"));
  assert.ok(memorySource.includes('next.aux.extract=extract.value'));
  assert.ok(memorySource.includes('next.aux.compose=compose.value'));
  assert.ok(memorySource.includes("providerChoiceOptions(values,'跟随核心模型'"));
  assert.ok(memorySource.indexOf("'记忆抽取模型'")<memorySource.indexOf("'自然语言生成草稿模型'"));
});
