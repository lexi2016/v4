'use strict';
const $=id=>document.getElementById(id),P=JSON.parse($('payload').textContent);
const D=P.data.map(row=>Object.fromEntries(P.keys.map((key,j)=>[key,row[j]]))),N=D.length;
const signals=new Map(P.records.map(r=>[r['日线序号'],r])),ids=[...signals.keys()];
const fmt=(n,d=2)=>n==null?'—':(+n).toFixed(d),date=d=>d?String(d).replace(/(\d{4})(\d{2})(\d{2})/,'$1-$2-$3'):'—';
const pc=n=>n==null?'—':(n>0?'+':'')+fmt(n)+'%',value=n=>'<span class="'+(n>0?'up':n<0?'dn':'')+'">'+pc(n)+'</span>';
const vol=v=>v>=1e8?fmt(v/1e8)+' 亿':fmt(v/1e4,1)+' 万';
const idx=d=>{const i=D.findIndex(r=>r.day>=d);return i<0?N-1:i};
const end=d=>{const i=D.findLastIndex?D.findLastIndex(r=>r.day<=d):N-1-D.slice().reverse().findIndex(r=>r.day<=d);return Math.max(0,i)};
const spans={all:['19931130','20261214'],bull:['20141103','20151231'],wave:['20181203','20210129'],super:['20250520','20260331'],miss:['20250901','20251128']};
const isos=D.map((r,i)=>r.why==='S1'?i:-1).filter(i=>i>=0);
const causes=new Set(isos.flatMap(i=>Array.from({length:10},(_,j)=>i-j).filter(k=>D[k]?.s1)));
let L=0,R=N-1,sel=idx('20251031'),hover=null,show=true,G,marks=[],drag=null,brushing=null;
const plot=$('plot'),mini=$('mini'),tip=$('tip'),min=Math.min,max=Math.max;
const clip=(v,a,b)=>Math.max(a,Math.min(v,b));
function setup(el){
 const w=el.clientWidth,h=el.clientHeight,d=Math.min(2,window.devicePixelRatio||1);
 if(el.width!==Math.round(w*d)||el.height!==Math.round(h*d)){el.width=Math.round(w*d);el.height=Math.round(h*d)}
 const g=el.getContext('2d');g.setTransform(d,0,0,d,0,0);g.clearRect(0,0,w,h);
 g.font='11px -apple-system,system-ui,sans-serif';g.textBaseline='middle';return [g,w,h];
}
function line(g,x,y,a,b,color,width=1){g.strokeStyle=color;g.lineWidth=width;g.beginPath();g.moveTo(x,y);g.lineTo(a,b);g.stroke()}
function label(g,s,x,y,color='#94a9c1',align='left'){g.fillStyle=color;g.textAlign=align;g.fillText(s,x,y)}
function marker(g,x,y,kind){
 g.save();g.translate(x,y);g.beginPath();g.strokeStyle='#071621';g.lineWidth=1.5;
 if(kind==='B'){g.fillStyle='#36ff99';g.moveTo(0,-8);g.lineTo(-7,6);g.lineTo(7,6);g.closePath();g.fill();g.stroke()}
 if(kind==='A2'||kind==='AB'){g.fillStyle=kind==='A2'?'#66b1ff':'#ffd25c';const size=kind==='AB'?13:9;for(let k=0;k<10;k++){const t=k*Math.PI/5-Math.PI/2,r=k%2?size*.46:size;g.lineTo(Math.cos(t)*r,Math.sin(t)*r)}g.closePath();g.fill();g.stroke()}
 if(kind==='X'){line(g,-4,-4,4,4,'#ffab59',2.4);line(g,4,-4,-4,4,'#ffab59',2.4)}
 if(kind==='S1'){g.strokeStyle='#ffab59';g.lineWidth=1.8;g.arc(0,0,4,0,Math.PI*2);g.stroke()}
 g.restore()
}
function draw(){
 const [g,w,h]=setup(plot),left=12,right=w-59,top=23,base=Math.floor(h*.715),vt=base+19,vb=h-26,n=R-L+1,dx=(right-left)/n;
 const x=i=>left+(i-L+.5)*dx,view=D.slice(L,R+1);
 let lo=Infinity,hi=-Infinity,vmax=0,lowI=L,highI=L;
 view.forEach((b,j)=>{if(b.ql<D[lowI].ql)lowI=L+j;if(b.qh>D[highI].qh)highI=L+j;lo=min(lo,b.ql,b.W,b.Y??b.ql);hi=max(hi,b.qh,b.W,b.Y??0);vmax=max(vmax,b.v)});
 const pad=max(.02,(hi-lo)*.07);lo=max(0,lo-pad);hi+=pad;
 const y=p=>top+(hi-p)/(hi-lo)*(base-top-27),vy=v=>vb-(vb-vt-6)*v/vmax;
 G={x,y,left,right,dx,w,h,base};marks=[];
 const ngrid=w<550?4:6;
 for(let j=0;j<=ngrid;j++){
  const p=lo+(hi-lo)*j/ngrid,yp=y(p);line(g,left,yp,right,yp,'#243142');label(g,fmt(p),right+7,yp)
 }
 const ticks=max(2,Math.floor((right-left)/105));
 for(let j=0;j<ticks;j++){let i=L+Math.round((n-1)*j/ticks),xx=x(i);line(g,xx,11,xx,vb,'#1d2a3a');if(Math.abs(xx-x(hover??sel))>76)label(g,date(D[i].day).slice(0,n>180?7:10),max(left,xx-4),h-11)}
 line(g,left,base+6,right,base+6,'#364455');label(g,'成交量 · 股',left,vt);label(g,vol(vmax),right+5,vt);
 const bw=max(.66,min(16,dx*.68)),focus=hover??sel;
 if(sel>=L&&sel<=R){g.fillStyle='rgba(137,169,204,.09)';g.fillRect(x(sel)-max(3,dx/2),9,max(6,dx),vb-9)}
 view.forEach((b,j)=>{
  const xx=x(j+L),col=b.qc>=b.qo?'#f26872':'#30bd96',oy=y(b.qo),cy=y(b.qc);
  line(g,xx,y(b.qh),xx,y(b.ql),col,min(1.15,max(.55,dx*.55)));
  g.fillStyle=col;g.fillRect(xx-bw/2,min(oy,cy),bw,max(1,Math.abs(cy-oy)));
  g.globalAlpha=.73;g.fillRect(xx-bw/2,vy(b.v),bw,vb-vy(b.v));g.globalAlpha=1
 });
 for(const [field,col] of [['W','#edf5ff'],['Y','#ffd05c']]){
  g.beginPath();g.strokeStyle=col;g.lineWidth=1.55;let started=false;
  view.forEach((r,j)=>{if(r[field]==null){started=false;return}if(!started)g.moveTo(x(j+L),y(r[field]));else g.lineTo(x(j+L),y(r[field]));started=true});g.stroke()
 }
 for(const i of [highI,lowI]){
  let xx=x(i),v=i===highI?D[i].qh:D[i].ql,yy=y(v)+(i===highI?-9:10),s=xx>right-66?-1:1;
  line(g,xx,yy,xx+12*s,yy,'#8896a5');label(g,fmt(v),xx+15*s,yy,'#c4d6e9',s>0?'left':'right')
 }
 function put(i,kind){
  if(i<L||i>R)return;
  const xx=x(i),above=kind==='S1',sz=kind==='B'?15:12;let yy=above?y(D[i].qh)-13:y(D[i].ql)+14;
  for(let k=0;k<9&&marks.some(m=>Math.abs(m.x-xx)<sz&&Math.abs(m.y-yy)<sz);k++)yy+=(above?-1:1)*sz;
  if(yy>base-1)yy=y(D[i].qh)-16-(marks.filter(m=>Math.abs(m.x-xx)<sz&&m.y<y(D[i].qh)).length)*sz;
  yy=clip(yy,9,base-2);
  if(Math.abs(yy-y(D[i].ql))>21&&!above)line(g,xx,yy,xx,y(D[i].ql),'#637987');
  marker(g,xx,yy,kind);marks.push({i,x:xx,y:yy})
 }
 for(const m of P.markers)put(m.i,m.route);
 if(show){for(const i of causes)put(i,'S1');for(const i of isos)put(i,'X')}
 if(focus>=L&&focus<=R){
  const xx=x(focus),yy=y(D[focus].qc);
  g.setLineDash([4,4]);line(g,xx,5,xx,vb,'#87a5c7');line(g,left,yy,right,yy,'#7995af');g.setLineDash([]);
  g.fillStyle='#2f5273';g.fillRect(right,yy-9,58,18);label(g,fmt(D[focus].qc),right+6,yy,'#fff');
  const at=clip(xx,left+38,right-38);g.fillStyle="#2f5273";g.fillRect(at-38,h-22,76,21);label(g,date(D[focus].day),at,h-11,'white','center')
 }
 const z=D[focus>=L&&focus<=R?focus:R];
 $('readout').innerHTML='<b>'+date(z.day)+'</b>　开 '+fmt(z.qo)+'　高 '+fmt(z.qh)+'　低 '+fmt(z.ql)+'　收 '+fmt(z.qc)+'　'+value(z.ret)+'　<span style="color:#fff">白 '+fmt(z.W)+'</span>　<span class="gold">黄 '+fmt(z.Y)+'</span>　量 '+vol(z.v)+'　VR5 / 20　'+fmt(z.vr5)+' / '+fmt(z.vr);
}
const peak=Math.max(...D.map(b=>b.qh));
function overview(){
 const [g,w,h]=setup(mini),x=i=>12+(w-24)*i/(N-1),y=v=>h-15-44*Math.log(1+v)/Math.log(1+peak);
 g.beginPath();D.forEach((r,i)=>g.lineTo(x(i),y(r.qc)));g.strokeStyle='#759ac1';g.lineWidth=1;g.stroke();
 for(const i of ids){g.fillStyle='#43eba6';g.fillRect(x(i)-1,4,2,6)}
 g.fillStyle='#060d1777';g.fillRect(12,0,x(L)-12,h-14);g.fillRect(x(R),0,w-12-x(R),h-14);
 g.fillStyle='#3f9ce633';g.fillRect(x(L),1,x(R)-x(L),h-15);
 g.strokeStyle='#5c9cda';g.strokeRect(x(L),1,x(R)-x(L),h-15);
 for(let i of [L,R]){g.fillStyle='#90c9fc';g.fillRect(x(i)-2,13,4,27)}
 for(let yr=1995;yr<=2025;yr+=(w>620?5:10))label(g,yr,x(idx(String(yr)+'0101')),h-6,'#8eabc7','center');
 $('range').textContent=date(D[L].day)+' — '+date(D[R].day)+'　·　'+(R-L+1).toLocaleString()+' 根　·　'+ids.filter(i=>i>=L&&i<=R).length+' 个 B 路触发日'
}
function forward(i){
 const a=signals.get(i);if(!a)return '';
 return '<table><tr><th>窗口</th><th>盘中最高</th><th>收盘净</th></tr>'+[20,40,60].map(n=>'<tr><td>H'+n+(a['H'+n+'状态']==='完整'?'':'*')+'</td><td>'+value(a['H'+n+'最高%'])+'</td><td>'+value(a['H'+n+'收盘净%'])+'</td></tr>').join('')+'</table>'
}
function header(i){const z=D[i];return z.hit?'<span class="green">▲ B 路触发</span>':z.why==='S1'?'<span style="color:#ffab59">× 仅 S1 拦截</span>':z.s1?'<span class="gold">S1 发生</span>':z.key?'异动 K':'未触发'}
function ref(i){
 const t=D[i].T;if(t<0)return '前 1–5 日无合格异动 K';
 return 'T0 '+date(D[t].day)+'　'+value(D[t].ret)+'　VR20 '+fmt(D[t].vr)
}
function reason(i){
 const z=D[i];
 let src=[];for(let j=max(0,i-9);j<=i;j++)if(D[j].s1)src.push(date(D[j].day).slice(5));
 return z.hit?'次开原价 '+fmt(signals.get(i)['次开原价'])+'　'+(z.st==='未核'?'ST 状态未核':'非 ST'):z.why+(src.length?'　S1 来源 '+src.join(' / '):'')
}
function dock(){
 const r=D[sel],rec=signals.get(sel);
 $('selected').innerHTML='<b>'+date(r.day)+'　'+header(sel)+'</b> '+ref(sel)+'<p class="small">'+reason(sel)+(rec?'　H20 / 40 / 60 收盘净　'+[20,40,60].map(n=>value(rec['H'+n+'收盘净%'])).join('　'):'')+'</p>';
 $('homeKey').disabled=r.T<0;
 document.querySelectorAll('tr[data-i]').forEach(e=>e.classList.toggle('chosen',+e.dataset.i===sel));
 $('prev').disabled=sel<=ids[0];$('next').disabled=sel>=ids.at(-1)
}
function tooltip(i,x,y){
 const b=D[i];tip.innerHTML='<h2>'+date(b.day)+'　'+header(i)+'</h2><div class="grid">'+[['前复权收',fmt(b.qc)],['原收盘',fmt(b.c)],['VR5',fmt(b.vr5)],['VR20',fmt(b.vr)],['振幅',fmt(b.amp)+'%'],['实体',fmt(b.body)+'%'],['距黄线',pc(b.dy)],['60 日',pc(b.r60)]].map(a=>'<span>'+a[0]+'<b>'+a[1]+'</b></span>').join('')+'</div><p>'+ref(i)+'</p><p>'+reason(i)+'</p>'+forward(i)+'<p class="small">A2 · 无截面记录 / 未计算</p>';
 tip.style.display='block';tip.style.left=clip(x+18+tip.offsetWidth>G.w?x-tip.offsetWidth-16:x+18,4,G.w-tip.offsetWidth-4)+'px';tip.style.top=clip(y-60,0,G.h-tip.offsetHeight)+'px'
}
function hide(){hover=null;tip.style.display='none'}
function setView(a,b,pick,preset){
 const size=clip(Math.round(b-a+1),1,N);L=clip(Math.round(a),0,N-size);R=L+size-1;
 if(pick!=null)sel=clip(pick,L,R);else if(sel<L||sel>R)sel=ids.find(i=>i>=L&&i<=R)??R;
 hide();$('from').value=date(D[L].day);$('to').value=date(D[R].day);
 document.querySelectorAll('[data-p]').forEach(b=>b.classList.toggle('on',b.dataset.p===preset));
 $('year').value=D[L].day.slice(0,4)===D[R].day.slice(0,4)?D[L].day.slice(0,4):'';
 draw();overview();dock()
}
function preset(p){const [a,b]=spans[p],f={wave:'20200114',bull:'20150129',super:'20251031',miss:'20251106',all:'20200114'};setView(idx(a),end(b),idx(f[p]),p)}
function see(i){setView(i-45,i+64,i);$('price').scrollIntoView({block:'start'})}
function zoom(f,p=.5){
 const n=R-L+1,m=clip(Math.round(n*f),min(10,N),N),a=L+(n-m)*p;setView(a,a+m-1)
}
function position(e){const box=plot.getBoundingClientRect(),x=e.clientX-box.left,y=e.clientY-box.top;
 let nearest=10,index=clip(L+Math.floor((x-G.left)/G.dx),L,R);
 for(const m of marks){let d=Math.hypot(m.x-x,m.y-y);if(d<nearest){index=m.i;nearest=d}}
 return {x,y,i:index}
}
plot.addEventListener('wheel',e=>{e.preventDefault();zoom(e.deltaY<0?.78:1.28,clip((e.clientX-plot.getBoundingClientRect().left-G.left)/(G.right-G.left),0,1))},{passive:false});
plot.onpointerdown=e=>{if(!e.isPrimary)return;plot.setPointerCapture(e.pointerId);drag={x:e.clientX,a:L,b:R,dx:G.dx,move:false};hide()};
plot.onpointermove=e=>{
 if(drag){const d=drag.x-e.clientX;if(Math.abs(d)>4)drag.move=true;if(drag.move)setView(drag.a+d/drag.dx,drag.b+d/drag.dx);return}
 const p=position(e);hover=p.i;draw();tooltip(p.i,p.x,p.y)
};
plot.onpointerup=e=>{if(drag&&!drag.move){const p=position(e);sel=p.i;hover=null;draw();dock();tooltip(sel,p.x,p.y)}drag=null};
plot.onpointercancel=()=>{drag=null;hide();draw()};
plot.onpointerleave=()=>{if(!drag){hide();draw()}};
plot.ondblclick=e=>see(position(e).i);
plot.onkeydown=e=>{if(e.key==='ArrowLeft'||e.key==='ArrowRight'){
 e.preventDefault();sel=clip(sel+(e.key==='ArrowLeft'?-1:1),0,N-1);let d=sel<L?-1:sel>R?1:0;setView(L+d,R+d,sel)
}else if(e.key==='+'||e.key==='=')zoom(.7);else if(e.key==='-')zoom(1.4)};
const miniIndex=e=>clip(Math.round((e.clientX-mini.getBoundingClientRect().left-12)/(mini.clientWidth-24)*(N-1)),0,N-1);
mini.onpointerdown=e=>{
 mini.setPointerCapture(e.pointerId);const k=miniIndex(e),w=10*(N-1)/(mini.clientWidth-24);
 let mode=min(Math.abs(k-L),Math.abs(k-R))<w?(Math.abs(k-L)<Math.abs(k-R)?'l':'r'):k>L&&k<R?'pan':'new';
 brushing={k,mode,l:L,r:R}
};
mini.onpointermove=e=>{if(!brushing)return;const {k,mode,l,r}=brushing,j=miniIndex(e);
 if(mode==='pan')setView(l+j-k,r+j-k);else if(mode==='l')setView(min(j,r),r);else if(mode==='r')setView(l,max(l,j));else if(j!==k)setView(min(k,j),max(k,j))
};
mini.onpointerup=e=>{if(brushing&&miniIndex(e)===brushing.k&&brushing.mode==='new'){const k=brushing.k;setView(k-60,k+60,k)}brushing=null};
mini.onpointercancel=()=>brushing=null;
for(let yr=2026;yr>=1993;yr--)$('year').add(new Option(yr+' 年',yr));
$('year').onchange=e=>{const s=e.target.value;if(s)setView(idx(s+'0101'),end(s+'1231'))};
document.querySelectorAll('[data-p]').forEach(b=>b.onclick=()=>preset(b.dataset.p));
$('from').min=$('to').min=date(D[0].day);$('from').max=$('to').max=date(D[N-1].day);
$('apply').onclick=()=>{const a=$('from').value.replaceAll('-',''),b=$('to').value.replaceAll('-','');
 if(!a||!b||a>b||idx(a)>end(b)||a>D.at(-1).day||b<D[0].day){$('range').textContent='所选区间没有日线，请检查起止时间';return}setView(idx(a),end(b))};
$('less').onclick=()=>zoom(1.5);$('more').onclick=()=>zoom(.65);$('reset').onclick=()=>setView(N-120,N-1,N-1);
$('prev').onclick=()=>{const i=ids.filter(k=>k<sel).pop();if(i!=null)see(i)};
$('next').onclick=()=>{const i=ids.find(k=>k>sel);if(i!=null)see(i)};
$('focus').onclick=()=>see(sel);$('homeKey').onclick=()=>{if(D[sel].T>=0)see(D[sel].T)};
$('s1').onclick=()=>{show=!show;$('s1').classList.toggle('on',show);$('s1').textContent=show?'S1 拦截 · 开':'S1 拦截 · 关';draw()};
$('jump').onclick=()=>$('price').scrollIntoView();$('auditBtn').onclick=()=>$('diagnose').scrollIntoView();
const texts=[
 '1 月 3 日才出现合格启动 K。此前 10 日没有符合要求的前置异动。1 月 10、14 日回调又被 S1 和放量下台阶同时拦下。',
 '第一轮反弹后，窗口内没有合格启动 K。7 月 30 日才出现这一段的首次 B 路触发。',
 '12 月 16 日放量到 2.00 倍，但只涨 2.50%，够量不够涨幅。随后 2020 年 1 月 13、14、17 日才出现买点。',
 '6 月 30 日上涨 3.78%，VR20 为 1.23，收盘仍低于黄线。同日存在除权断点，7 月初没有提前埋伏信号。',
 '此前 10 日均在黄线下。10 月 22 日放量 1.78 倍，但涨幅仅 2.36%，未生成启动 K。10 月 28 日才满足启动条件。',
 '10 月 31 日已经缩量并守住黄线。窗口内 10 月 24、27、30 日的 S1 使这一候选失效。',
 '11 月 6、7、10 日都只被 S1 拦下。10 月 30 日的 S1 仍在 10 日窗口内。11 月 13 日风险窗口消退，但距 11 月 4 日已超过 5 日。',
 '连板后回调振幅过大，部分交易日 60 日涨幅已超过 50%，并有 S1 与急跌拦截。'];
P.anchors.forEach((d,k)=>$('anchor').add(new Option(date(d)+'　'+['年初启动','夏季反弹','跨年起势','下半年主升','秋季异动','二次放量','连板启动','二波加速'][k],d)));
function inspect(d){
 const i=idx(d),a=D.slice(max(0,i-10),i);
 $('hits').textContent=a.filter(r=>r.hit).length+' / '+a.length+' 触发';$('finding').textContent=texts[P.anchors.indexOf(d)]||'手选参照日 '+date(d)+'。下列为此前可见日 K，停牌日不填价。';
 $('before').innerHTML=a.map((r,j)=>'<tr tabindex="0" data-i="'+(i-a.length+j)+'"><td>'+date(r.day)+'</td><td>'+fmt(r.c)+'</td><td>'+value(r.ret)+'</td><td>'+value(r.dy)+'</td><td>'+fmt(r.vr5)+'</td><td>'+fmt(r.vr)+'</td><td>'+fmt(r.amp)+'%</td><td>'+fmt(r.body)+'%</td><td>'+pc(r.r60)+'</td><td>'+(r.T>=0?date(D[r.T].day):'—')+'</td><td class="reason '+(r.why==='S1'?'focus':'')+'">'+(r.why||'B 路触发')+'</td></tr>').join('')
}
$('inspectSel').onclick=()=>{
 const d=D[sel].day;
 if($('anchor').options.length>P.anchors.length)$('anchor').remove(P.anchors.length);
 if(!P.anchors.includes(d))$('anchor').add(new Option(date(d)+'　手选日期',d));
 $('anchor').value=d;inspect(d);$('diagnose').scrollIntoView()
};
$('anchor').value='20251114';inspect($('anchor').value);
$('anchor').onchange=e=>{inspect(e.target.value);dock()};$('goto').onclick=()=>{const i=idx($('anchor').value);setView(i-40,i+16,i);$('price').scrollIntoView()};
$('trades').innerHTML=P.records.map(a=>'<tr data-i="'+a['日线序号']+'" tabindex="0"><td>'+date(a['日期'])+'</td><td class="green">▲ B</td><td>'+date(a['异动K'])+'</td><td>'+fmt(a['次开原价'])+'</td>'+[20,40,60].map(n=>'<td>'+value(a['H'+n+'最高%'])+(a['H'+n+'状态']==='完整'?'':'*')+'</td><td>'+value(a['H'+n+'收盘净%'])+'</td>').join('')+'<td>'+a['ST状态']+'</td></tr>').join('');
for(const el of [$('before'),$('trades')]){
 const go=e=>{const tr=e.target.closest('tr[data-i]');if(tr)see(+tr.dataset.i)};
 el.onclick=go;el.onkeydown=e=>{if(e.key==='Enter')go(e)}
}
$('source').textContent='V4 generation　'+P.audit.generation;
window.addEventListener('resize',()=>{hide();draw();overview()});preset('super');
