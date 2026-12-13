'use strict';
const $=id=>document.getElementById(id), packs=JSON.parse($('payload').textContent);
const plot=$('plot'),ctx=plot.getContext('2d');
const num=x=>x==null?'—':x.toFixed(2);
let g,b,i,lo,dx,notes=[],stored=true,pin=null;
const storageKey='htfz-keyk-v1-notes';
try{notes=JSON.parse(localStorage.getItem(storageKey)||'[]');if(!Array.isArray(notes))throw Error('format')}
catch{stored=false;notes=[];$('msg').textContent='本地存储不可用，请在关闭页面前导出记录。'}
function info(r){
 $('data').textContent=r[0]+(r[5]?'　开 '+num(r[1])+'　高 '+num(r[2])+'　低 '+num(r[3])+'　收 '+num(r[4])+'　量 '+(r[5]/1e4).toFixed(1)+' 万股':'　无报价');
}
function draw(){
 const w=plot.clientWidth,h=plot.clientHeight,dpr=Math.min(2,window.devicePixelRatio||1);
 if(!w||!h)return;
 plot.width=Math.round(w*dpr);plot.height=Math.round(h*dpr);
 ctx.setTransform(dpr,0,0,dpr,0,0);ctx.font='12px system-ui';
 lo=Math.max(0,i+1-Number($('scale').value));
 const view=b.slice(lo,i+1),live=view.filter(r=>r[5]);
 dx=(w-64)/view.length;
 if(!live.length){ctx.fillStyle='#fff';ctx.fillText('窗口内无报价',20,50);return}
 const low=Math.min(...live.map(r=>r[3])),high=Math.max(...live.map(r=>r[2])),pad=Math.max(.03,(high-low)*.07);
 const upper=h*.68,base=h-27,x=j=>9+(j-lo+.5)*dx,y=p=>12+(high+pad-p)/(high-low+pad*2)*(upper-12);
 function line(x1,y1,x2,y2,color){
  ctx.beginPath();ctx.strokeStyle=color;ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();
 }
 ctx.fillStyle='#b5c8d8';
 for(let n=0;n<=4;n++){
  const p=low+(high-low)*n/4;
  line(8,y(p),w-52,y(p),'#263e50');ctx.fillText(num(p),w-49,y(p)+4);
 }
 const maxV=Math.max(...live.map(r=>r[5])),body=Math.max(1,Math.min(14,dx*.67));
 ctx.fillText('万股',w-49,upper+20);ctx.fillText((maxV/10000).toFixed(0),w-49,upper+37);
 const k=pin??b.findIndex(r=>r[0]===b[i][9]);
 if(k>=0&&k<=i){
  ctx.setLineDash([4,5]);
  for(const p of [b[k][2],b[k][3]])line(Math.max(8,x(k)-dx/2),y(p),w-53,y(p),'#ecc17d');
  ctx.setLineDash([]);
 }
 for(let j=lo;j<=i;j++){
  const r=b[j],xx=x(j);
  if((j-lo)%Math.max(1,Math.ceil(view.length*98/(w-64)))===0){
   ctx.fillStyle='#b5c8d8';ctx.fillText(r[0],xx-dx/2,h-6);
  }
  if(r[6]){ctx.fillStyle='#96a5af22';ctx.fillRect(xx-dx/2,10,dx,base-10)}
  if(!r[5])continue;
  const color=r[4]>r[1]?'#ff7979':r[4]<r[1]?'#49cfaf':'#a6b6ca';
  line(xx,y(r[2]),xx,y(r[3]),color);ctx.fillStyle=color;
  ctx.fillRect(xx-body/2,Math.min(y(r[1]),y(r[4])),body,Math.max(1,Math.abs(y(r[1])-y(r[4]))));
  const vh=r[5]/maxV*(base-upper-18);
  ctx.fillRect(xx-body/2,base-vh,body,vh);
  if(r[14]==='True'){ctx.fillStyle='#ffda7a';ctx.beginPath();ctx.arc(xx,y(r[2])-6,2.7,0,Math.PI*2);ctx.fill()}
 }
}
function history(){
 $('notes').textContent=notes.filter(n=>n.day===b[i][0]).map(n=>n.when+' · '+n.mode+' · '+n.note).join('\n');
}
function update(j){
 i=Math.max(0,Math.min(b.length-1,j));const r=b[i],show=$('show').checked;
 $('day').value=r[0];$('slider').value=i;$('date').textContent=r[0];
 $('stage').textContent=r[8]+'　'+r[7];$('why').textContent=(r[9]?'参照日 '+r[9]+'。':'')+r[10];
 $('watch').textContent=r[11];$('fail').textContent=r[12];
 $('relative').textContent=(r[13]?num(Number(r[13]))+' 倍前20日均量':'缺少完整窗口')+(r[15]==='True'?' · 放量阴线，注意分歧':'');
 if(pin!==null&&(pin>i||b.slice(pin+1,i+1).some(z=>z[6])))pin=null;
 $('pin').disabled=!r[5];$('unpin').disabled=pin===null;
 $('compare').textContent='';
 if(pin!==null){
  const a=b[pin],s=b.slice(pin+1,i+1),min=s.length?Math.min(...s.map(z=>z[3])):null;
  $('compare').textContent='手选 '+a[0]+' 低 '+num(a[3])+' / 高 '+num(a[2])+' · 当日量为该K的 '+(100*r[5]/a[5]).toFixed(1)+'%'+
     (s.length?' · 其后最低 '+num(min)+(min<a[3]?'，曾破低':'，守低'):'')+'。不改脚本判断。';
 }
 $('outcome').hidden=!show;$('wave').hidden=!show;
 $('outcome').textContent='';
 if(show){
  const p=g.p.find(x=>x.day===r[0]),w=g.w.find(x=>x.day<=r[0]&&x.end>=r[0]);
  $('outcome').textContent=(p?'首次回调对照，后60日峰值幅度 '+(p.peak_pct?p.peak_pct+'%':'未知'):'当日未登记首次回调')+
  (w?'。H60 观察段起点 '+w.day:'。未落在已标记的 H60 观察段');
 }
 $('prev').disabled=i===0;$('next').disabled=i===b.length-1;
 info(r);draw();history();
}
function go(d){
 $('period').selectedIndex=d<'2022'?0:1;
 if(g!==packs[$('period').selectedIndex])pin=null;g=packs[$('period').selectedIndex];b=g.b;
 $('day').min=packs[0].b[0][0];$('day').max=packs[1].b.at(-1)[0];$('slider').max=b.length-1;
 $('wave').replaceChildren(new Option('事后定位主段',''));
 if($('show').checked)g.m.forEach(w=>$('wave').add(new Option(w.start+' → '+w.peak,w.start)));
 update(Math.max(0,b.findLastIndex(r=>r[0]<=d)));
}
$('pin').onclick=()=>{pin=i;update(i)};
$('unpin').onclick=()=>{pin=null;update(i)};
$('wave').onchange=e=>{if(e.target.value)go(e.target.value)};
$('period').onchange=()=>go(packs[$('period').selectedIndex].b[0][0]);
$('prev').onclick=()=>update(i-1);$('next').onclick=()=>update(i+1);
$('slider').oninput=e=>update(Number(e.target.value));
$('scale').onchange=draw;$('day').onchange=e=>{if(e.target.value)go(e.target.value)};
$('show').onchange=()=>go(b[i][0]);
$('key').onclick=()=>{const j=b.findIndex((r,n)=>n>i&&r[14]==='True');if(j>=0)update(j);else $('data').textContent='本段没有更晚的异动K'};
document.querySelectorAll('[data-day]').forEach(btn=>btn.onclick=()=>go(btn.dataset.day));
const idx=e=>Math.max(lo,Math.min(i,lo+Math.floor((e.offsetX-9)/dx)));
plot.onmousemove=e=>info(b[idx(e)]);plot.onmouseleave=()=>info(b[i]);plot.onclick=e=>update(idx(e));
window.addEventListener('resize',draw);
$('save').onclick=()=>{
 const note=$('feedback').value.trim();if(!note)return;
 notes.push({when:new Date().toISOString(),day:b[i][0],reference:pin===null?null:b[pin][0],note,mode:$('show').checked?'已揭示':'回放页',version:'v1'});
 if(stored){try{localStorage.setItem(storageKey,JSON.stringify(notes))}catch{stored=false}}
 $('feedback').value='';$('msg').textContent=stored?'已追加至本机，建议导出备份。':'仅在页面内保存，关闭前请导出。';history();
};
$('export').onclick=()=>{
 const link=document.createElement('a');link.href=URL.createObjectURL(new Blob([JSON.stringify(notes,null,2)],{type:'application/json'}));
 link.download='000547_notes_'+Date.now()+'.json';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),5000);
};
go('2025-10-24');
