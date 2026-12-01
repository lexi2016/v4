const fields = [
  ['symbol','代码'], ['name','名称'], ['close','收盘'], ['close_change','涨跌'],
  ['close_rank_500','500日分位'], ['amplitude_60','60日振幅'], ['cap_k_date','关键K日期'],
  ['cap_k_change','关键K涨幅'], ['cap_k_low','防守位'], ['distance_over_cap_low','防守空间'],
  ['volume_ratio','缩量比'], ['white_vs_yellow','白黄线'], ['kdj_j','KDJ J'],
];
const originals = [['report','日报 MD'], ['result','结果 JSON'], ['script','扫描脚本 PY']];
const pct = new Set(['close_change','close_rank_500','amplitude_60','cap_k_change','distance_over_cap_low','volume_ratio']);
const ISO = /^\d{4}-\d{2}-\d{2}$/;
let pending;

function element(tag,text='') {
  const node=document.createElement(tag);
  node.textContent=text;
  return node;
}

export function perfectPatternQuery(resolution,today) {
  const {entry,intent={}}=resolution;
  if(entry?.source_date || intent.source_date) return {close_date:entry?.source_date || intent.source_date};
  const observation=intent.observation_date || intent.legacy_date || (intent.mode==='current' || intent.mode==='latest' ? today : null);
  return observation ? {observation_date:observation} : null;
}

function renderGroup(body,title,rows) {
  if(!rows.length) return;
  body.append(element('h4',title));
  const scroll=element('div');
  scroll.style.overflowX='auto';
  const table=element('table');
  const header=element('tr');
  for(const [,label] of fields) header.append(element('th',label));
  const thead=element('thead');
  thead.append(header);
  const tbody=element('tbody');
  for(const row of rows) {
    const tr=element('tr');
    for(const [key] of fields) {
      const value=row[key];
      const cell=typeof value==='number' && Number.isFinite(value)
        ? pct.has(key) ? (value*100).toFixed(2)+'%' : value.toFixed(2)
        : value ?? '待核';
      tr.append(element('td',cell));
    }
    tbody.append(tr);
  }
  table.append(thead,tbody);
  scroll.append(table);
  body.append(scroll);
}

function render(panel,base,data) {
  const {counts}=data;
  panel.firstElementChild.textContent=`完美图形 · ${counts.core} 核心 + ${counts.reserve} 备选`;
  const body=panel.lastElementChild;
  const riskBasis={EXACT_CLOSE_RISK:'同日风险核验',NEXT_SESSION_RISK:'次日风险核验'}[data.risk_basis]??'风险资料未绑定';
  body.replaceChildren(
    element('p',`来源 ${data.close_date} 收盘 · 观察 ${data.observation_date} · ${data.status}`),
    element('p',`扫描 ${counts.scanned} 只 · W>Y ${counts.trend_up} 只 · 风险待核 ${counts.risk_unknown} 只 · 风险排除 ${counts.risk_excluded} 只`),
    element('p',`${riskBasis}${data.risk_date?' '+data.risk_date:''} · 仅供研究`),
  );
  const files=element('ul');
  for(const [kind,label] of originals) {
    const ref=data.files[kind];
    const li=element('li');
    const link=element('a',label);
    link.href=`${base}/perfect-pattern/${data.close_date}/original/${kind}?${new URLSearchParams({sha256:ref.sha256})}`;
    link.title=`${ref.name} · ${ref.bytes} B · SHA-256 ${ref.sha256}`;
    li.append(link);
    const drive=data.drive_originals?.[kind];
    if(typeof drive==='string' && drive.startsWith('https://drive.google.com/')) {
      const original=element('a','Drive 原件');
      original.href=drive;
      li.append(document.createTextNode(' · '),original);
    }
    files.append(li);
  }
  body.append(files);
  renderGroup(body,'核心档',data.rows.filter(row=>row.tier==='CORE_LE35'));
  renderGroup(body,'备选档',data.rows.filter(row=>row.tier==='RESERVE_GT35_LE45'));
  renderGroup(body,'风险待核',data.unknown_rows);
}

export async function refreshPerfectPattern(base,groupFilters,resolution,today) {
  if(!groupFilters) return;
  pending?.abort();
  const request=new AbortController();
  pending=request;
  let panel=document.getElementById('perfectPatternGroup');
  if(!panel) {
    panel=element('details');
    panel.id='perfectPatternGroup';
    panel.className='evidence-panel';
    panel.append(element('summary','完美图形'),element('div'));
    const main=groupFilters.closest('.layout')?.querySelector('main');
    if(main) main.prepend(panel);
    else (groupFilters.closest('section')??groupFilters).after(panel);
  }
  const body=panel.lastElementChild;
  panel.firstElementChild.textContent='完美图形';
  const query=perfectPatternQuery(resolution,today);
  const unavailable='该日完美图形尚未物化 · CANNOT_CONFIRM';
  body.replaceChildren(element('p',query?'正在核对该日原件…':unavailable));
  if(!query || !ISO.test(Object.values(query)[0])) {
    body.replaceChildren(element('p',unavailable));
    return;
  }
  try {
    const response=await fetch(base+'/perfect-pattern?'+new URLSearchParams(query),
      {signal:request.signal,credentials:'same-origin',redirect:'error',cache:'no-store'});
    if(!response.ok) throw Error('PERFECT_PATTERN_READ_FAILED');
    const data=await response.json();
    if(request.signal.aborted) return;
    const dateMatches=query.close_date===data.close_date || query.observation_date===data.observation_date;
    if(!dateMatches || !ISO.test(data.close_date) || !ISO.test(data.observation_date)
        || data.schema!=='v4.workbench.perfect_pattern.v1' || !['READY','PARTIAL'].includes(data.status)
        || !data.counts || !data.files || !Array.isArray(data.rows) || !Array.isArray(data.unknown_rows)) throw Error('PERFECT_PATTERN_UNAVAILABLE');
    render(panel,base,data);
  } catch {
    if(!request.signal.aborted) body.replaceChildren(element('p',unavailable));
  }
}
