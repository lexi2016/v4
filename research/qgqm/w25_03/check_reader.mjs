// Minimal offline DOM check for both directions of the date mask. No browser or network.
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import assert from 'node:assert/strict';
const html=readFileSync(process.argv[2],'utf8');
const view={};
function element(){
  return {children:[], attrs:{}, setAttribute(k,v){this.attrs[k]=v;},
          appendChild(v){this.children.push(v);}};
}
const document={getElementById(id){return view[id]??=element();},createElement:element};
const js=html.split('<script>')[1].split('</script>')[0];
const out=runInNewContext(js+'\n;({cards, count:()=>n})',{document});
assert.equal(out.cards.length,8);
for (const [i,card] of out.cards.entries()){
  view.tabs.children[i].onclick();
  for(const reveal of [false,true]){
    if (reveal) view.show.onclick();
    assert.equal(view.reveal.hidden,!reveal);
    assert.equal(out.count(),reveal?card.bars.length:card.dates.indexOf(card.date)+1);
    assert.equal(view.after.textContent.includes('%'),reveal);
    assert.equal(view.real.textContent.length>0,reveal);
    assert.doesNotMatch(view.plot.innerHTML+view.evidence.textContent,/NaN|undefined|Infinity/);
    for(let tick=0;tick<100;tick++){
      view.plot.onkeydown({key:'ArrowRight',preventDefault(){}});
    }
    assert.ok(view.info.textContent.startsWith(reveal?card.dates.at(-1):card.date));
  }
}
console.log('8 cases, 16 views, visible range boundaries and reset verified in an offline DOM stub.');
