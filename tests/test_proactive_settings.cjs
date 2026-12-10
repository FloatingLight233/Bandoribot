const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../core/web/app.js'),'utf8');
const schema=JSON.parse(fs.readFileSync(path.join(__dirname,'../plugins/proactive_reply/config.schema.json'),'utf8'));
function node(tag,text,cls){return {tag,text,className:cls,children:[],append(...items){this.children.push(...items)}};}
const fields=[];
const context={node,schemaField(parent,key,definition,value,p,readers){fields.push({key,value,path:p});parent.configPath=p;parent.append(node('label',definition.title||key));readers.push({path:p});}};
vm.runInNewContext(source.slice(source.indexOf('  function schemaFields('),source.indexOf('  function readValues(')),context);
test('group reply is visible first with existing config paths and values',()=>{
 const parent=node('div'),readers=[];
 context.schemaFields(parent,schema,{dialogue:{group_reply_enabled:true,group_probability:.45,whitelist:['group:one']}},readers);
 const labels=[];
 function walk(n){if(n.tag==='legend')labels.push(n.text);for(const c of n.children||[])walk(c);}
 walk(parent);
 assert.ok(labels.indexOf('群聊概率接话')<labels.indexOf('群聊'));
 for(const key of ['group_reply_enabled','group_probability','quote_random','whitelist','blacklist'])assert.equal(fields.filter(f=>f.path==='dialogue.'+key).length,1);
 assert.equal(fields.find(f=>f.path==='dialogue.group_reply_enabled').value,true);
 assert.equal(fields.find(f=>f.path==='dialogue.group_probability').value,.45);
 assert.deepEqual(fields.find(f=>f.path==='dialogue.whitelist').value,['group:one']);
 assert.equal(new Set(readers.map(r=>r.path)).size,readers.length);
});

test('allow all switches stay beside their own lists before observation settings',()=>{
 fields.length=0;
 const parent=node('div'),readers=[];
 context.schemaFields(parent,schema,{group:{allow_all:true,observation:{allow_all:false}}},readers);
 const paths=fields.map(f=>f.path);
 for(const kind of ['group','private']){
  assert.ok(paths.indexOf(kind+'.allow_all')<paths.indexOf(kind+'.whitelist'));
  assert.ok(paths.indexOf(kind+'.allow_all')<paths.indexOf(kind+'.observation.enabled'));
  assert.ok(paths.indexOf(kind+'.observation.allow_all')<paths.indexOf(kind+'.observation.whitelist'));
  assert.equal(paths.filter(p=>p===kind+'.allow_all').length,1);
  assert.equal(paths.filter(p=>p===kind+'.observation.allow_all').length,1);
 }
 assert.equal(fields.find(f=>f.path==='group.allow_all').value,true);
 assert.equal(fields.find(f=>f.path==='group.observation.allow_all').value,false);
 assert.match(schema.properties.group.properties.allow_all.title,/冷场主动回复/);
 assert.match(schema.properties.group.properties.observation.properties.allow_all.title,/发言后观察/);
 assert.ok(paths.indexOf('dialogue.allow_all')<paths.indexOf('dialogue.whitelist'));
});


test('planner controls share a bordered group and descriptions stay with inputs',()=>{
 const parent=node('div'),readers=[];
 context.schemaFields(parent,schema,{},readers);
 const planner=parent.children.find(n=>n.className==='plugin-settings-section');
 assert.ok(planner);
 assert.equal(planner.children[0].text,'planner 规划设置');
 const items=planner.children[1].children;
 for(const key of ['judge_model_id','planner_timeout_s','planner_interest','planner_images','planner_vision_provider']){
  const item=items.find(n=>n.configPath===key);
  assert.ok(item,key+' is inside planner section');
  assert.equal(item.className,'plugin-setting');
  assert.equal(item.children[0].tag,'label');
  if(schema.properties[key].description){
   assert.equal(item.children[1].text,schema.properties[key].description);
   assert.equal(item.children[1].className,'muted plugin-setting-description');
  }
 }
 assert.ok(!planner.children[1].children.some(n=>n.tag==='p'));
});
