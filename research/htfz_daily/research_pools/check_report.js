// Local smoke test for the offline HTML. No browser or network access.
const fs=require("node:fs"), assert=require("node:assert/strict"), vm=require("node:vm");
const html=fs.readFileSync(process.argv[2],"utf8");
const payload=html.split('<script id="payload" type="application/json">')[1].split('</script>')[0];
const script=html.split('<script>')[1].split('</script>')[0];
class Element {
  constructor(){this.children=[];this.dataset={};this.value=''}
  append(v){this.children.push(v)}
  replaceChildren(){this.children=[];this.value=''}
  add(v){if(!this.children.length)this.value=v.value;this.append(v)}
  child(){const node=new Element();this.append(node);return node}
  createTHead(){return this.child()}
  createTBody(){return this.child()}
  insertRow(){return this.child()}
  insertCell(){return this.child()}
}
const els={payload:{textContent:payload}};
const document={getElementById:id=>els[id]??=new Element(),createElement:()=>new Element()};
function Option(t,v){this.value=v;this.textContent=t}
vm.runInNewContext(script,{document,Option});
function expect(filter,n){
  els.filter.value=filter;els.filter.onchange();
  const rows=els.rows.children[1].children;
  assert.equal(rows.length,n,filter);
  assert.ok(rows.every(x=>/^\d{6}\.(SH|SZ|BJ)$/.test(x.children[0].textContent)));
}
expect('main',248);expect('all',258);expect('a',1);expect('bb',27);expect('b',10);
expect('c',142);expect('d',96);expect('case',2);
els.query.value='300278';els.query.oninput();assert.equal(els.rows.children[1].children.length,1);
els.days.children[1].onclick();expect('main',280);expect('all',291);expect('c',150);
expect('d',119);expect('hit',20);
els.days.children[2].onclick();expect('all',200);expect('pre',10);expect('post',13);
expect('price',17);expect('hit',20);
console.log('Offline table checks passed');
