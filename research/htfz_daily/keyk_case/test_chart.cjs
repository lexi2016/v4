/* Offline DOM smoke. Does not certify browser appearance. */
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const doc=fs.readFileSync(process.argv[2],'utf8');
const items={},storage={};
for(const [,key] of doc.matchAll(/ id="([A-Za-z]+)"/g)){
 items[key]={checked:false,value:'',hidden:false,replaceChildren(){},add(){}};
}
const ctx=new Proxy({},{get:(obj,key)=>obj[key]||(()=>{})});
items.plot.getContext=()=>ctx;
items.plot.clientWidth=940;
items.plot.clientHeight=445;
items.scale.value='60';
items.payload.textContent=doc.split('id="payload">')[1].split('</script>')[0];
const env=vm.createContext({document:{getElementById:id=>items[id],querySelectorAll:()=>[]},
 window:{addEventListener(){}},localStorage:{getItem:id=>storage[id],setItem:(id,v)=>storage[id]=v},
 Option:function(){}});
const run=s=>vm.runInContext(s,env);
run(doc.split('<script>')[1].split('</script>')[0]);
assert.equal(items.day.value,'2025-10-24');
assert.equal(items.outcome.hidden,true);
assert.match(items.relative.textContent,/放量阴线/);
run("go('2014-01-23');$('pin').onclick();go('2014-01-28')");
assert.match(items.compare.textContent,/46.1%.*守低/);
assert.match(items.stage.textContent,/破低/);
run("go('2019-03-25');$('pin').onclick();go('2019-03-28')");
assert.match(items.compare.textContent,/曾破低/);
run("go('2014-08-04');$('scale').value='20';draw()");
assert.equal(run('pin'),null);
assert.equal(items.compare.textContent,'');
run("go('2025-10-23');$('show').checked=true;$('show').onchange()");
assert.match(items.outcome.textContent,/401.852/);
run("$('show').checked=false;$('show').onchange();$('next').onclick()");
assert.equal(items.day.value,'2025-10-24');
assert.equal(items.outcome.textContent,'');
run("$('feedback').value='测试证据';$('save').onclick();$('prev').onclick()");
assert.equal(items.notes.textContent,'');
run("$('next').onclick()");
assert.match(items.notes.textContent,/测试证据/);
assert.equal(JSON.parse(Object.values(storage)[0]).length,1);
run("go('2021-12-31');$('next').onclick()");
assert.equal(items.day.value,'2021-12-31');
run("go('2022-01-04');$('prev').onclick()");
assert.equal(items.day.value,'2022-01-04');
console.log("PASS: date, price/volume, reference, halt, reveal, stepping, boundaries and feedback. DOM stub only.");
