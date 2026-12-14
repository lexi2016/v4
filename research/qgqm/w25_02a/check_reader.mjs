// Offline DOM contract smoke test: no browser, network, external assets or user inputs.
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import assert from 'node:assert/strict';
const source=readFileSync(process.argv[2],'utf8');
const els={};
const dom={getElementById(key){return els[key]??={innerHTML:'',value:'',add(){},scrollIntoView(){}}}};
const code=source.split('<script>')[1].split('</script>')[0];
const out=runInNewContext(code+'\n;({events,fixed,data,selectCase,detail,list})',{document:dom,Option:class{}});
assert.equal(out.events.length,380);
assert.equal(out.fixed.length,3872);
assert.equal(out.data.cases.length,9);
for (let i=0;i<9;i++) {
  out.selectCase(i);
  assert.equal(els.note.innerHTML,'');
  els.later.onclick();
  assert.ok(els.note.innerHTML.includes(out.data.cases[i].title));
  assert.doesNotMatch(els.plot.innerHTML,/NaN|undefined|Infinity/);
  els.pick.onclick();
}
for (let e of out.events) {
  out.detail(e);
  assert.doesNotMatch(els.detail.innerHTML,/NaN|undefined/);
  assert.equal(els.detail.innerHTML.split('<tbody>').length-1,e.group==='shared'?2:1);
}
assert.doesNotMatch(els.list.innerHTML,/undefined|NaN/);
els.search.value='600422';out.list();
assert.equal(els.total.textContent,'5 / 380 笔');
els.reset.onclick();
assert.equal(els.total.textContent,'380 / 380 笔');
console.log('Offline JS contract OK. 9 charts, 380 details, 3872 exit paths, search and reset. Not live browser evidence.');
