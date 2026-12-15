import fs from 'node:fs'
import assert from 'node:assert/strict'
import vm from 'node:vm'
const code=fs.readFileSync('close/refresh/distChecked/research-panel/display-terms.js','utf8').split('// Daily coverage')[1].split('// A separate observation-day')[0]
const event=()=>({addEventListener(name,fn){this[name]=fn}})
const panel={querySelector(k){return this[k]},replaceChildren(t,i,d){this.strong=t; this.details=d;this.textContent=t.textContent}}
const els={pairCoverage:panel,researchCalendar:{value:'2026-12-15',...event()},refreshObservations:event(),researchDateStatus:{}}
const document={...event(),getElementById:k=>els[k],createElement:()=>({append(...items){this.textContent=items.map(el=>el.textContent||el).join('')}})}
const window=event(),queue=[],timers=new Set()
const tick=()=>new Promise(r=>setImmediate(r))
const release=async(n,day,tag)=>{queue[n].cb({ok:true,json:async()=>({available:true,day,basis:'QFQ_ASOF',market:'A',symbols:7,pair:tag,quarantined:1})});await tick()}
vm.runInNewContext(code.slice(code.indexOf('(() =>')), {document,window,AbortController,MutationObserver:class{observe(){}},fetch:(url,o)=>new Promise(cb=>queue.push({cb,o,url})),clearInterval:f=>timers.delete(f),setInterval:(f,t)=>{assert.equal(t,60000);timers.add(f);return f}})
await release(0,'20261214','wrong')
assert.match(panel.textContent,/待核/)
els.refreshObservations.click()
await release(1,'20261215','new')
assert.match(panel.details.textContent,/new/)
panel.details.open=true
;[...timers][0]()
await release(2,'20261215','next')
assert.match(panel.details.textContent,/next/);assert.ok(panel.details.open)
els.refreshObservations.click()
els.researchCalendar.value='2026-12-16';els.researchCalendar.change()
assert.ok(queue[3].o.signal.aborted)
await release(4,'20261216','correct')
await release(3,'20261215','outdated')
assert.match(panel.details.textContent,/correct/)
document.hidden=true;document.visibilitychange();assert.equal(timers.size,0)
document.hidden=false;document.visibilitychange();assert.equal(timers.size,1)
window.pagehide();assert.equal(timers.size,0);assert.ok(queue.at(-1).o.signal.aborted)
window.pageshow({persisted:true});assert.equal(timers.size,1)
assert.ok(queue.every(v=>v.url.startsWith('/api/v4/readonly/a-panel-coverage?date=')&&v.o.cache==='no-store'))
console.log('PASS empty, manual refresh, timer, expansion, out-of-order, hidden, restored and readonly route')
