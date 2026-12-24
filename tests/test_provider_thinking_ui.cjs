const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
class Element{
  constructor(tag,text=''){this.tag=tag;this.textContent=text??'';this.children=[];this.events={};this.value='';this.checked=false;}
  append(...children){this.children.push(...children);}
  replaceChildren(...children){this.children=children;}
  setAttribute(){}
  addEventListener(name,fn){this.events[name]=fn;}
}
const node=(tag,text)=>new Element(tag,text),list=node('div'),writes=[];
const context={node,list,state:{},document:{createTextNode:t=>node('text',t)},timeout:{value:'30'},core:{value:''},
  field(parent,label,value){const input=node('input');input.value=value;parent.append(input);return input;},
  switchField(parent,label,value){const input=node('input');input.textContent=label;input.checked=!!value;parent.append(input);return input;},
  button(text,click){const b=node('button',text);b.click=click;return b;},
  async api(url,method,body){writes.push({url,body});return {ok:true};},
  providerProbeSummary(){return 'tested';}
};
const source=fs.readFileSync(path.join(__dirname,'../core/web/app.js'),'utf8');
const read=source.slice(source.indexOf('function readProvider('),source.indexOf('function providerProbeSummary('));
const render=source.slice(source.indexOf('  function provider(p){'),source.indexOf('  values.llm.providers.forEach(provider);'));
vm.createContext(context);vm.runInContext(read+render,context);
const all=e=>[e,...e.children.flatMap(all)];
(async()=>{
  context.provider({id:'legacy',model:'m',base_url:'https://test.invalid/v1'});
  context.provider({id:'off',model:'m',base_url:'https://test.invalid/v1',thinking_enabled:false,thinking_parameter:'thinking'});
  const [legacy,off]=list.children;
  context.searchList=node('div');
  context.provider({id:'web',roles:['search'],model:'deepseek-flash'});
  const [web]=context.searchList.children;
  assert.equal(list.children.length,2);
  assert.equal(web.roleInputs,undefined);
  assert.equal(web.nativeSearch,undefined);
  assert.equal(web.multimodal,undefined);
  assert.deepEqual([...context.readProvider(web).roles],['search']);
  legacy.nativeSearch.checked=true;
  assert.equal(context.readProvider(legacy).native_search,true);
  assert.deepEqual([...context.readProvider(legacy).roles],['main','auxiliary']);
  assert.equal(legacy.thinking.indeterminate,true);
  assert.equal(legacy.thinkingStatus.textContent,'接口默认');
  assert.ok(!('thinking_enabled' in context.readProvider(legacy)));
  assert.equal(context.readProvider(off).thinking_enabled,false);
  legacy.thinking.checked=true;legacy.thinking.events.change();
  assert.equal(context.readProvider(legacy).thinking_enabled,true);
  assert.equal(legacy.thinkingStatus.textContent,'已开启');
  assert.equal(context.readProvider(off).thinking_enabled,false);
  legacy.thinking.checked=false;legacy.thinking.events.change();
  assert.equal(context.readProvider(legacy).thinking_enabled,false);
  const probe=all(off).find(e=>e.tag==='button'&&e.textContent.includes('Token'));
  await probe.click();
  assert.equal(writes[0].body.provider.thinking_enabled,false);
  assert.equal(writes[0].body.provider.thinking_parameter,'thinking');
  all(off).find(e=>e.tag==='button'&&e.textContent==='恢复接口默认思考设置').click();
  assert.ok(!('thinking_enabled' in context.readProvider(off)));
  assert.equal(off.thinkingStatus.textContent,'接口默认');
  context.api=async (url,method,body)=>{
    assert.equal(body.search,true);
    assert.equal(body.provider.search_protocol,'gemini');
    return {ok:true,verified:true,elapsed_ms:1230,protocol:'gemini',text:'NASA news',sources:[{url:'https://www.nasa.gov/'}]};
  };
  for(const card of [web,legacy]){
    card.searchProtocol.value='gemini';
    await all(card).find(e=>e.textContent==='测试联网搜索').click();
    assert.ok(all(card).some(e=>e.textContent.includes('已验证联网搜索 · gemini · 1.23 秒')));
    assert.ok(all(card).some(e=>e.textContent==='NASA news'));
    assert.ok(all(card).some(e=>e.href==='https://www.nasa.gov/'));
  }
  console.log('Provider thinking UI checks passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
