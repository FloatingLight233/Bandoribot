const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../plugins/live2dviewerex/web/ui.js'), 'utf8');
const start = source.indexOf('function resourceMeaningsValue(');
const end = source.indexOf('function pluginModelOptions(', start);
const context = {};
vm.runInNewContext(source.slice(start, end), context);

test('large LPK blank name template is not persisted', () => {
  const names = Array.from({length:4531}, (_,i) => `ournotes_l2d_carrier_costume_001/ui_motion_body:motion_${i}`);
  const input = {resourceNames:names, value:names.map(n => n+':').join('\n')};
  assert.ok(input.value.length > 150000);
  assert.equal(context.resourceMeaningsValue(input), '');
  input.value += `\n${names[0]}:生气，抱臂\n${names[1]}:提示：`;
  assert.equal(context.resourceMeaningsValue(input), `${names[0]}:生气，抱臂\n${names[1]}:提示：`);
});

test('fullwidth separators and unrecognized user notes are preserved correctly', () => {
  assert.equal(context.resourceMeaningsValue({resourceNames:['tap:wave','smile'],value:'tap:wave：\nsmile:微笑\n用户备注：'}), 'smile:微笑\n用户备注：');
});
