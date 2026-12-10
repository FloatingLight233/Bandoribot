const assert=require('node:assert/strict');
const test=require('node:test');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../core/web/app.js'),'utf8');
const context={};
vm.runInNewContext(source.slice(source.indexOf('function readProvider('),source.indexOf('function personaCreateForm(')),context);

function refs(values){
  return Object.fromEntries(Object.entries(values).map(([key,value])=>[key,{value}]));
}
function card(values,checked=false){
  return {refs:refs(values),clearKey:{checked}};
}

test('reads the unsaved form values and keeps the saved key by default',()=>{
  const provider=context.readProvider(card({id:' ds ',model:' deepseek-chat ',base_url:' https://api.deepseek.com/v1 ',key_env:'',api_key:''}));
  assert.deepEqual(JSON.parse(JSON.stringify(provider)),{id:'ds',model:'deepseek-chat',base_url:'https://api.deepseek.com/v1',key_env:'',api_key:'',clear_api_key:false});
  assert.ok(source.includes("api('/providers/test','POST',body)"));
});

test('a typed key is sent and clear flag is false',()=>{
  const provider=context.readProvider(card({id:'p',model:'m',base_url:'https://x.example/v1',key_env:'',api_key:' sk-new '},true));
  assert.equal(provider.api_key,'sk-new');
  assert.equal(provider.clear_api_key,false);
});

test('clear only applies when the key field is empty',()=>{
  const provider=context.readProvider(card({id:'p',model:'m',base_url:'https://x.example/v1',key_env:'',api_key:''},true));
  assert.equal(provider.clear_api_key,true);
  assert.equal(provider.api_key,'');
});

test('summarises availability, latency, tokens and speed',()=>{
  const text=context.providerProbeSummary({ok:true,first_token_ms:412.6,total_ms:2310.4,completion_tokens:180,tokens_per_second:77.91,overall_tokens_per_second:77.9});
  assert.match(text,/可用/);
  assert.match(text,/首字延迟 413 ms/);
  assert.match(text,/总耗时 2310 ms/);
  assert.match(text,/输出 180 Token/);
  assert.match(text,/77\.91 Token\/s/);
  assert.match(text,/端到端 77\.90 Token\/s/);
});

test('never invents token speed without server usage',()=>{
  const text=context.providerProbeSummary({ok:true,first_token_ms:100,total_ms:900,completion_tokens:null,tokens_per_second:null});
  assert.match(text,/提供商未返回输出 Token 用量/);
  assert.doesNotMatch(text,/Token\/s。/);
});

test('reports failure without claiming availability',()=>{
  const text=context.providerProbeSummary({ok:false,category:'http_401',error:'提供商返回 HTTP 401，请检查 API Key。'});
  assert.match(text,/^测试失败：/);
  assert.match(text,/HTTP 401/);
  assert.doesNotMatch(text,/可用 ·/);
});

test('config page exposes a per-provider test action',()=>{
  assert.ok(source.includes('测试可用性与 Token 速度'));
  assert.ok(source.includes('正在测试…'));
  assert.ok(source.indexOf("button('测试可用性与 Token 速度'")<source.indexOf('移除此提供商'));
});
