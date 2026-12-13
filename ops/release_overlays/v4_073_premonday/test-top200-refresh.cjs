'use strict';
const fs=require('node:fs'), vm=require('node:vm'), assert=require('node:assert/strict');
const code=fs.readFileSync(process.argv[2],'utf8');
function part(first,last) {
 const a=code.indexOf(first), b=code.indexOf(last,a+1);
 assert(a>=0 && b>a);
 return code.slice(a,b);
}
const scope={assert,AbortController};
vm.runInNewContext([
 part('function sameResearchDay(','async function readWorkflow('),
 part('let pendingTopChart=null','function selectExactStock('),
 part('function refreshSelectedProjection(','let sourceSerial=0'),
 `
 const noop=()=>{}, group='top200', f10Cards={cancel:noop},window={StockPanelHost:{clearCompany:noop}};
 const node=()=>({}), $=()=>({replaceChildren:noop,removeAttribute:noop});
 const priceLabel=noop, amountLabel=noop, renderList=noop;
 const first={symbol:'920670.BJ',rank:1},top200Rows=[first];
 let day={rows:[],source_date:'20261211',observation_date:'20261211',revision:'r1',generation:1,input_sha256:'h'};
 let selected,stockToken=0,projectionAbort,loads=[];
 function clearInteractive(){projectionAbort?.abort()}
 function loadInteractive(row,token){
  projectionAbort=new AbortController();
  return new Promise(done=>loads.push({done,token,signal:projectionAbort.signal}));
 }
 (async()=>{
 selectTop200Stock(first);
 for(let i=0;i<4;i++)refreshSelectedProjection(selected,true);
 assert.equal(loads.length,1);assert.equal(loads[0].signal.aborted,false);
 for(const delta of [{revision:'r2'},{generation:2},{input_sha256:'h2'},{observation_date:'20261214'},
                     {formula_groups:{artifact:{sha256:'f2'}}},{d35c_coverage:{formula_group_sha256:'d2'}}]){
  let n=loads.length;
  day={...day,...delta};refreshSelectedProjection(selected,true);
  assert.equal(loads.length,n+1);assert.equal(loads[n-1].signal.aborted,true);
  loads[n-1].done();await Promise.resolve();
  refreshSelectedProjection(selected,true);
  assert.equal(loads.length,n+1);assert.equal(loads[n].signal.aborted,false);
 }
 const n=loads.length;
 loads[n-1].done();await Promise.resolve();refreshSelectedProjection(selected,true);
 assert.equal(loads.length,n+1);
 selectTop200Stock({symbol:'000001.SZ',rank:2},{refresh:true});
 assert.equal(loads[n].signal.aborted,true);assert.equal(loads.length,n+2);
 })()
 `].join('\n'),scope).then(()=>console.log('PASS same pending, 6 version changes, old completion, after settle, symbol change')).catch(e=>{console.error(e);process.exitCode=1});
