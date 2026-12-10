import {sortHistoryRates,rateLabel,historyRate} from '../../rate-sort.mjs';
import {loadPerfectPattern} from './perfect-pattern-left.mjs';
import {bindExplicitArchiveDay,requestedEntry,resolveCatalogRequest,entryUrl,preferredCatalogEntry,shanghaiToday,requestedSelectionFromSearch,resolveRequestedSelection,stockSelectionUrl} from '../../entry-date.mjs?v=workbench-archive-binding-v1';
import {reconcileCandidateButtons} from './stock-list.mjs';
import {matchesClassification} from '../../classification-local.mjs';
import {PARTIAL_POSITIVE_QFQ,renderDailyChart,validateDailyChart} from './formula-daily-chart.mjs?v=workbench-archive-binding-v1';
import {createFormulaF10Cards,isFormulaF10Completion} from './formula-f10.mjs';
const candidateSourceNote=s=>`行情日 ${s?.observation_date??'未知'} · 候选来源日 ${day?.source_date??'未绑定'}`;
function observationCoverageLabel(coverage){
 if(!coverage)return '';
 const expected=coverage.expected_count??'未知',valid=coverage.valid_count??'未知';
 const state=coverage.status==='UNKNOWN_MISSING'?`未知，有效未知 / 应有 ${expected}`:
  coverage.status==='ZERO_VALID'?`0 有效 / 应有 ${expected}`:
  coverage.status==='EMPTY'?'空范围 0 / 应有 0':
  coverage.status==='PARTIAL'?`部分，有效 ${valid} / 应有 ${expected}`:
  coverage.status==='COMPLETE'?`完整，有效 ${valid} / 应有 ${expected}`:`有效 ${valid} / 应有 ${expected}`;
 const missing=Number.isSafeInteger(coverage.missing_count)&&coverage.missing_count>0?` · 缺 ${coverage.missing_count}`:'';
 const reasons=(coverage.reasons??[]).map(reason=>({
  NO_BOUND_INTRADAY_SNAPSHOT:'当日快照未绑定',
  ZERO_VALID_OBSERVATION_ROWS:'没有已绑定行',
  MISSING_CANDIDATE_OBSERVATION_ROWS:'源产品观察范围未全覆盖',
  EMPTY_EXPECTED_CANDIDATE_SCOPE:'源产品候选范围为空',
 }[reason]??reason));
 return `源产品观察范围覆盖 ${state}${missing}${reasons.length?' · '+reasons.join('、'):''}`;
}
const observationHeader=(snapshot,now)=>{
 const base=snapshot?.capture_kind==='OFFICIAL_DAILY_ARCHIVE'?`官方日包收盘行情 · ${candidateSourceNote(snapshot)} · 行情源精确时刻 UNKNOWN · 保存 ${snapshot.recorded_at} · 行情覆盖 ${snapshot.rows.filter(r=>r.status==='DATED_DAILY_ARCHIVE').length}/${snapshot.rows.length}`:originalObservationHeader(snapshot,now);
 const coverage=observationCoverageLabel(observationCoverage);
 return coverage?`${base} · ${coverage}`:base;
};
function renderObservationMini(snapshot) {
 const mini=document.getElementById('observationMini');
 if(!mini)return;
 const coverage=observationCoverageLabel(observationCoverage);
 mini.style.whiteSpace='pre-line';
 mini.style.overflowWrap='anywhere';
 mini.style.textOverflow='clip';
 mini.style.maxHeight='none';
 mini.style.lineHeight='1.4';
 if(snapshot?.capture_kind==='OFFICIAL_DAILY_ARCHIVE'){
  const valid=snapshot.rows.filter(row=>row.status==='DATED_DAILY_ARCHIVE').length;
  mini.textContent=`来源日 ${day?.source_date??'未知'} · 观察日 ${snapshot.observation_date??day?.observation_date??'未知'}\n官方日包收盘行情 · ${valid}/${snapshot.rows.length} 行${coverage?'\n'+coverage:''}`;
 }else if(coverage){
  const dates=`来源日 ${day?.source_date??'未知'} · 观察日 ${day?.observation_date??'未知'}`;
  const base=!snapshot?'盘中快照未绑定':mini.textContent;
  mini.textContent=`${dates}\n${base}\n${coverage}`;
 }else if(!snapshot&&day){
  mini.textContent=`来源日 ${day.source_date} · 观察日 ${day.observation_date}\n已发布候选资料 · 盘中快照覆盖待核`;
 }
}
const renderPhase=(...args)=>{originalRenderPhase(...args);renderObservationMini(args[1])};
const renderContext=(...args)=>{originalRenderContext(...args);renderObservationMini(args[1])};
import {sortStocks,sortDisplayStocks,displayQuote,rowValidity,STATUS_ZH,shanghaiParts,validateSnapshot,volumeLabel,volumeCoverage,priceLabel,amountLabel} from '../../observation-local.mjs';
import {renderContext as originalRenderContext,renderPhase as originalRenderPhase,observationHeader as originalObservationHeader} from './workbench-context.mjs';
import {loadProjection} from '../src/projection-view.mjs';
import {validateDay,loadJson} from '../src/model.mjs';
import {isTop200ForSelection,validateTop200Payload} from '../../top200-group.mjs';
import {GROUPS,configureGroups,stateLabel,displayName,filterStocks,groupLabels,validateChartMatch,validateV192Group,v192Summary,quoteContext} from '../src/workbench-model.mjs';
import {validateCompany,explanationFacts,independentTiming,beginCompanyRequest,isCurrentCompanyRequest,renderCompanyStatus} from '../../company-local.mjs';
const $=id=>document.getElementById(id),node=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;return n};
const integrationBase=document.querySelector('meta[name=framework-api-base]')?.content??'';const apiBound=integrationBase.startsWith('/')&&!integrationBase.startsWith('//')&&new URL(integrationBase,location.href).origin===location.origin;
const preview=document.querySelector('meta[name=offline-review-fixture]')?.content==='true';$('previewBadge').hidden=!preview;
const formulaGroupLabels={b23_entry:'192选股',pb2_confirm:'回测选股'};
const formulaGroupIds=Object.keys(formulaGroupLabels);
const formulaStates=new Set(['TRUE','FALSE','UNKNOWN']);
function hasFormulaGroupKeys(value){
 return value&&Object.keys(value).length===formulaGroupIds.length&&formulaGroupIds.every(id=>Object.hasOwn(value,id));
}
function isIdentityQuarantined(row){
 return row?.eligible_candidate===false&&row.classification?.identity_status==='IDENTITY_CONFLICT_NAME';
}
function validFormulaRows(rows,counts,quarantinedCount){
 if(!Number.isSafeInteger(quarantinedCount)||quarantinedCount<0)return false;
 const totals=Object.fromEntries(formulaGroupIds.map(id=>[id,0]));
 let quarantined=0;
 for(const row of rows){
  const states=row.group_states;
  if(row.v192_member||!hasFormulaGroupKeys(states)||!formulaGroupIds.every(id=>formulaStates.has(states[id])))return false;
  if(isIdentityQuarantined(row)&&
    row.classification.classification===null&&formulaGroupIds.every(id=>states[id]==='UNKNOWN')){
   quarantined++;
   continue;
  }
  if(row.eligible_candidate!==true||!formulaGroupIds.some(id=>states[id]==='TRUE'))return false;
  for(const id of formulaGroupIds)if(states[id]==='TRUE')totals[id]++;
 }
 return quarantined===quarantinedCount&&formulaGroupIds.every(id=>
  counts[id]===null?totals[id]===0:counts[id]===totals[id]);
}
function validateWorkbenchDay(value){
 const bound=validateDay(value);
 if(preview)return bound;
 const {labels,group_counts:counts,group_evidence:evidence,artifact,status,
  quarantined_identity_count:quarantinedCount=0}=bound.formula_groups??{};
 if(hasFormulaGroupKeys(labels)&&formulaGroupIds.every(id=>labels[id]===formulaGroupLabels[id])&&hasFormulaGroupKeys(counts)){
  if(status==='READY'&&formulaGroupIds.some(id=>counts[id]>0)&&validFormulaRows(bound.rows,counts,quarantinedCount))return bound;
  if(status==='READY_EMPTY'&&formulaGroupIds.every(id=>counts[id]===0)&&validFormulaRows(bound.rows,counts,quarantinedCount))return bound;
  if(status==='PARTIAL'&&hasFormulaGroupKeys(evidence)&&
   formulaGroupIds.some(id=>counts[id]===null)&&formulaGroupIds.some(id=>Number.isSafeInteger(counts[id]))&&
   /^[0-9a-f]{64}$/.test(artifact?.sha256??'')&&
   formulaGroupIds.every(id=>counts[id]===null?evidence[id]?.status==='CANNOT_CONFIRM':
    Number.isSafeInteger(counts[id])&&counts[id]>=0&&evidence[id]?.count===counts[id]&&
    evidence[id]?.status===(counts[id]?'READY':'READY_EMPTY')&&evidence[id]?.source_sha256===artifact.sha256)&&
   validFormulaRows(bound.rows,counts,quarantinedCount))return bound;
  if(!bound.rows.length&&status==='CANNOT_CONFIRM_NOT_MATERIALIZED'&&formulaGroupIds.every(id=>counts[id]===null))return bound;
 }
 return {...bound,rows:[],scope_count:0,formula_groups:{labels:formulaGroupLabels,
  group_counts:Object.fromEntries(formulaGroupIds.map(id=>[id,null])),
  status:'CANNOT_CONFIRM_NOT_MATERIALIZED'}};
}
function requireCompanion(value,bound){
 if(bound?.composite_publication_id&&(value?.revision!==bound.revision||
  value.composite_publication_id!==bound.composite_publication_id))throw Error('WORKBENCH_COMPANION_REVISION_CONFLICT');
 return value;
}
function validMarketContextSnapshot(snapshot,currentDay,ownerRevision){
 return snapshot?.schema==='OBSERVATION_SNAPSHOT_VIEW_V1'
  &&snapshot.source_date===currentDay.source_date
  &&snapshot.observation_date===currentDay.observation_date
  &&snapshot.source_generation===currentDay.generation
  &&snapshot.input_sha256===currentDay.input_sha256
  &&(!ownerRevision||snapshot.parent_admission_sha256===ownerRevision)
  &&snapshot.analysis_admission==='NOT_GRANTED'
  &&snapshot.formula_review==='PENDING'
  &&snapshot.RESEARCH_ONLY===true
  &&snapshot.production_allowed===false
  &&snapshot.buy_gate_updated===false
  &&snapshot.orders_sent===false
  &&snapshot.context&&typeof snapshot.context==='object'
  &&!Array.isArray(snapshot.context);
}
function validateObservationResponse(value,currentDay,revision){
 requireCompanion(value,currentDay);
 const snapshot=value?.latest??null,coverage=value?.coverage;
 if(snapshot)requireCompanion(snapshot,currentDay);
 const ownerRevision=currentDay.composite_publication_id?currentDay.generation:revision;
 const visibleRows=currentDay.rows.filter(row=>row.eligible_candidate===true),visible=new Set(visibleRows.map(row=>row.symbol));
 if(visible.size!==visibleRows.length)throw Error('OBSERVATION_VISIBLE_ROSTER_DUPLICATE');
 if(!coverage){
  const legacy=validateSnapshot(snapshot,currentDay,ownerRevision);
  return {snapshot:legacy,visibleSnapshot:legacy,missingVisibleSymbols:new Set,coverage:null};
 }
 if(coverage.schema!=='V4_WORKBENCH_OBSERVATION_COVERAGE_V1'||
  coverage.scope_kind!=='SOURCE_PRODUCT'||
  coverage.source_date!==currentDay.source_date||coverage.observation_date!==currentDay.observation_date||
  value.source_date!=null&&value.source_date!==currentDay.source_date||
  value.observation_date!=null&&value.observation_date!==currentDay.observation_date||
  coverage.generation!==currentDay.generation||coverage.input_sha256!==currentDay.input_sha256||
  coverage.numeric_manifest?.path!==currentDay.numeric_manifest?.path||coverage.numeric_manifest?.sha256!==currentDay.numeric_manifest?.sha256||
  coverage.RESEARCH_ONLY!==true||coverage.production_allowed!==false||coverage.buy_gate_updated!==false||coverage.orders_sent!==false||
  !Array.isArray(coverage.reasons)||coverage.reasons.some(reason=>typeof reason!=='string'||!reason.trim())||
  value.RESEARCH_ONLY!==true||value.production_allowed!==false||value.buy_gate_updated!==false||value.orders_sent!==false)
  throw Error('OBSERVATION_COVERAGE_BINDING');
 if(coverage.status==='UNKNOWN_MISSING'){
  if((coverage.expected_count!==null&&(!Number.isSafeInteger(coverage.expected_count)||coverage.expected_count<0))||snapshot!==null||
   coverage.observed_count!==null||coverage.valid_count!==null||coverage.missing_count!==null||
   value.status!=='UNKNOWN_NO_BOUND_INTRADAY_SNAPSHOT')throw Error('OBSERVATION_COVERAGE_UNKNOWN_CONFLICT');
  const visibleSnapshot=projectVisibleObservationSnapshot(null,currentDay,visibleRows);
  return {snapshot:null,visibleSnapshot,missingVisibleSymbols:new Set(visible),coverage};
 }
 if(!snapshot||value.status!=='STORED_ONLY'||!Number.isSafeInteger(coverage.expected_count)||coverage.expected_count<0||!Array.isArray(snapshot.rows))
  throw Error('OBSERVATION_COVERAGE_SCOPE');
 const seen=new Set;
 for(const row of snapshot.rows){
  if(!row||typeof row.symbol!=='string'||!/^\d{6}\.(SH|SZ|BJ)$/.test(row.symbol)||seen.has(row.symbol))throw Error('OBSERVATION_COVERAGE_ROW_IDENTITY');
  seen.add(row.symbol);
 }
 const observed=seen.size,valid=snapshot.rows.filter(row=>!row.error).length,missing=coverage.expected_count-valid;
 const status=coverage.expected_count===0?'EMPTY':valid===0?'ZERO_VALID':valid<coverage.expected_count?'PARTIAL':'COMPLETE';
 if(observed>coverage.expected_count||coverage.observed_count!==observed||
  !Number.isSafeInteger(coverage.valid_count)||coverage.valid_count<0||coverage.valid_count>observed||
  coverage.valid_count!==valid||missing<0||coverage.missing_count!==missing||coverage.status!==status)
  throw Error('OBSERVATION_COVERAGE_COUNTS_CONFLICT');
 const validated=validateCoveredObservationSnapshot(snapshot,currentDay,ownerRevision);
 const visibleSnapshot=projectVisibleObservationSnapshot(validated,currentDay,visibleRows);
 const available=new Set(snapshot.rows.filter(row=>!row.error).map(row=>row.symbol));
 const missingVisibleSymbols=new Set(visibleRows.filter(row=>!available.has(row.symbol)).map(row=>row.symbol));
 return {snapshot:validated,visibleSnapshot,missingVisibleSymbols,coverage};
}
function validateCoveredObservationSnapshot(snapshot,currentDay,revision){
 if(snapshot.schema!=='OBSERVATION_SNAPSHOT_VIEW_V1'||snapshot.source_date!==currentDay.source_date||
  snapshot.observation_date!==currentDay.observation_date||snapshot.source_generation!==currentDay.generation||
  snapshot.input_sha256!==currentDay.input_sha256||snapshot.parent_admission_sha256!==currentDay.generation||
  (revision&&snapshot.parent_admission_sha256!==revision)||snapshot.analysis_admission!=='NOT_GRANTED'||
  snapshot.formula_review!=='PENDING'||!Array.isArray(snapshot.rows)||
  !snapshot.context||typeof snapshot.context!=='object'||Array.isArray(snapshot.context)||
  !/^[a-f0-9]{64}$/.test(snapshot.daily_contract_sha256??'')||
  snapshot.context_sha256!==null&&snapshot.context_sha256!==undefined&&!/^[a-f0-9]{64}$/.test(snapshot.context_sha256)||
  !/^[a-f0-9]{64}$/.test(snapshot.snapshot_sha256??'')||
  snapshot.RESEARCH_ONLY!==true||snapshot.production_allowed!==false||snapshot.buy_gate_updated!==false||snapshot.orders_sent!==false)
  throw Error('OBSERVATION_COVERAGE_SNAPSHOT_IDENTITY');
 return snapshot;
}
function projectVisibleObservationSnapshot(snapshot,currentDay,visibleRows){
 const sourceRows=new Map((snapshot?.rows??[]).map(row=>[row.symbol,row]));
 const rows=visibleRows.map(row=>{const source=sourceRows.get(row.symbol);return !source||source.error?unavailableObservationRow(row.symbol,source?.error):source});
 const base=snapshot??{
  schema:'OBSERVATION_SNAPSHOT_VIEW_V1',source_date:currentDay.source_date,
  observation_date:currentDay.observation_date,source_generation:currentDay.generation,
  input_sha256:currentDay.input_sha256,parent_admission_sha256:currentDay.generation,
  analysis_admission:'NOT_GRANTED',formula_review:'PENDING',
  RESEARCH_ONLY:true,production_allowed:false,buy_gate_updated:false,orders_sent:false,
 };
 return {...base,rows};
}
function unavailableObservationRow(symbol,error=null){
 return {symbol,status:error?'UNKNOWN_SOURCE_OBSERVATION_ERROR':'UNKNOWN_NOT_IN_SAVED_OBSERVATION_SCOPE',error:error??null,source_asof:null,
  observed_at_upper_bound:null,currency:null,price:null,amount_source:null,
  change_percent_source:null,percent_change_rank_eligible:false,volume_rank_eligible:false,
  comparable_volume_shares:null};
}
function displayQuoteContext(stock,currentDay){
 const context=quoteContext(currentDay,stock),reference=context?.source_close_reference;
 return context?.source_selector_sha256&&reference?.selector?.sha256!==context.source_selector_sha256
  ?{...context,source_close_reference:null}:context;
}
function resolveDisplayQuote(stock,currentDay,snapshot){
 return displayQuote(stock,displayQuoteContext(stock,currentDay),snapshot);
}
function missingObservationReason(symbol){
 if(!missingObservationSymbols.has(symbol))return null;
 const row=visibleObservationSnapshot?.rows.find(item=>item.symbol===symbol),sourceError=row?.status==='UNKNOWN_SOURCE_OBSERVATION_ERROR'?row.error:null,
  errorText=typeof sourceError==='string'?sourceError:sourceError?JSON.stringify(sourceError):'';
 return observationCoverage?.status==='UNKNOWN_MISSING'?'当日源产品观察快照未绑定':errorText?`本股观察采集失败：${errorText}`:'本股未出现在已保存的源产品观察集';
}
const f10Cards=createFormulaF10Cards(document,async(url,signal)=>{
 const bound=day;
 const value=await loadJson(url,(target,options)=>fetch(target,{...options,signal}));
 return requireCompanion(value,bound);
});
const originalTitle=document.title,originalTexts=[['.brand small','原公式研究 · 原图优先'],['.sidebar-title .subtle','四组数值候选 · 风险待核另列'],['label[for="stockSort"]','股票栏排序（不改变四组数值候选 · 风险待核另列）'],['.evidence-intro','海外资料仅解释环境与风险，不改四组数值候选 · 风险待核另列、评分或资格。原式数值命中 ≠ 图审通过 ≠ 买点。'],['.scope-banner','数值命中 ≠ 图审通过 ≠ 监测激活 ≠ 买点确认。完整公式独审仍待完成；仅供研究，不下单。']];
function configureDayGroups(currentDay) {
 const formulaGroups=currentDay?.formula_groups;
 f10Cards.configure(Boolean(formulaGroups));
 configureGroups(currentDay);
 if(formulaGroups){
  for(const key of Object.keys(GROUPS))delete GROUPS[key];
  Object.assign(GROUPS,formulaGroups.labels);
  if(!['all','top200','perfect-pattern'].includes(group)&&!Object.hasOwn(GROUPS,group))group='all';
 }
 const scope=$('scope');
 scope.hidden=Boolean(formulaGroups);
 $('originalScreenshot').hidden=Boolean(formulaGroups);
 $('interactivePanel').querySelector('h2').textContent=formulaGroups?'前复权日K':'原式图';
 $('showStockRates').disabled=Boolean(formulaGroups);
 document.querySelector('label[for="scope"]').hidden=Boolean(formulaGroups);
 for(const option of $('stockSort').options){
  if(!/^d[25]_/.test(option.value))continue;
  option.hidden=Boolean(formulaGroups);
  option.disabled=Boolean(formulaGroups);
 }
 for(const header of document.querySelectorAll('[data-stock-sort="d2"], [data-stock-sort="d5"]'))header.disabled=Boolean(formulaGroups);
 if(formulaGroups&&/^d[25]_/.test($('stockSort').value))$('stockSort').value='name_asc';
 setRulePresentation(currentDay);
}
function setReviewBadge(currentDay){
 const badge=document.querySelector('.review-badge');if(!badge)return;
 badge.textContent=selected?.price_only?'仅看日K · 未入候选':!currentDay||currentDay.formula_groups?'两组收盘候选':
  currentDay.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2'?'技能R2候选 · 研究展示':'原式待审 · 研究展示';
}
function setRulePresentation(day){const skill=day?.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2',texts=['Z哥技能R2研究 · 原图优先','九组技能数值候选 · 待核和风险另列','股票栏排序（不改变技能数值分组）','海外资料仅作背景；技能R2数值命中与图审结论分别显示。','数值命中、图审结论和风险待核分别记录；仅供研究，不下单。'];const formulaTexts=['用户公式选股','192选股 · 回测选股','股票栏排序','海外资料用于研究背景。','本批展示两份公式的收盘命中。'];
 const formula=!day||Boolean(day.formula_groups);
 document.title=formula?'跨市场观察工作台 · 用户公式选股':skill?'跨市场观察工作台 · Z哥技能R2':originalTitle;
 originalTexts.forEach(([selector,old],i)=>{const element=document.querySelector(selector);if(element)element.textContent=formula?formulaTexts[i]:skill?texts[i]:old});
 setReviewBadge(day);
}
let day=null,chartSet=null,charts=new Map,names={},selected=null,group='all',page=0,loadToken=0,stockToken=0,filtered=[];const pageSize=40;
let useTop200WhenReady=false;
let pendingView=null;
let top200Rows=[],top200State='NOT_LOADED',top200Reason='本日 Top200 待读取';
function top200FilterLabel(){if(top200State==='READY')return `Top200 ${top200Rows.length}`;if(top200State==='PARTIAL')return `Top200 ${top200Rows.length}/200 · 部分`;if(top200State==='EMPTY')return 'Top200 尚未物化';if(top200State==='CANNOT_CONFIRM')return 'Top200 待核';return 'Top200 读取中';}
export {requestedSelectionFromSearch,resolveRequestedSelection};
let projections=new Map,projectionAbort=null,interactiveLoaded=null,clearDailyChart=null;
const dailyChartHost=node('div','');
dailyChartHost.id='formulaDailyChart';
dailyChartHost.hidden=true;
$('interactiveChart').before(dailyChartHost);
let observationSnapshot=null,visibleObservationSnapshot=null,observationCoverage=null,missingObservationSymbols=new Set,marketContextSnapshot=null,observationRows=new Map,observationToken=0,timeContract=null,lastClockSignature=null,observationLoading=false,lastObservationRead=0;
let researchCalendarDays=[],entryIntent=null,entryBinding=null;
let currentSessionCalendar=null;
const resolveEntry=(intent,entries=researchCalendarDays)=>resolveCatalogRequest(intent,entries,new Date(),currentSessionCalendar);
const catalogKey=entry=>entry.source_date+(entry.revision?'|'+entry.revision:'');
const preferredDay=preferredCatalogEntry;
function syncResearchCalendar(){
 const current=entryBinding?.entry,input=$('researchCalendar');
 input.value=current?.observation_date??entryIntent?.observation_date??entryIntent?.source_date??entryIntent?.legacy_date??'';
 const dateLabel=current?`观察 ${current.observation_date} · 来源 ${current.source_date} 收盘`:`${input.value} ${entryBinding?.status??'未物化'} · CANNOT_CONFIRM`;
 const fallback=entryBinding?.fallback;
 const closure=fallback==='NONTRADING_WEEKEND'?'周末休市':'交易所休市';
 $('researchDateStatus').textContent=fallback
  ?`今日 ${entryIntent.observation_date} ${closure} · 最近已物化 · ${dateLabel}`
  :dateLabel;
}
function setResolvedEntry(resolution){
 entryBinding=resolution;entryIntent=resolution.intent;
 const entry=resolution.entry,select=$('date'),key=entry?catalogKey(entry):(entryIntent.observation_date??entryIntent.source_date??entryIntent.legacy_date??'');
 let option=Array.from(select.options).find(item=>item.value===key);
 if(!option){option=node('option',key+(entry?'':' · 未物化 / CANNOT_CONFIRM'));option.value=key;select.append(option)}select.value=key;
 history.replaceState(null,'',entryUrl(location.href,entryIntent));syncResearchCalendar();
}
function selectResearchDay(entry,{latest=false}={}){followLatestResearchDay=latest;entryIntent=latest?{mode:'latest'}:{mode:'source',source_date:entry.source_date,observation_date:entry.observation_date};setResolvedEntry(resolveEntry(entryIntent));return loadDay();}
$('researchCalendar').onchange=()=>{const value=$('researchCalendar').value;if(!value)return;followLatestResearchDay=false;entryIntent={mode:'observation',observation_date:value};setResolvedEntry(resolveEntry(entryIntent));return loadDay();};
$('researchLatest').onclick=()=>{const entry=preferredDay(researchCalendarDays);if(!entry){$('researchDateStatus').textContent='尚无已物化研究日 · CANNOT_CONFIRM';return}return selectResearchDay(entry,{latest:true});};
const currentButton=node('button','跟随今天');currentButton.type='button';currentButton.id='researchCurrent';$('researchLatest').before(currentButton);
currentButton.onclick=()=>{followLatestResearchDay=true;entryIntent={mode:'current'};setResolvedEntry(resolveEntry(entryIntent));return loadDay();};
function refreshCurrentDay(){
 if(entryIntent?.mode!=='current'||entryIntent.observation_date===shanghaiToday())return;
 entryIntent={mode:'current'};setResolvedEntry(resolveEntry(entryIntent));loadDay();window.StockPanelHost.refreshSavedSources();
}

function lockR2Attempts(select,entries){const r2=new Map(entries.filter(e=>e.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2'&&e.revision).map(e=>[e.source_date,e]));for(const entry of entries){if(entry.revision)continue;const option=Array.from(select.options).find(o=>o.value===entry.source_date);if(option)option.disabled=r2.has(entry.source_date);}return r2}
const selection=()=>{const [date,revision]=$('date').value.split('|');return {date,revision}};
const endpoint=part=>preview?`./preview/${part==='history'?'history.json':part==='charts'?'charts.json':part==='projections'?'projections.json':part.startsWith('company/')?part+'.json':'day.json'}`:`${integrationBase}/${part==='history'?'history':`days/${selection().date}${part==='day'?'':part==='charts'?'/charts':part==='projections'?'/projections':'/'+part}${selection().revision?'?revision='+selection().revision:''}`}`;
const name=r=>displayName(r,names);
function safeLink(label,url){try{const u=new URL(url,location.href);if(!['http:','https:'].includes(u.protocol))return node('span',label);const a=node('a',label);a.href=u.href;a.target='_blank';a.rel='noopener noreferrer';return a}catch{return node('span',label)}}
let v192ReadToken=0;
async function readV192Group(bound){
 if(bound.formula_groups)return bound;
 let value;
 try{value=validateV192Group(requireCompanion(await loadJson(endpoint('v192')),bound),bound)}
 catch(error){value={schema:'V4_WORKBENCH_V192_GROUP_V1',group_id:'v192',label:'v1.9.2候选',status:'CANNOT_CONFIRM',reason:error.message,rows:[],count:0,source_date:bound.source_date,observation_date:bound.observation_date,generation:bound.generation,input_sha256:bound.input_sha256,selector_sha256:bound.source_selector_sha256,numeric_manifest:bound.numeric_manifest,rank_usage_boundary:'RANK_FOR_REVIEW_ONLY_NOT_BUY_PRIORITY',historical_PIT:false,RESEARCH_ONLY:true,production_allowed:false,buy_gate_updated:false,orders_sent:false};}
 return {...bound,v192_group:value};
}
async function refreshV192Group(render=true){
 const bound=day,mine=++v192ReadToken;if(!bound||bound.formula_groups)return;
 const next=await readV192Group(bound);
 if(mine!==v192ReadToken||day!==bound)return;
 day=next;
 const value=next.v192_group;
 if(render){window.StockPanelHost.bindDay(day);renderFilters();renderSecondary();const refreshed=group==='v192'&&value.rows.find(row=>row.symbol===selected?.symbol);if(refreshed)selectStock(refreshed);else renderList(false);}
}
let perfectPattern=null, perfectFailed=false;
const perfectLinks=node('div','');
perfectLinks.hidden=true;
$('listCount').after(perfectLinks);
async function refreshPerfectGroup(bound,token){
 try{
  const result=await loadPerfectPattern(integrationBase,bound,loadJson);
  if(token!==loadToken||!sameResearchVersion(day,bound))return;
  perfectPattern=result;
 }catch{
  if(token!==loadToken||!sameResearchVersion(day,bound))return;
  perfectFailed=true;
 }
 renderFilters();if(group==='perfect-pattern')renderList();
}
function selectPerfectStock(row){
 const member=day.rows.find(item=>item.symbol===row.symbol);
 if(member){
  selectStock(member);
 }else{
  const stock={...row,perfect_only:true};
  selected=stock;
  const token=++stockToken;
  clearInteractive();f10Cards.cancel();window.StockPanelHost.clearCompany();
  $('content').hidden=false;$('loadingState').textContent='';
  $('stockName').textContent=row.name;$('stockCode').textContent=row.symbol;
  $('dates').textContent=`源数据 ${day.source_date} · 观察日期 ${day.observation_date} · 非实时行情`;
  $('groupChips').replaceChildren(node('span',row.tier));
  $('stateLabels').replaceChildren(node('p','该股票来自完美图形研究名单。'));
  $('numericDetails').textContent=JSON.stringify(row,null,2);
  $('classificationSummary').replaceChildren();
  $('companySummary').replaceChildren(node('p','同日公司资料待核。'));
  $('companyMetrics').replaceChildren();$('companyEvidence').replaceChildren();$('kbSingleResearch').hidden=true;
  $('chartEmpty').hidden=true;$('chartCaption').textContent='';$('chartDetails').textContent='';
  $('originalChart').hidden=true;$('originalChart').removeAttribute('src');$('openOriginal').hidden=true;
  selectedObservation(stock);renderList(false);void loadInteractive(stock,token,{chartOnly:true});
 }
 $('selectedGroup').textContent=`完美图形选股 · ${row.tier}${row.risk_pending?' · 风险待核':''}`;
}
function pageForPreferredSymbol(rows,symbol,currentPage){
 const index=symbol?rows.findIndex(row=>row.symbol===symbol):-1;
 return index<0?currentPage:Math.floor(index/pageSize);
}
function renderPerfectList(selectFirst,preferredSymbol){
 const query=$('query').value.trim().toLowerCase();
 const rows=perfectPattern?.rows??[];
 filtered=rows.filter(row=>`${row.symbol} ${row.name}`.toLowerCase().includes(query));
 const pages=Math.max(1,Math.ceil(filtered.length/pageSize));
 page=Math.min(Math.max(0,pageForPreferredSymbol(filtered,preferredSymbol,page)),pages-1);
 const pageRows=filtered.slice(page*pageSize,(page+1)*pageSize);
 const list=$('stockList');list.replaceChildren();
 for(const row of pageRows){
  const button=node('button','');
  button.className='stock-item stock-grid-row';
  button.dataset.symbol=row.symbol;
  button.classList.toggle('active',selected?.symbol===row.symbol);
  const identity=node('span','');
  identity.className='stock-grid-name';
  identity.append(node('strong',row.name),node('small',row.symbol+' · '+row.tier+(row.risk_pending?' · 待核':'')));
  const price=node('span',row.close.toFixed(2));
  price.className='grid-price';
  const change=node('span',(row.change_pct>0?'+':'')+row.change_pct.toFixed(2)+'%');
  change.className=row.change_pct>=0?'up':'down';
  button.append(identity,price,change,...['grid-amount','grid-rate','grid-rate'].map(name=>Object.assign(node('span','—'),{className:name})));
  button.onclick=()=>selectCurrentStock(row);
  list.append(button);
 }
 const counts=perfectPattern?.counts;
 $('listCount').textContent=counts?`完美图形选股 ${rows.length}只 · 核心 ${counts.core} · 备选 ${counts.reserve} · 风险待核 ${counts.risk_unknown} · 筛选后 ${filtered.length}只`:'完美图形选股 · CANNOT_CONFIRM';
 perfectLinks.replaceChildren();
 for(const [index,[label,url]] of (perfectPattern?.links??[]).entries()){
  if(index)perfectLinks.append(' · ');
  perfectLinks.append(safeLink(label,url));
 }
 perfectLinks.hidden=false;
 $('listPage').textContent=`第 ${page+1} 页 / 共 ${pages} 页 · 每页 ${pageSize}只`;
 $('prevList').disabled=page===0;$('nextList').disabled=page+1>=pages;updateSortHeaders();
 if(!pageRows.length){
  list.append(node('p',counts?'当前搜索无匹配项':'所选收盘日的名单待核。'));
  selected=null;++stockToken;clearInteractive();f10Cards.cancel();window.StockPanelHost.clearCompany();$('content').hidden=true;
 }else if(preferredSymbol||selectFirst||!selected||!filtered.some(row=>row.symbol===selected.symbol)){
  selectPerfectStock(filtered.find(row=>row.symbol===preferredSymbol)??pageRows[0]);
 }
}
function renderFilters(){
 const scope=$('scope');
 scope.options[0].textContent=`数值候选 · ${day.rows.filter(r=>r.eligible_candidate).length}只`;
 scope.options[1].textContent=`已接入台账（仅冻结候选）· ${day.rows.length}只`;
 const counts=day.formula_groups?.group_counts??Object.fromEntries(Object.keys(GROUPS).map(g=>[g,day.rows.filter(r=>r.group_states[g]==='TRUE').length]));
 const groups=Object.entries(GROUPS).map(([id,label])=>[id,`${label} ${counts[id]??'待物化'}`]);
 const top200Option=['top200',top200FilterLabel()];
 const options=day.formula_groups?[...groups,top200Option]:[['all','全部候选'],...groups,top200Option,['v192',`v1.9.2候选 ${!day.v192_group||day.v192_group.status==='CANNOT_CONFIRM'?'待核 · 数量未知':day.v192_group.status==='PARTIAL'?day.v192_group.valid_count+' / 来源 '+day.v192_group.source_count+' · 待核 '+day.v192_group.pending_count:day.v192_group.count}`],['pending',day.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2'?'数值待核':'有组别待核'],['fifth',day.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2'?'风险复核':'风险 / 待核披露'],...(day.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2'?[['review_keep','图审保留'],['review_watch','图审观察'],['review_defer','图审暂缓']]:[])];
 if(day.formula_groups)options.push(['perfect-pattern',perfectPattern?`完美图形选股 ${perfectPattern.rows.length}`:'完美图形选股 · '+(perfectFailed?'待核':'读取中')]);
 const host=$('groupFilters');
 // A completion refresh may arrive during a click. Keep matching group buttons connected.
 const reuseButtons=Boolean(day.formula_groups)&&host.children.length===options.length&&options.every(([key],index)=>host.children[index].dataset.group===key&&typeof host.children[index].onclick==='function');
 if(!reuseButtons)host.replaceChildren();
 for(const [index,[key,label]] of options.entries()){
  const b=reuseButtons?host.children[index]:node('button',label);
  if(b.textContent!==label)b.textContent=label;
  const formulaEvidence=day.formula_groups?.group_evidence?.[key];
  b.disabled=key==='perfect-pattern'?!perfectPattern:key!=='top200'&&
   (formulaEvidence?formulaEvidence.status==='CANNOT_CONFIRM':day.formula_groups?.status==='CANNOT_CONFIRM_NOT_MATERIALIZED');
  b.classList.toggle('active',key===group);b.setAttribute('aria-pressed',String(key===group));
  if(!reuseButtons){b.type='button';b.dataset.group=key;b.onclick=()=>{useTop200WhenReady=false;group=group===key?'all':key;page=0;renderFilters();renderList(true)};host.append(b);}
 }
 $('classificationQuery').disabled=['top200','perfect-pattern'].includes(group);for(const checkbox of document.querySelectorAll('[data-classification-label]'))checkbox.disabled=['top200','perfect-pattern'].includes(group);
 let modelNote=$('v192GroupStatus');if(!modelNote){modelNote=node('p','');modelNote.id='v192GroupStatus';modelNote.className='field-note';$('groupFilters').after(modelNote)}modelNote.hidden=group!=='v192';modelNote.textContent=v192Summary(day.v192_group)}
function renderTop200List(selectFirst=false,preferredSymbol){
 const query=$('query').value.trim().toLowerCase();
 filtered=query?top200Rows.filter(r=>`${r.symbol} ${r.name}`.toLowerCase().includes(query)):top200Rows;
 page=Math.max(0,Math.min(pageForPreferredSymbol(filtered,preferredSymbol,page),Math.max(0,Math.ceil(filtered.length/pageSize)-1)));
 const list=$('stockList');list.replaceChildren();
 if(!filtered.length){
  const status=top200State==='EMPTY'?`${day.source_date} Top200 尚未物化 · CANNOT_CONFIRM`:top200State==='CANNOT_CONFIRM'?`${day.source_date} Top200 待核 · ${top200Reason}`:top200State==='PARTIAL'?'当前搜索无匹配项':'正在读取本日 Top200…';
  list.append(Object.assign(node('p',status),{className:'stock-list-empty'}));
  $('listCount').textContent=`Top200 · ${top200State==='READY'?'0只匹配':top200State==='PARTIAL'?`${top200Rows.length}/200 部分`:'待确认'} · 排名为D日收盘描述性结果，历史PIT未认证`;
  $('listPage').textContent='';$('prevList').disabled=true;$('nextList').disabled=true;
  selected=null;++stockToken;clearInteractive();f10Cards.cancel();window.StockPanelHost.clearCompany();$('content').hidden=true;$('loadingState').textContent=status;updateSortHeaders();return;
 }
 const pageRows=filtered.slice(page*pageSize,(page+1)*pageSize);
 for(const r of pageRows){
  const b=node('button',''),identity=node('span',''),code=node('small',r.symbol);
  b.className='stock-item stock-grid-row';b.dataset.symbol=r.symbol;b.classList.toggle('active',selected?.symbol===r.symbol);
  identity.className='stock-grid-name';identity.append(node('strong',`${r.rank}. ${r.name}`),code);
  const price=node('span',priceLabel({currency:'CNY',price:r.close})),change=node('span',`${Number(r.change_pct)>0?'+':''}${Number(r.change_pct).toFixed(2)}%`),amount=node('span',amountLabel({currency:'CNY',amount_source:r.amount_cny}));
  price.className='grid-price';change.className=Number(r.change_pct)>=0?'up':'down';amount.className='grid-amount';b.append(identity,price,change,amount);
  for(const horizon of ['D+2','D+5']){const rate=node('span','—');rate.className='grid-rate';rate.title=`Top200独立收盘名单；${horizon}同定义统计未接入`;b.append(rate);}
  b.title=JSON.stringify({rank:r.rank,symbol:r.symbol,source_date:r.source_date,close:r.close,change_pct:r.change_pct,amount_cny:r.amount_cny,daily_gain_rank_eligibility:r.daily_gain_rank_eligibility,historical_pit_eligibility:r.historical_pit_eligibility,history_basis:r.history_basis,visual_review_status:r.visual_review_status});
  b.onclick=()=>selectCurrentStock(r);list.append(b);
 }
 const overlap=day.formula_groups?.status==='CANNOT_CONFIRM_NOT_MATERIALIZED'
  ?'待核（192/PB2 尚未物化）'
  :filtered.filter(r=>day.rows.some(item=>item.eligible_candidate&&item.symbol===r.symbol)).length+'/'+filtered.length;
 $('listCount').textContent=`Top200 ${top200State==='PARTIAL'?`${top200Rows.length}/200 · 部分`:`${top200Rows.length}只`} · 本日192/PB2交付行重合 ${overlap} · 收盘描述性排名，历史PIT未认证\n筛选后 ${filtered.length}只 · 本页 ${pageRows.length}只（${page*pageSize+1}–${page*pageSize+pageRows.length}）`;
 $('listPage').textContent=`第 ${page+1} 页 / 共 ${Math.ceil(filtered.length/pageSize)} 页 · 每页 ${pageSize}只`;
 $('prevList').disabled=page===0;$('nextList').disabled=(page+1)*pageSize>=filtered.length;updateSortHeaders();
 if(preferredSymbol||selectFirst||!selected||!filtered.some(r=>r.symbol===selected.symbol))selectTop200Stock(filtered.find(row=>row.symbol===preferredSymbol)??pageRows[0]);
}
function renderList(selectFirst=false,requestedSelection=null){
 setReviewBadge(day);
 if(!day)return;
 if(selectFirst||pendingView?.group!==group)pendingView=null;
 if(pendingView&&((group==='top200'&&top200State==='NOT_LOADED')||
  (group==='perfect-pattern'&&!perfectPattern&&!perfectFailed)))return null;
 const preferredSymbol=pendingView?.symbol,retainExact=pendingView?.exactDetail,priorPage=page,viewport=$('stockGridViewport');
 const scrollTop=pendingView?.scrollTop??viewport.scrollTop,scrollLeft=pendingView?.scrollLeft??viewport.scrollLeft;
 const restoreViewport=()=>{if(!selectFirst&&page===priorPage){viewport.scrollTop=scrollTop;viewport.scrollLeft=scrollLeft;}};
 pendingView=null;
 perfectLinks.hidden=group!=='perfect-pattern';
 if(group==='perfect-pattern'){renderPerfectList(selectFirst,preferredSymbol);restoreViewport();return null;}
 if(group==='top200'){renderTop200List(selectFirst,preferredSymbol);restoreViewport();return null;}
 const list=$('stockList'),rendered=[];filtered=filterStocks(day,{scope:$('scope').value,query:$('query').value,group,names});filtered=filtered.filter(r=>matchesClassification(r,{query:$('classificationQuery').value,labels:Array.from(document.querySelectorAll('[data-classification-label]:checked')).map(n=>n.value)}));const mode=$('stockSort').value,sourceProductSort=observationCoverage?.scope_kind==='SOURCE_PRODUCT'&&/^(?:price|amount|percent_change|cumulative_volume)_/.test(mode),quoteDisplaySort=/^(?:price|amount|percent_change)_/.test(mode),quoteDay=displayQuoteContext({v192_member:group==='v192'},day);filtered=/^d[25]_/.test(mode)?(group==='v192'?filtered:sortHistoryRates(filtered,group,mode)):quoteDisplaySort?sortDisplayStocks(filtered,{day:quoteDay,snapshot:visibleObservationSnapshot,mode,names}):sourceProductSort?sortStocks(filtered,{snapshot:visibleObservationSnapshot,mode,names}):sortDisplayStocks(filtered,{day:quoteDay,snapshot:observationSnapshot,mode,names});page=Math.max(0,Math.min(page,Math.max(0,Math.ceil(filtered.length/pageSize)-1)));
 const exactRequest=requestedSelection??(retainExact&&preferredSymbol?{status:'REQUESTED',symbol:preferredSymbol}:null);
 const resolved=exactRequest?resolveRequestedSelection(filtered,exactRequest,day.rows):null;
 const initialSelection=resolved?.status==='EXACT_DETAIL'&&!day.formula_groups?{...resolved,status:'NOT_FOUND'}:resolved;if(initialSelection?.status==='MATCHED')page=Math.floor(initialSelection.index/pageSize);page=Math.max(0,Math.min(pageForPreferredSymbol(filtered,preferredSymbol,page),Math.max(0,Math.ceil(filtered.length/pageSize)-1)));
 for(const r of filtered.slice(page*pageSize,(page+1)*pageSize)){const b=node('button','');b.type='button';b.className='stock-item stock-grid-row';b.dataset.symbol=r.symbol;b.dataset.candidateRow='true';b.classList.toggle('active',selected?.symbol===r.symbol);const quote=resolveDisplayQuote(r,day,visibleObservationSnapshot),observed=quote.row,rank=quote.validity.percent,identity=node('span',''),code=node('small',r.symbol);identity.className='stock-grid-name';identity.append(node('strong',name(r)),code);if(quote.role==='SOURCE_DATE_CLOSE_REFERENCE')identity.append(node('small',quote.label));const price=node('span',quote.validity.price.valid?priceLabel(observed):'—'),change=node('span',rank.valid?`${Number(observed.change_percent_source)>0?'+':''}${quote.role==='SOURCE_DATE_CLOSE_REFERENCE'?Number(observed.change_percent_source).toFixed(2):observed.change_percent_source}%`:'—'),amount=node('span',quote.validity.amount.valid?amountLabel(observed):'—');price.className='grid-price';change.className=rank.valid?(Number(observed.change_percent_source)>=0?'up':'down'):'stale';amount.className='grid-amount';b.append(identity,price,change,amount);for(const h of ['d2','d5']){const skill=Boolean(day.formula_groups)||day.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2'||group==='v192',rate=node('span',skill?'—':rateLabel(r,group,h)),value=skill?{}:historyRate(r,group,h);rate.className='grid-rate';if(!skill&&!['nav_smallk','original','nav_pullback','nav_breakout'].includes(group)){const own=node('small',({nav_smallk:'小K',original:'原式',nav_pullback:'回踩',nav_breakout:'突破'})[value.group]??'无命中组');own.style.display='block';rate.append(own);}rate.title=group==='v192'?'v1.9.2同定义D+2/D+5统计未接入':day.formula_groups?'该分组同定义历史统计未物化':skill?'新R2无同定义历史事件，统计未物化':`${value.group??'无命中组'} · ${h} · 正收益/已成熟有效次数；未成熟 ${value.not_matured??'未知'}`;b.append(rate);}b.title=JSON.stringify({symbol:r.symbol,quote_role:quote.role,quote_label:quote.label,source_date:quote.role==='SOURCE_DATE_CLOSE_REFERENCE'?day.source_date:day.observation_date,source_asof:observed?.source_asof,currency:observed?.currency,price_raw:observed?.price,amount_source_yuan:observed?.amount_source,observation_gap:missingObservationReason(r.symbol),amount_kind:quote.role==='SOURCE_DATE_CLOSE_REFERENCE'?'日收盘成交额（原始成交额）':'累计成交额，不是10分钟增量',volume:volumeLabel(observed??{}),state:STATUS_ZH[rank.state],groups:groupLabels(r),official_industry:observationSnapshot?.context?.classification_overlay?.rows?.[r.symbol]?.official_major??null});b.onclick=()=>selectCurrentStock(r);rendered.push(b);}
 reconcileCandidateButtons(list,rendered);
 const totalCandidates=day.rows.filter(r=>r.eligible_candidate).length,scopeCount=group==='v192'?(day.v192_group?.count??0):$('scope').value==='all'?day.rows.length:totalCandidates,pageRows=filtered.slice(page*pageSize,(page+1)*pageSize);$('listCount').textContent=`${group==='v192'?(day.v192_group?.status==='CANNOT_CONFIRM'||!day.v192_group?'v1.9.2候选 来源待核 · 数量未知':day.v192_group.status==='PARTIAL'?'v1.9.2候选 来源 '+day.v192_group.source_count+'只 · 有效 '+day.v192_group.valid_count+'只 · 待核 '+day.v192_group.pending_count+'只':'v1.9.2候选 '+scopeCount+'只')+' · 原四组候选 '+totalCandidates+'只':'总候选 '+totalCandidates+'只 · 当前范围 '+scopeCount+'只'}\n筛选后 ${filtered.length}只 · 本页 ${pageRows.length}只${pageRows.length?'（'+(page*pageSize+1)+'–'+(page*pageSize+pageRows.length)+'）':''}`;if(group==='v192'&&(!day.v192_group||day.v192_group.status==='CANNOT_CONFIRM'))$('listCount').textContent='v1.9.2候选 来源待核 · 数量未知 · 原四组候选 '+totalCandidates+'只';$('listPage').textContent=`第 ${filtered.length?page+1:0} 页 / 共 ${Math.ceil(filtered.length/pageSize)} 页 · 每页 ${pageSize}只`;if(group==='v192'&&(!day.v192_group||day.v192_group.status==='CANNOT_CONFIRM'))$('listPage').textContent='待来源核验';$('prevList').disabled=page===0;$('nextList').disabled=(page+1)*pageSize>=filtered.length;updateSortHeaders();
 if(initialSelection?.status==='EXACT_DETAIL'){
  selectExactStock(initialSelection);restoreViewport();return initialSelection;
 }
 const keepExact=selected?.exact_detail&&!preferredSymbol&&!selectFirst&&!initialSelection;
 if(!keepExact&&(initialSelection?.status==='MATCHED'||preferredSymbol||selectFirst||!selected||!filtered.some(r=>r.symbol===selected.symbol))){if(filtered.length)selectStock(initialSelection?.status==='MATCHED'?initialSelection.row:filtered.find(row=>row.symbol===preferredSymbol)??filtered[0]);else{selected=null;++stockToken;clearInteractive();f10Cards.cancel();window.StockPanelHost.clearCompany();$('stockList').append(Object.assign(node('p','没有符合条件的股票，请调整上方范围、分组或搜索。'),{className:'stock-list-empty'}));$('content').hidden=true;$('loadingState').textContent='没有符合条件的股票，请调整上方筛选。'}}restoreViewport();return initialSelection;
}
function updateSortHeaders(){for(const b of document.querySelectorAll('[data-stock-sort]')){const key=b.dataset.stockSort,mode=$('stockSort').value,active=mode.startsWith(key+'_');b.disabled=['top200','perfect-pattern'].includes(group)||Boolean(day?.formula_groups&&['d2','d5'].includes(key));b.classList.toggle('active',active);b.textContent=({name:'股票名称',price:'股价',percent_change:'涨幅',amount:'成交额',d2:'D+2',d5:'D+5'})[key]+(active?(mode.endsWith('_asc')?' ↑':' ↓'):'');b.setAttribute?.('aria-label',b.textContent+'，点击切换排序');}}
function applyStockSort(mode){if(['top200','perfect-pattern'].includes(group))return;$('stockSort').value=mode;page=0;$('observationSummary').textContent=observationHeader(observationSnapshot)+(mode.startsWith('cumulative')?' '+volumeCoverage(observationSnapshot):'');renderList(false);}
function selectTop200Stock(r){
 const member=day?.rows.find(row=>row.symbol===r.symbol);
 if(member){selectStock({...member,top200_rank:r.rank});return;}
 const stock={...r,top200_only:true,top200_rank:r.rank};
 selected=stock;
 const token=++stockToken;
 clearInteractive();f10Cards.cancel();window.StockPanelHost.clearCompany();
 $('content').hidden=false;$('loadingState').textContent='';$('stockName').textContent=r.name;$('stockCode').textContent=r.symbol;
 $('selectedGroup').textContent=`Top200 第 ${r.rank} 名 · 独立收盘名单`;$('dates').textContent=`源数据 ${day.source_date} · 收盘描述性排名 · 非实时行情`;
 $('selectedPrice').textContent=priceLabel({currency:'CNY',price:r.close})+' 元';$('selectedAmount').textContent='收盘成交额 '+amountLabel({currency:'CNY',amount_source:r.amount_cny});
 $('selectedQuoteTime').textContent='D日收盘字段 · 源时刻精度未知';$('selectedObservation').textContent=`Top200 第 ${r.rank} 名 · 收盘涨幅 ${Number(r.change_pct).toFixed(2)}% · 历史PIT未认证；该股票未收录于本日192/PB2公式交付行。`;
 $('groupChips').replaceChildren(Object.assign(node('span',`Top200 第 ${r.rank} 名`),{className:'chip'}),Object.assign(node('span','未进入本日公式交付行'),{className:'chip pending'}));
 $('stateLabels').replaceChildren(node('p','192选股：该代码未收录于当前D日公式交付行；不据此推断缺失行情的计算结果。'),node('p','回测选股：该代码未收录于当前D日公式交付行；不据此推断公式是否命中。'),node('p','Top200 独立收盘排名不等于图审通过、买点或交易指令。'));
 $('numericDetails').textContent=JSON.stringify({status:'OUTSIDE_CURRENT_FORMULA_DELIVERY_ROWS',source_date:day.source_date,top200:r},null,2);
 $('classificationSummary').replaceChildren(node('p',`Top200来源字段：官方大类 ${r.official_major??'UNKNOWN'}；结构 ${r.structure??'UNKNOWN'}。公司分类身份与行业来源尚未在本日公式Reader绑定。`));
 $('chartEmpty').hidden=true;$('originalChart').hidden=true;$('originalChart').removeAttribute('src');
 $('openOriginal').hidden=true;$('chartCaption').textContent='';$('chartDetails').textContent='';
 $('companySummary').replaceChildren(node('p','该代码未进入本日公式逐股资料范围，公司材料暂不可用。'));$('companyMetrics').replaceChildren();$('companyEvidence').replaceChildren();$('kbSingleResearch').hidden=true;
 renderList(false);
 void loadInteractive(stock,token,{chartOnly:true});
}
function selectExactStock(selection){
 const row=selection.row??{symbol:selection.symbol,group_states:{},enriched_display_name:day.stock_detail_names?.[selection.symbol]};
 selectStock({...row,exact_detail:true,unlisted_detail:selection.row===null});
}
function selectCurrentStock(r){history.replaceState(null,'',stockSelectionUrl(location.href,r.symbol));if(group==='perfect-pattern')selectPerfectStock(r);else if(group==='top200')selectTop200Stock(r);else selectStock(r)}
function selectStock(r){selected=r;const token=++stockToken;$('content').hidden=false;$('loadingState').textContent='';$('stockName').textContent=name(r);$('stockCode').textContent=r.symbol;$('selectedGroup').textContent=(Number.isInteger(r.top200_rank)?`Top200 第 ${r.top200_rank} 名 · `:'')+(groupLabels(r).join(' / ')||(r.unlisted_detail?'指定个股 · 无当日候选记录':'全范围研究记录'));$('dates').textContent=`源数据 ${day.source_date} · 观察日期 ${day.observation_date} · 非实时行情`;$('groupChips').replaceChildren();if(Number.isInteger(r.top200_rank)){const rankChip=Object.assign(node('span',`Top200 第 ${r.top200_rank} 名`),{className:'chip'});rankChip.dataset.top200Rank='true';$('groupChips').append(rankChip)}for(const label of groupLabels(r)){$('groupChips').append(Object.assign(node('span',label),{className:'chip'}))}if(Object.values(r.group_states).includes('UNKNOWN'))$('groupChips').append(Object.assign(node('span','部分组别待核'),{className:'chip pending'}));if(day.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2'){const review=r.r2_review??{},label=review.status==='REVIEWED'?({KEEP:'保留',WATCH:'观察',DEFER:'暂缓'})[review.decision]:(review.status==='NOT_REVIEWED'?'未审图':'审图记录待核');$('groupChips').append(Object.assign(node('span','数值 '+r.r2_record_status+' · 图审 '+label),{className:'chip pending'}));}
$('numericDetails').textContent=JSON.stringify(r,null,2);$('stateLabels').replaceChildren(...Object.entries(GROUPS).map(([g,l])=>node('p',`${l}：${stateLabel(r.group_states[g])}`)));selectedObservation(r);renderClassification(r);
 if(isIdentityQuarantined(r)){
  clearInteractive();f10Cards.cancel();window.StockPanelHost.clearCompany();
  $('chartEmpty').hidden=false;$('chartEmpty').textContent='证券身份待核，图表与个股研究资料已隔离。';
  $('originalChart').onload=null;$('originalChart').onerror=null;$('originalChart').hidden=true;$('originalChart').removeAttribute('src');
  $('openOriginal').hidden=true;$('chartCaption').textContent='';$('chartDetails').textContent='';$('interactivePanel').hidden=true;
  renderList();return;
 }
 showChart(r);loadInteractive(r,token);renderList();loadCompany(r,token);if(day.formula_groups)f10Cards.show(day,r.symbol,endpoint('f10/'+r.symbol))
}
function showChart(r){if(day.formula_groups){$('chartDetails').textContent='';$('openOriginal').hidden=true;const legacyImage=$('originalChart');legacyImage.hidden=true;legacyImage.removeAttribute('src');return}const extension=r.v192_assets?.chart,row=extension??charts.get(r.symbol),img=$('originalChart');img.hidden=true;img.removeAttribute('src');$('openOriginal').hidden=true;$('chartShell').classList.remove('original');$('chartShell').classList.add('focus');$('chartEmpty').hidden=false;$('chartEmpty').textContent='本股同源原图尚未接入，不借用其他日期图。';$('chartCaption').textContent='';$('chartDetails').textContent='';$('chartCoverage').textContent=`${charts.size} / ${day.rows.filter(x=>x.eligible_candidate).length} 张原图`;
if(!row)return;const bound=extension?{...row}:{...row,source_date:chartSet.source_date,source_generation:chartSet.source_generation,source_input_sha256:chartSet.source_input_sha256,chart_review:chartSet.chart_review,full_stock_PASS:chartSet.full_stock_PASS};if(!validateChartMatch(bound,r,day)){$('chartEmpty').textContent='图源日期或批次不一致，已隔离，不展示。';return}if(!row.image_url&&row.html_url){const shared=new URL(row.html_url,location.href);if(shared.origin!==location.origin){$('chartEmpty').textContent='图源不在本私有站点，待接入。';return;}$('chartEmpty').hidden=true;$('openOriginal').href=shared.href;$('openOriginal').hidden=false;$('chartCaption').textContent=`${name(r)} · ${day.source_date} · ${row.rows_declared}根同源原式历史；下方交互图可查看，打开原图后可按需导出PNG。`;$('chartDetails').textContent=JSON.stringify(bound,null,2);return;}const u=new URL(row.image_url,location.href);if(u.origin!==location.origin){$('chartEmpty').textContent='图源不在本私有站点，待接入。';return}const wanted=r.symbol;img.onload=()=>{if(selected?.symbol!==wanted)return;$('chartEmpty').hidden=true;img.hidden=false};img.onerror=()=>{if(selected?.symbol!==wanted)return;img.hidden=true;$('chartEmpty').hidden=false;$('chartEmpty').textContent='原图读取失败，请稍后重试；未替换为其他图。'};img.alt=`${name(r)} ${r.symbol} ${day.source_date} 原式图，图审待完成`;img.src=u.href;$('chartEmpty').textContent='正在读取原式图…';$('openOriginal').href=u.href;$('openOriginal').hidden=false;$('chartCaption').textContent=`${name(r)} · ${day.source_date} · 来源历史 ${row.rows_declared??'未提供'} 根；截图窗口以图内标注为准。静态图，图内控件不可点击。`;$('chartDetails').textContent=JSON.stringify(bound,null,2)}
function selectedObservation(r){
 if(r?.price_only){
  $('selectedPrice').textContent='';$('selectedAmount').textContent='';
  $('selectedQuoteTime').textContent=day.source_date+' 收盘';
  $('selectedObservation').textContent='同代前复权日K，选股结果以正式名单为准。';
  return;
 }
 if(r?.perfect_only){
  $('selectedPrice').textContent=r.close.toFixed(2)+' 元';
  $('selectedAmount').textContent='';
  $('selectedQuoteTime').textContent=day.source_date+' 收盘参考';
  $('selectedObservation').textContent=`完美图形选股 · ${r.tier} · 收盘涨幅 ${r.change_pct.toFixed(2)}%`;
  return;
 }
 if(r?.top200_only){$('selectedPrice').textContent=priceLabel({currency:'CNY',price:r.close})+' 元';$('selectedAmount').textContent='收盘成交额 '+amountLabel({currency:'CNY',amount_source:r.amount_cny});$('selectedQuoteTime').textContent='D日收盘字段 · 源时刻精度未知';$('selectedObservation').textContent=`Top200 第 ${r.rank} 名 · 收盘涨幅 ${Number(r.change_pct).toFixed(2)}% · 历史PIT未认证；该股票未收录于本日192/PB2公式交付行。`;return;}
 const observationGap=missingObservationReason(r.symbol),quote=resolveDisplayQuote(r,day,visibleObservationSnapshot),o=quote.row;
 $('selectedPrice').textContent=(quote.validity.price.valid?priceLabel(o)+' 元':'—')+(quote.role==='SOURCE_DATE_CLOSE_REFERENCE'&&quote.validity.percent.valid?` · ${Number(o.change_percent_source)>0?'+':''}${Number(o.change_percent_source).toFixed(2)}%`:'');
 $('selectedAmount').textContent=(quote.role==='SOURCE_DATE_CLOSE_REFERENCE'?'收盘成交额 ':'累计成交额 ')+(quote.validity.amount.valid?amountLabel(o):'—');
 if(quote.role==='SOURCE_DATE_CLOSE_REFERENCE'){
  $('selectedQuoteTime').textContent=quote.label+' · 源精确时刻 UNKNOWN';
  $('selectedObservation').textContent=`${quote.label} · 涨幅 ${quote.validity.percent.valid?Number(o.change_percent_source).toFixed(2)+'%':'—'} · 前复权口径；${observationGap?observationGap+'；':''}${day.observation_date} 观察报价尚未就绪。`;
 }else{
  const hasBoundObservation=Boolean(o&&!observationGap&&o.source_asof);
  $('selectedQuoteTime').textContent=hasBoundObservation?`源 ${shanghaiParts(o.source_asof)?.clock??'未知'} · ${STATUS_ZH[quote.validity.price.state]??'待核'}`:observationGap?'观察范围待核':'源时点待核';
  $('selectedObservation').textContent=hasBoundObservation?`当日源快照 ${shanghaiParts(o.source_asof)?.clock??'时间待核'} · 涨幅 ${quote.validity.percent.valid?o.change_percent_source+'%':'—'} · ${volumeLabel(o)} · ${STATUS_ZH[quote.validity.percent.state]??'待核'}；不是下方复权图坐标。`:`${observationGap??'该股当日快照未绑定；收盘参考尚未确认。'}；行情未知，不按0处理。`;
 }
}
function tickObservationPresentation(){refreshCurrentDay();if(!day||!observationSnapshot)return;const now=new Date().toISOString(),states=(visibleObservationSnapshot?.rows??[]).map(r=>rowValidity(r,visibleObservationSnapshot,'percent',now).state).join('|'),signature=observationSnapshot.snapshot_sha256+'|'+$('stockSort').value+'|'+states;renderPhase(timeContract,observationSnapshot,now);if(signature===lastClockSignature)return;lastClockSignature=signature;const focused=document.activeElement?.dataset?.symbol;$('observationSummary').textContent=observationHeader(observationSnapshot,now)+($('stockSort').value.startsWith('cumulative')?' '+volumeCoverage(observationSnapshot):'');if(selected){selectedObservation(selected);if(!selected.top200_only&&!selected.price_only)renderClassification(selected);}renderList(false);if(focused)$('stockList').querySelector(`[data-symbol="${focused}"]`)?.focus({preventScroll:true});}
setInterval(tickObservationPresentation,30000);document.addEventListener('visibilitychange',()=>{if(!document.hidden)tickObservationPresentation()});
async function refreshObservationData(){const mine=++observationToken,identity=$('date').value,currentDay=day;if(!currentDay)return;const current=()=>mine===observationToken&&identity===$('date').value&&sameResearchVersion(day,currentDay);try{const url=preview?'./preview/observations.json':`${integrationBase}/days/${currentDay.source_date}/observations?observation_date=${currentDay.observation_date}${selection().revision?'&revision='+selection().revision:''}`;observationLoading=true;lastObservationRead=Date.now();$('refreshObservations').disabled=true;const value=await loadJson(url,(u,o)=>fetch(u,{...o,signal:AbortSignal.timeout(15000)}));if(!current())return;const validated=validateObservationResponse(value,day,selection().revision),candidate=value?.latest??null;observationCoverage=validated.coverage;visibleObservationSnapshot=validated.visibleSnapshot??validated.snapshot;missingObservationSymbols=validated.missingVisibleSymbols??new Set;marketContextSnapshot=validMarketContextSnapshot(candidate,day,day.composite_publication_id?day.generation:selection().revision)?candidate:null;const next=validated.snapshot,contextChanged=next?.context_sha256!==observationSnapshot?.context_sha256;observationSnapshot=next;$('observationMini').dataset.fetchState='ready';observationRows=new Map((visibleObservationSnapshot?.rows??[]).map(r=>[r.symbol,r]));$('observationSummary').textContent=observationHeader(observationSnapshot)+($('stockSort').value.startsWith('cumulative')?' '+volumeCoverage(observationSnapshot):'');if(contextChanged)renderContext(timeContract,observationSnapshot);else renderPhase(timeContract,observationSnapshot);if(selected){selectedObservation(selected);if(!selected.top200_only&&!selected.price_only)renderClassification(selected);}renderList(false);}catch{if(!current())return;$('observationMini').dataset.fetchState='failed';$('observationSummary').textContent='本次刷新未完成；'+(observationSnapshot?'保留本日最后成功快照，按源时间标记过期。 '+observationHeader(observationSnapshot):'无本日合格快照，不沿用旧日数据。');renderContext(timeContract,observationSnapshot);if(selected){selectedObservation(selected);if(!selected.top200_only&&!selected.price_only)renderClassification(selected);}renderList(false);}finally{if(mine===observationToken){observationLoading=false;$('refreshObservations').disabled=false;}}}
function clearInteractive(){projectionAbort?.abort();projectionAbort=null;interactiveLoaded=null;clearDailyChart?.();clearDailyChart=null;dailyChartHost.replaceChildren();dailyChartHost.hidden=true;window.OriginalFullChart?.clear?.();$('interactiveChart').hidden=true;$('exactValues').textContent='';}
async function loadInteractive(r,token,{chartOnly=false}={}){clearInteractive();$('interactivePanel').hidden=false;
 if(day.formula_groups){
  const bound=day,controller=new AbortController(),part='formula-daily-k/'+r.symbol;
  const url=!preview&&bound.revision?`${integrationBase}/days/${bound.source_date}/${part}?${new URLSearchParams({revision:bound.revision})}`:endpoint(part);
  const current=()=>token===stockToken&&!controller.signal.aborted&&sameResearchVersion(day,bound);
  projectionAbort=controller;
  $('projectionStatus').textContent=`${r.symbol} · 正在读取同源日K…`;
  try{
   if(!chartOnly)await window.StockPanelHost.open(bound,r,group,{renderChart:false});
   if(!current())return;
   const value=requireCompanion(await loadJson(url,(target,options)=>fetch(target,{...options,signal:controller.signal})),bound);
   if(!current())return;
   if(value?.status==='CANNOT_CONFIRM'&&value.symbol===r.symbol&&value.source_date===bound.source_date){
    const groupEvidence=bound.d35c_coverage?.groups?.[r.perfect_only?'perfect_pattern':'top200'];
    const reason=bound.d35c_coverage?.symbols?.[r.symbol]?.reason??
     (chartOnly?groupEvidence?.reason:null)??value.d35c_coverage?.reason??value.cannot_confirm?.[0];
    throw Error(reason??'同日图形来源待核');
   }
   const coverageSha=bound.d35c_coverage?.formula_group_sha256;
   const selectorSha=bound.formula_groups.artifact?.sha256;
   if((!selectorSha&&!/^[0-9a-f]{64}$/.test(coverageSha??''))||(selectorSha&&coverageSha&&selectorSha!==coverageSha)){
    throw Error('日K公式原件身份待核');
   }
   // The exact chart evidence may be admitted independently of the selection groups.
   const chartDay=selectorSha?bound:{...bound,formula_groups:{...bound.formula_groups,artifact:{sha256:coverageSha}}};
   const chart=validateDailyChart(value,chartDay,r.symbol);
   if(chart.chart_only===true){
    const refs=bound.native_evidence?.input_refs;
    const canary=refs?.chart_only_canary;
    const expected=canary?.symbol===r.symbol?canary.sha256:null;
    if(chart.chart_source_sha256!==expected)throw Error('同日收盘核验来源不一致');
   }
   const truncated=chart.status===PARTIAL_POSITIVE_QFQ;
   const fullPrefixMarks=truncated&&chart.original_marks?.status==='READY';
   dailyChartHost.hidden=false;
   clearDailyChart=renderDailyChart(dailyChartHost,chart,visibleCount=>{
    if(current())$('projectionStatus').textContent=`${r.symbol} · ${visibleCount}根 · 截至 ${chart.source_date}`+
     (truncated?` · ${PARTIAL_POSITIVE_QFQ} · ${fullPrefixMarks?'日K仅显示正价尾段，白黄线按完整已验前缀计算':'已截断非正价历史，原公式指标待核'}`:chartOnly?'':' · 同组历史统计待核');
   },chartDay);
   const gap=chart.d35c_coverage?.reason;
   if(gap&&!fullPrefixMarks)dailyChartHost.append(Object.assign(node('p',chart.chart_only?'仅显示已证实的日K与成交量。':`原主图待核（${gap}）`),{className:'field-note'}));
  }catch(error){
   if(!current())return;
   const message=`${r.symbol} · 本日行情待核：${error.message}`;
   $('projectionStatus').textContent=message;
   dailyChartHost.replaceChildren(Object.assign(node('p',message),{className:'chart-empty'}));
   dailyChartHost.hidden=false;
  }
  return;
 }
$('projectionStatus').textContent='正在读取同源原图及历史统计…';try{const bundle=await window.StockPanelHost.open(day,r,group);if(token!==stockToken||!bundle)return;if(bundle.status==='NOT_MATERIALIZED'){clearInteractive();$('projectionStatus').textContent='v1.9.2候选 · '+bundle.reason+'；同定义D+2/D+5统计未接入。';return}interactiveLoaded=bundle.projection;$('interactiveChart').hidden=false;$('projectionStatus').textContent=`${bundle.projection.data.rows.length}根原式历史 · ${day.ruleset_id?'新R2同定义历史统计未物化':'已物化统计'} · 图审状态见分组` ;}catch(error){if(token!==stockToken)return;clearInteractive();$('projectionStatus').textContent='本股来源或统计暂未闭环：'+error.message;}}
const compactChart=(window.innerHeight??950)<850;for(const [id,h] of [['fullPrice',compactChart?200:360],['fullVolume',100],['fullKdj',100]]){$(id).setAttribute?.('height',String(h));}window.OriginalFullChart?.bind?.();for(const b of document.querySelectorAll('[data-full-window]'))b.onclick=()=>window.OriginalFullChart?.setWindow?.(b.dataset.fullWindow==='all'?'all':Number(b.dataset.fullWindow));$('resetInteractive').onclick=()=>{if(interactiveLoaded)window.OriginalFullChart?.setStock?.(interactiveLoaded)};window.addEventListener('original-chart-date',e=>{if(!interactiveLoaded||e.detail.symbol!==interactiveLoaded.symbol)return;const r=interactiveLoaded.data.rows.find(r=>String(r.trade_date)===String(e.detail.date));$('exactValues').textContent=r?JSON.stringify(r,null,2):'该日期没有精确原值，不就近替代。'});
function factBox(label,f){const box=node('details','');box.append(node('summary',label),node('p',`原证据标签：${f.evidence_status??'未提供'}（非本轮全量人工核准）`),node('p',`截至 ${f.asof_date??'未知'}；披露 ${f.disclosed_at??'未知'}；独立日期边界 ${independentTiming(f)}；PIT未认证`));if(f.source_url)box.append(safeLink(f.source_title??'原始来源',f.source_url));box.append(node('pre',JSON.stringify(f,null,2)));return box}
function amount(f){if(f?.value===null||f?.value===undefined)return '待核';const n=Number(f.value);if(!Number.isFinite(n))return String(f.value);if(f.unit==='元'&&Math.abs(n)>=1e8)return `${(n/1e8).toFixed(2)}亿元`;if(f.unit==='元'&&Math.abs(n)>=1e4)return `${(n/1e4).toFixed(2)}万元`;return `${n.toLocaleString('zh-CN',{maximumFractionDigits:2})}${f.unit??''}`}
async function loadCompany(r,token){const bound=day,request=beginCompanyRequest({symbol:r.symbol,source_date:bound.source_date,observation_date:bound.observation_date,generation:bound.generation,input_sha256:bound.input_sha256});renderCompanyStatus(document,'LOADING',r.symbol);try{const x=await loadJson(endpoint('company/'+r.symbol));if(token!==stockToken||!sameResearchVersion(day,bound)||!isCurrentCompanyRequest(request))return;if(!x){renderCompanyStatus(document,'MISSING',r.symbol);return}validateCompany(requireCompanion(x,bound),r.symbol);if(x.status==='NOT_MATERIALIZED'){renderCompanyStatus(document,'MISSING',r.symbol);return}if(day.formula_groups)f10Cards.showResearch(day,r.symbol,x);renderCompanyStatus(document,'READY',r.symbol);$('companyMetrics').replaceChildren();$('companySummary').replaceChildren(node('p',x.business?.summary?.value??'主营资料待核'));const controller=x.actual_controller;const line=node('p',`实际控制人：${controller?.value??'待核（保留原件空值或隔离）'}`);$('companySummary').append(line,node('p','公司材料仅作解释；全部历史PIT未认证，不参与选股评分。'));if(x.received_actual_controller){const warning=node('div','');warning.className='notice';warning.append(node('strong','控制人资料有缺漏，已隔离'),node('p',`原回包：${x.received_actual_controller.value}；年报抽查：${x.independent_field_audit?.primary_report_value??'待核'}。展示字段保留待核，不静默覆盖原件。`));$('companySummary').append(warning)}const finance=x.latest_financial;$('companyMetrics').append(node('p',`${finance?.report_period??'期间待核'} · ${finance?.period_kind??''}（不与不同期间混比）`));for(const [label,f] of explanationFacts(x).filter(([label])=>!['主营业务','实际控制人（派生展示字段）'].includes(label))){const p=node('div','');p.className='stat-row';p.append(node('span',label),node('strong',amount(f)));$('companyMetrics').append(p)}$('companyMetrics').append(node('p',`研报公开索引 ${x.reports?.metadata_only_count??0} 条；不是全文逐一核验。订单/业务候选 ${x.order_business_candidate_count??'待核'}，不等同销售订单。`));for(const [label,f]of explanationFacts(x))$('companyEvidence').append(factBox(label,f));window.StockPanelHost.paintCompanyReports(x);if(x.independent_field_audit)$('companyEvidence').append(node('pre',JSON.stringify({received_actual_controller:x.received_actual_controller,independent_field_audit:x.independent_field_audit},null,2)))}catch{if(token===stockToken&&sameResearchVersion(day,bound)&&isCurrentCompanyRequest(request))renderCompanyStatus(document,'ERROR',r.symbol)}}
function renderSecondary(){for(const id of ['workflow','materials'])$(id).replaceChildren();for(const item of day.workflow){const li=node('li','');li.append(node('strong',item.label),node('p',item.status));$('workflow').append(li)}for(const item of [...day.materials,...day.reference_links]){const li=node('li','');li.append(safeLink(item.label,item.url));$('materials').append(li)}$('sourceDetails').textContent=JSON.stringify({source_refs:day.source_refs,v192_source:day.v192_group?{status:day.v192_group.status,reason:day.v192_group.reason,source_count:day.v192_group.source_count,valid_count:day.v192_group.valid_count,pending_count:day.v192_group.pending_count,excluded_rows:day.v192_group.excluded_rows,run_id:day.v192_group.source_run_id,artifact_sha256:day.v192_group.source_artifact_sha256,manifest_sha256:day.v192_group.source_manifest_sha256,receipt_sha256:day.v192_group.source_receipt_sha256,selector_sha256:day.v192_group.selector_sha256,reader:day.v192_group.reader_source,quote_reference:day.v192_group.source_close_reference?{status:day.v192_group.source_close_reference.status,source_date:day.v192_group.source_close_reference.source_date,selector:day.v192_group.source_close_reference.selector,scope_count:day.v192_group.source_close_reference.scope_count,available_count:day.v192_group.source_close_reference.available_count,price_basis:day.v192_group.source_close_reference.price_basis,amount_basis:day.v192_group.source_close_reference.amount_basis}:null}:null,generation:day.generation,input_sha256:day.input_sha256,formula_review:day.formula_review,chart_review:day.chart_review,original_observation_date:day.original_observation_date,observation_status:day.observation_status},null,2)}
function resetDateDependentView(){pendingView=null;perfectPattern=null;perfectFailed=false;perfectLinks.hidden=true;group='all';page=0;filtered=[];selected=null;top200Rows=[];top200State='NOT_LOADED';top200Reason='本日 Top200 待读取';$('listCount').textContent='所选日期候选数量待绑定';$('listPage').textContent='所选日期资料待绑定';$('prevList').disabled=true;$('nextList').disabled=true;configureDayGroups(null);const filters=$('groupFilters');if(filters){filters.replaceChildren();for(const [id,label] of Object.entries(formulaGroupLabels)){const empty=node('button',label+' 待物化');empty.type='button';empty.dataset.group=id;empty.disabled=true;filters.append(empty)}}const scope=$('scope');if(scope?.options?.length>=2){scope.options[0].textContent='数值候选 · 待绑定';scope.options[1].textContent='已接入台账 · 待绑定';}if(scope)scope.value='candidates';const query=$('query');if(query)query.value='';const classificationQuery=$('classificationQuery');if(classificationQuery)classificationQuery.value='';}
function sameResearchDay(left,right){
 return Boolean(left&&right&&left.source_date===right.source_date&&left.observation_date===right.observation_date);
}

function sameResearchVersion(left,right){
 return sameResearchDay(left,right)&&left.revision===right.revision&&
  left.generation===right.generation&&left.input_sha256===right.input_sha256;
}

async function readWorkflow(bound){
 const params=new URLSearchParams({source_date:bound.source_date});
 if(bound.composite_publication_id)params.set('revision',bound.revision);
 return requireCompanion(await loadJson(integrationBase+'/workflow-contract?'+params),bound);
}
const dailyPlanLabels={
 slot_1_preopen_research:'盘前研究',
 slot_2_preopen_pool_freeze:'开盘阶段',
 slot_3_intraday_stage:'盘中研究',
 slot_4_a_share_daily:'A 股收盘',
 slot_5_hk_and_evening:'港股与晚间更新',
 slot_6_review_and_maint:'复盘与隔夜输入',
};
const dailyPlanStates={
 DONE:'已绑定完成',PARTIAL:'部分已绑定',SCHEDULED:'按计划等待',
 WAITING_INPUT:'等待同日输入',FAILED:'执行失败',CANNOT_CONFIRM:'回执待核',
 DEFERRED_USER:'用户已暂缓',RECOVERY:'恢复处理中',RUNNING:'进行中',NOT_DUE:'未到时',
};
async function renderDailyPlan(date,pin,token,observationDate){
 const panel=$('schedulePanel');
 if(!panel||!/^\d{4}-\d{2}-\d{2}$/.test(date??''))return;
 const existing=$('boundDailyPlan');
 existing?.remove();
 const section=document.createElement('section');
 section.id='boundDailyPlan';
 const heading=document.createElement('h3');
 heading.textContent=`源日 ${date} 全天计划与回执`;
 const context=document.createElement('p');
 context.textContent=`计划来源日 ${date} · 当前观察日 ${observationDate??'未知'}；回执按源日及已绑定发布件读取`;
 context.style.cssText='margin:.25rem 0;color:#65758b;font-size:.9em;';
 const list=document.createElement('ol');
 list.setAttribute('aria-label',heading.textContent);
 list.style.cssText='display:grid;gap:.45rem;padding-left:1.5rem;margin:1rem 0;';
 const status=document.createElement('li');
 status.textContent=`${date} 正在读取任务回执`;
 list.append(status);
 section.append(heading,context,list);
 panel.insertBefore(section,$('fullTimetable'));
 try{
  const query=new URLSearchParams({date});
  if(pin)query.set('publication_id',pin);
  const response=await fetch('/api/v4/tasks/status?'+query,{
   cache:'no-store',signal:AbortSignal.timeout(10000),
  });
  if(!response.ok)throw Error('TASK_STATUS_HTTP');
  const result=await response.json();
  if(token!==loadToken||!list.isConnected)return;
  if(result.business_date?.replaceAll('-','')!==date.replaceAll('-','')||
   (pin&&result.publication_id!==pin)||result.RESEARCH_ONLY!==true||
   result.production_allowed!==false||result.buy_gate_updated!==false||result.orders_sent!==false||
   !Array.isArray(result.slots))throw Error('TASK_STATUS_DATE_OR_SCOPE');
  const rows=result.slots.filter(row=>Object.hasOwn(dailyPlanLabels,row.slot_id));
  if(!rows.length)throw Error('TASK_STATUS_EMPTY');
  list.replaceChildren(...rows.map(row=>{
   const item=document.createElement('li');
   const state=dailyPlanStates[row.status]??'回执状态待核';
   const count=Number.isSafeInteger(row.publication_bound_window_count)&&Number.isSafeInteger(row.planned_window_count)
    ?` · 当前发布绑定 ${row.publication_bound_window_count}/${row.planned_window_count} 窗`:'';
   item.textContent=`${dailyPlanLabels[row.slot_id]} · ${state}${count}`;
   return item;
  }));
 }catch{
  if(token===loadToken&&list.isConnected)status.textContent=`${date} 全天任务回执不可用`;
 }
}
async function loadDay(onListBound,retainedView,archiveDay){
 useTop200WhenReady=false;
 const routeSelection=requestedSelectionFromSearch(location.search),bound=entryBinding?.entry;
 window.StockPanelHost.unbindDay();
 observationLoading=false;
 $('refreshObservations').disabled=false;
 const token=++loadToken;
 $('boundDailyPlan')?.remove();
 ++stockToken;clearInteractive();++observationToken;
 observationSnapshot=null;visibleObservationSnapshot=null;observationCoverage=null;
 missingObservationSymbols=new Set;marketContextSnapshot=null;observationRows=new Map;
 projections=new Map;day=null;selected=null;chartSet=null;charts=new Map;names={};timeContract=null;
 renderContext(null,null);resetDateDependentView();
 const archiveQuery=new URLSearchParams({date:selection().date});
 if(bound?.observation_date)archiveQuery.set('observation_date',bound.observation_date);
 if(bound?.revision)archiveQuery.set('revision',bound.revision);
 $('macLegacyStockPage').href='legacy-daily.html?'+archiveQuery;
 $('observationSummary').textContent='正在读取所选日期快照，不沿用旧日数据。';
 $('content').hidden=true;$('stockList').replaceChildren();$('loadingState').textContent='正在读取该日资料…';
 if(!bound){$('loadingState').textContent=`${entryBinding?.status??'NOT_MATERIALIZED'} · CANNOT_CONFIRM；未采用其他日期。`;return;}
 try{
  const data=archiveDay??await loadJson(endpoint('day'));
  if(token!==loadToken)return;
  if(!data){$('loadingState').textContent=`${selection().date} 未物化 · CANNOT_CONFIRM；没有沿用其他日期。`;return;}
  const loaded=validateWorkbenchDay(data);
  if(!sameResearchDay(loaded,bound))throw Error('DATE');
  if(bound.revision&&loaded.revision!==bound.revision||
   loaded.composite_publication_id&&loaded.composite_publication_id!==loaded.revision)throw Error('REVISION');
  const next=await readV192Group(loaded);
  if(token!==loadToken)return;
  if(!next.formula_groups)try{
   const c=await loadJson(endpoint('charts'));
   if(token!==loadToken)return;
   if(c){chartSet=c;charts=new Map((c.rows??[]).map(r=>[r.symbol,r]));names=Object.fromEntries((c.name_overlay?.rows??[]).map(r=>[r.symbol,r.name]));}
  }catch{/* Chart failure cannot silently substitute other date. */}
  if(token!==loadToken)return;
  if(!next.formula_groups)try{
   const p=await loadJson(endpoint('projections'));
   if(token!==loadToken)return;
   projections=new Map((p?.rows??[]).map(r=>[r.symbol,r]));
  }catch{/* No projection for this date. */}
  if(token!==loadToken)return;
  let contract=null;
  try{contract=await readWorkflow(next)}catch{/* No workflow for this date. */}
  if(token!==loadToken)return;
  day=next;timeContract=contract;renderContext(timeContract,null);
  if(!preview)void renderDailyPlan(day.source_date,day.composite_publication_id,token,day.observation_date);
  if(retainedView&&sameResearchDay(retainedView,day)){
   group=retainedView.group;page=retainedView.page;
   $('query').value=retainedView.query;$('scope').value=retainedView.scope;
   $('classificationQuery').value=retainedView.classificationQuery;
   if(group==='perfect-pattern'&&(!day.formula_groups||preview))group='all';
   pendingView=retainedView;
  }
  configureDayGroups(day);
  useTop200WhenReady=!preview&&!retainedView&&routeSelection.status==='ABSENT'&&group==='all'&&
   day.formula_groups?.status==='CANNOT_CONFIRM_NOT_MATERIALIZED'&&day.rows.length===0;
  window.StockPanelHost.bindDay(day);renderFilters();renderSecondary();
  const initial=renderList(!pendingView,pendingView?null:routeSelection);
  if(day.formula_groups&&!preview)void refreshPerfectGroup(day,token);
  if(day.formula_groups?.status==='CANNOT_CONFIRM_NOT_MATERIALIZED')$('loadingState').textContent='所选日期的两组选股待物化。';
  else if(initial&&['INVALID','NOT_FOUND'].includes(initial.status))$('loadingState').textContent=initial.status==='INVALID'?`链接指定股票代码无效 · CANNOT_CONFIRM；当前显示 ${selected?.symbol??'无候选'}。`:`链接指定股票 ${initial.symbol} 不在 ${day.source_date} 当前候选中 · CANNOT_CONFIRM；当前显示 ${selected?.symbol??'无候选'}。`;
  onListBound?.();await refreshObservationData();
  if(token===loadToken)window.StockPanelHost.paintWorkflow(timeContract);
 }catch{
  if(token===loadToken){day=null;resetDateDependentView();$('content').hidden=true;$('loadingState').textContent='该日期读取失败，未用旧池替代。';}
 }
}
async function init(onListBound){
 try{
  if(!apiBound){renderContext(null,null);$('loadingState').textContent='公共协作视觉壳：尚未绑定可信同源服务；不加载真实研究数据。';return}
  try{entryIntent=requestedEntry(location.search);}catch{$('loadingState').textContent='请求日期无效或冲突 · CANNOT_CONFIRM；未自动选择其他日期。';return;}
  try{timeContract=await loadJson(integrationBase+'/workflow-contract')}catch{}renderContext(timeContract,null);
  let h;
  try{h=await loadJson(endpoint('history'));}catch(error){if(!entryIntent.revision)throw error;}
  if(!Array.isArray(h?.days)&&h&&!entryIntent.revision)throw Error('INVALID_HISTORY_CATALOG');
  researchCalendarDays=Array.isArray(h?.days)?h.days:[];currentSessionCalendar=h?.current_session_calendar??null;
  $('date').replaceChildren();
  for(const d of researchCalendarDays){const o=node('option',`${d.source_date}收盘 → ${d.observation_date}观察${d.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2'?' · Z哥技能R2':''}`);o.value=catalogKey(d);$('date').append(o);}
  lockR2Attempts($('date'),researchCalendarDays);
  if(entryIntent.revision){
   const intent=entryIntent;
   const params=new URLSearchParams({revision:intent.revision});
   let record=null;
   if(!preview)try{record=await loadJson(integrationBase+'/days/'+intent.source_date+'?'+params);}catch{/* The pin stays unbound. */}
   if(entryIntent!==intent)return;
   const exact=bindExplicitArchiveDay(intent,record);
   setResolvedEntry(exact);await loadDay(onListBound,undefined,exact.entry?record:undefined);return;
  }
  setResolvedEntry(resolveEntry(entryIntent));await loadDay(onListBound);
 }catch{$('loadingState').textContent='研究目录读取失败，请稍后刷新。'}
 finally{onListBound();}
}

function railTab(which){$('schedulePanel').hidden=which!=='schedule';$('evidencePanel').hidden=which!=='evidence';for(const [id,value]of [['showSchedule','schedule'],['showEvidence','evidence']]){$(id).classList.toggle('active',which===value);$(id).setAttribute?.('aria-pressed',String(which===value));}}$('showSchedule').onclick=()=>railTab('schedule');$('showEvidence').onclick=()=>railTab('evidence');$('openWorkflow').onclick=()=>{railTab('schedule');document.querySelector('.timetable-group.current')?.scrollIntoView({block:'nearest'});};$('closeWorkflow').onclick=()=>railTab('schedule');for(const button of document.querySelectorAll('[data-stage]'))button.onclick=()=>{railTab('schedule');document.getElementById('schedule-stage-'+button.dataset.stage)?.scrollIntoView({block:'nearest'});};$('refreshObservations').onclick=refreshObservationData;$('stockSort').onchange=()=>applyStockSort($('stockSort').value);for(const b of document.querySelectorAll('[data-stock-sort]'))b.onclick=()=>{const k=b.dataset.stockSort,current=$('stockSort').value;applyStockSort(current===k+'_asc'?k+'_desc':current===k+'_desc'?k+'_asc':k+(k==='name'?'_asc':'_desc'));};
$('date').onchange=()=>{followLatestResearchDay=false;const entry=researchCalendarDays.find(item=>catalogKey(item)===$('date').value);entryIntent={mode:'source',source_date:entry?.source_date??selection().date,observation_date:entry?.observation_date??null};setResolvedEntry(resolveEntry(entryIntent));return loadDay();};for(const id of ['query','scope'])$(id).addEventListener('input',()=>{page=0;renderFilters();renderList(true)});$('prevList').onclick=()=>{page--;renderList()};$('nextList').onclick=()=>{page++;renderList()};function move(n){const i=filtered.findIndex(r=>r.symbol===selected?.symbol),r=filtered[i+n];if(r){page=Math.floor((i+n)/pageSize);selectCurrentStock(r)}}$('prevStock').onclick=()=>move(-1);$('nextStock').onclick=()=>move(1);$('focusChart').onclick=()=>{$('chartShell').classList.remove('original');$('chartShell').classList.add('focus')};$('fitChart').onclick=()=>{$('chartShell').classList.remove('original','focus')};$('nativeChart').onclick=()=>{$('chartShell').classList.remove('focus');$('chartShell').classList.add('original')};
window.addEventListener('v4-workbench-top200-loaded',event=>{const result=event.detail;if(!sameResearchVersion(result?.identity,day)||!isTop200ForSelection(result,selection().date))return;top200State=result.status;top200Rows=Array.isArray(result.rows)?result.rows:[];top200Reason=result.reason??'';
 if(useTop200WhenReady&&group==='all'&&top200Rows.length){
  useTop200WhenReady=false;
  group='top200';
  page=0;
 }
 renderFilters();if(group==='top200'){const refreshed=top200Rows.find(row=>row.symbol===selected?.symbol);if(!refreshed)renderList(false);else if(selected?.top200_only)selectTop200Stock(refreshed);else{selected={...selected,top200_rank:refreshed.rank};$('selectedGroup').textContent=`Top200 第 ${refreshed.rank} 名 · ${groupLabels(selected).join(' / ')||'当前公式交付行'}`;const chip=$('groupChips').querySelector('[data-top200-rank="true"]');if(chip)chip.textContent=`Top200 第 ${refreshed.rank} 名`;renderList(false);}}});
const initialListReady=new Promise(resolve=>{void init(resolve);});

function renderClassification(r){window.StockPanelHost.paintClassification(r,day);}

function refreshSelectedProjection(prior,refreshInteractive=false){
 if(!prior||selected?.symbol!==prior.symbol)return;
 if(group==='perfect-pattern')return;
 if(group==='top200'){
  const row=top200Rows.find(r=>r.symbol===prior.symbol);
  if(row)selectTop200Stock(row);
  return;
 }
 const refreshed=(group==='v192'?day.v192_group?.rows??[]:day.rows).find(r=>r.symbol===prior.symbol);
 if(!refreshed)return;
 const row=prior.exact_detail?{...refreshed,exact_detail:true}:refreshed;
 if(isIdentityQuarantined(row)!==isIdentityQuarantined(prior)){
  selectStock(row);return;
 }
 selected=row;
 renderClassification(row);
 if(refreshInteractive&&!isIdentityQuarantined(row)){
  window.StockPanelHost.preserveChart();loadInteractive(row,++stockToken);
 }
}


let sourceSerial=0,catalogSerial=0,workflowSerial=0;
let dayRefresh=null,forcedCatalog=null;
let followLatestResearchDay=!['date','source_date','observation_date'].some(key=>new URLSearchParams(location.search).has(key));
$('date').addEventListener('change',()=>{followLatestResearchDay=false;});
window.StockPanelHost.installCompletion({
 async catalog(force=false,attempt){
  if(!force&&forcedCatalog?.token===loadToken)return forcedCatalog.promise;
  // Startup owns the first list read. Saved completions need not wait for its optional quotes.
  await initialListReady;
  if(!entryIntent)return;
  const mine=++catalogSerial,wantedIntent=entryIntent,wantedValue=$('date').value;
  try{
   const catalog=await loadJson(integrationBase+'/history');
   if(mine!==catalogSerial||(attempt!==undefined&&attempt!==sourceSerial)||entryIntent!==wantedIntent||$('date').value!==wantedValue||!Array.isArray(catalog?.days))return;
   researchCalendarDays=catalog.days;
   currentSessionCalendar=catalog.current_session_calendar??null;
   const select=$('date'),existing=new Map(Array.from(select.options).map(option=>[option.value,option]));
   for(const entry of catalog.days){const key=catalogKey(entry);let option=existing.get(key);if(!option){option=node('option',entry.source_date);option.value=key;select.append(option);}option.textContent=`${entry.source_date}收盘 → ${entry.observation_date}观察`;}
   lockR2Attempts(select,catalog.days);
   // The catalog advertises the active head, not the retained archive revision.
   if(wantedIntent.revision)return;
   const next=resolveEntry(wantedIntent,catalog.days),key=next.entry?catalogKey(next.entry):null;
   if(force||key!==wantedValue||!day){
    const retainedView=sameResearchDay(day,next.entry)?{
     source_date:day.source_date,observation_date:day.observation_date,group,page,
     symbol:selected?.symbol??pendingView?.symbol,exactDetail:selected?.exact_detail??pendingView?.exactDetail,query:$('query').value,
     scrollTop:$('stockGridViewport').scrollTop,scrollLeft:$('stockGridViewport').scrollLeft,
     scope:$('scope').value,classificationQuery:$('classificationQuery').value
    }:null;
    setResolvedEntry(next);await loadDay(undefined,retainedView);
   }
   else{entryBinding=next;syncResearchCalendar();}
  }catch{if(mine===catalogSerial&&(attempt===undefined||attempt===sourceSerial)&&entryIntent===wantedIntent)$('loadingState').textContent='研究日期目录更新待核 · CANNOT_CONFIRM；未替换固定日期。';}
 },
 refresh(){this.modules(['list','statistics']);},
 async modules(changed,event){
  if(!day)return;
  if(event&&(event.generation!==day.generation||event.input_sha256!==day.input_sha256||
    (day.composite_publication_id||event.composite_publication_id)&&event.composite_publication_id!==day.revision)){
   if(!entryIntent?.revision)await this.sourceChanged();return;
  }
  if(changed.includes('f10')){
   if(selected&&!isIdentityQuarantined(selected)&&selection().date===day.source_date&&isFormulaF10Completion(day,event)){
    void f10Cards.refresh(day,selected.symbol,endpoint('f10/'+selected.symbol));
   }
   if(changed.every(key=>key==='f10'))return;
  }
  const oldDay=day,token=loadToken,source=sourceSerial;
  const current=()=>token===loadToken&&source===sourceSerial&&sameResearchVersion(day,oldDay);
  const jobs=[];
  function run(work,isCurrent=current){
   jobs.push((async()=>{
    try{await work();}
    catch(error){if(isCurrent())$('loadingState').textContent='已保存更新尚未确认：'+error.message;}
   })());
  }
  const refreshList=changed.some(key=>['list','statistics'].includes(key));
  if(refreshList||changed.includes('classification')){
   // The day bundle covers both list and classification. A newer read of that
   // bundle must still paint any list work skipped with the superseded read.
   const paintsList=refreshList||Boolean(dayRefresh?.token===token&&dayRefresh.source===source&&dayRefresh.paintsList);
   const attempt={token,source,paintsList};
   dayRefresh=attempt;
   const newest=()=>current()&&dayRefresh===attempt;
   run(async()=>{
    const next=validateWorkbenchDay(await loadJson(endpoint('day')));
    if(!newest()||!sameResearchDay(next,oldDay))return;
    if(!sameResearchVersion(next,oldDay)){await this.sourceChanged();return;}
    const refreshed=await readV192Group(next);
    if(!newest())return;
    const prior=selected;
    day=refreshed;configureDayGroups(day);
    if(paintsList){
     window.StockPanelHost.bindDay(day);renderSecondary();
     if(top200State==='NOT_LOADED')void window.StockPanelHost.paintTop200();
    }else window.StockPanelHost.paintClassificationCoverage(day);
    renderFilters();renderList(false);
    if(paintsList&&selected)selectedObservation(selected);
    if(next.formula_groups?.status==='CANNOT_CONFIRM_NOT_MATERIALIZED')$('loadingState').textContent='所选日期的两组选股待物化。';
    else if(paintsList&&oldDay.formula_groups?.status==='CANNOT_CONFIRM_NOT_MATERIALIZED')$('loadingState').textContent='';
    refreshSelectedProjection(prior,paintsList);
    attempt.paintsList=false;
   },newest);
  }
  if(changed.includes('v192'))run(()=>refreshV192Group());
  if(changed.includes('catalog'))run(()=>this.catalog());
  if(changed.includes('top200'))run(()=>window.StockPanelHost.paintTop200());
  if(changed.includes('observations'))run(()=>refreshObservationData());
  if(changed.includes('workflow')){
   const attempt=++workflowSerial;
   const newest=()=>current()&&attempt===workflowSerial;
   run(async()=>{
    const contract=await readWorkflow(oldDay);
    if(!newest())return;
    timeContract=contract;renderContext(timeContract,observationSnapshot);window.StockPanelHost.paintWorkflow(contract);
   },newest);
  }
  await Promise.all(jobs);
  if(current())window.StockPanelHost.paintContext();
 },
 async sourceChanged(){
  const refresh={token:loadToken,promise:this.catalog(true,++sourceSerial)};
  forcedCatalog=refresh;
  try{return await refresh.promise;}
  finally{if(forcedCatalog===refresh)forcedCatalog=null;}
 }
});
const originalRefresh=refreshObservationData;refreshObservationData=async(...args)=>{const answer=await originalRefresh(...args);window.StockPanelHost.paintContext(marketContextSnapshot);window.StockPanelHost.paintWorkflow(timeContract);return answer};

$('classificationQuery').addEventListener('input',()=>{page=0;renderList(true)});for(const checkbox of document.querySelectorAll('[data-classification-label]'))checkbox.addEventListener('change',()=>{page=0;renderList(true)});const stockGridViewport=$('stockGridViewport');$('showStockNames').onclick=()=>stockGridViewport.scrollTo({left:0,behavior:'smooth'});$('showStockRates').onclick=()=>stockGridViewport.scrollTo({left:stockGridViewport.scrollWidth,behavior:'smooth'});
