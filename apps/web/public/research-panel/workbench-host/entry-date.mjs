// Date roles are resolved only against the owned catalog, never date arithmetic.
function parsedDate(raw){
 if(raw===null)return null;
 const value=/^\d{8}$/.test(raw)?raw.slice(0,4)+'-'+raw.slice(4,6)+'-'+raw.slice(6):raw;
 if(!/^\d{4}-\d{2}-\d{2}$/.test(value))throw Error('REQUESTED_DATE_INVALID');
 const day=new Date(value+'T00:00:00Z');if(!Number.isFinite(day.valueOf())||day.toISOString().slice(0,10)!==value||value.startsWith('0000'))throw Error('REQUESTED_DATE_INVALID');
 return value;
}
export function requestedSourceDate(search){return parsedDate(new URLSearchParams(search).get('date'));}
export function shanghaiToday(now=new Date()){
 return new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(now);
}
export function requestedEntry(search){
 const params=new URLSearchParams(search);
 for(const key of ['date','source_date','observation_date','mode','revision'])if(params.getAll(key).length>1)throw Error('REQUESTED_DATE_CONFLICT');
 const legacy=parsedDate(params.get('date')),source=parsedDate(params.get('source_date')),observation=parsedDate(params.get('observation_date'));
 const mode=params.get('mode'),revision=params.get('revision');
 if(revision!==null&&(!isSha256(revision)||!(source||legacy)||mode))throw Error('REQUESTED_REVISION_INVALID');
 if(mode&&(!['current','latest'].includes(mode)||legacy||source||observation))throw Error('REQUESTED_MODE_CONFLICT');
 if(mode)return {mode};
 if(legacy&&source&&legacy!==source)throw Error('REQUESTED_DATE_CONFLICT');
 if(source||legacy&&(observation||revision))return {mode:'source',source_date:source??legacy,observation_date:observation,...(revision?{revision}:{})};
 if(observation)return {mode:'observation',observation_date:observation};
 return legacy?{mode:'legacy',legacy_date:legacy}:{mode:'current'};
}
const validSymbol=symbol=>typeof symbol==='string'&&/^[0-9]{6}\.(SH|SZ|BJ)$/.test(symbol);
export function requestedSelectionFromSearch(search){
 const values=new URLSearchParams(search).getAll('symbol');
 if(!values.length)return {status:'ABSENT',symbol:null};
 if(values.length!==1||!validSymbol(values[0]))return {status:'INVALID',symbol:values[0]??null};
 return {status:'REQUESTED',symbol:values[0]};
}
export function stockSelectionUrl(href,symbol){
 const url=new URL(href);
 if(validSymbol(symbol))url.searchParams.set('symbol',symbol);
 return url.href;
}
export function resolveRequestedSelection(rows,request,dayRows=rows){
 if(request?.status!=='REQUESTED')return {status:request?.status??'ABSENT',symbol:request?.symbol??null,row:rows[0]??null,index:rows.length?0:-1};
 const index=rows.findIndex(row=>row.symbol===request.symbol);
 if(index>=0)return {status:'MATCHED',symbol:request.symbol,row:rows[index],index};
 return {status:'EXACT_DETAIL',symbol:request.symbol,row:dayRows.find(row=>row.symbol===request.symbol)??null,index:-1};
}
export const catalogEntryKey=entry=>entry.source_date+(entry.revision?'|'+entry.revision:'');
export function preferredCatalogEntry(entries){
 return entries.filter(entry=>entry.revision).sort((a,b)=>b.source_date.localeCompare(a.source_date)||Number(b.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2')-Number(a.ruleset_id==='ZGE_SKILL_DAILY_CANDIDATES_R2'))[0]??null;
}
const isSha256=value=>typeof value==='string'&&/^[a-f0-9]{64}$/.test(value);
function isCatalogDate(value){
 try{return typeof value==='string'&&parsedDate(value)===value;}
 catch{return false;}
}
function isLaterObservation(value,sourceDate){
 return isCatalogDate(value)&&value>sourceDate;
}
export function bindExplicitArchiveDay(intent,record){
 const missing=status=>({entry:null,status,intent});
 if(!record)return missing('NOT_MATERIALIZED');
 if(intent.mode!=='source'||!isSha256(intent.revision)||record.schema!=='RESEARCH_SYSTEM_DAY_V1'||
  record.source_date!==intent.source_date||!isCatalogDate(record.observation_date)||
  (intent.observation_date&&record.observation_date!==intent.observation_date)||
  record.revision!==intent.revision||record.composite_publication_id!==intent.revision||
  !isSha256(record.generation)||!isSha256(record.input_sha256)||record.RESEARCH_ONLY!==true||
  ['production_allowed','buy_gate_updated','orders_sent'].some(key=>record[key]!==false)){
  return missing('ARCHIVE_IDENTITY_UNVERIFIED');
 }
 const entry={source_date:record.source_date,observation_date:record.observation_date,revision:record.revision};
 return {entry,status:'BOUND',intent:{...intent,observation_date:entry.observation_date}};
}
export function resolveCatalogRequest(intent,entries,now=new Date(),sessionCalendar=null){
 if(intent.mode==='current')intent={mode:'current',observation_date:shanghaiToday(now)};
 const missing=status=>({entry:null,status,intent});
 const bound=entry=>{
  if(!entry)return missing(intent.mode==='current'?'CURRENT_DAY_NOT_MATERIALIZED':'NOT_MATERIALIZED');
  if(['current','latest'].includes(intent.mode))return {entry,status:'BOUND',intent};
  const sourceIntent={mode:'source',source_date:entry.source_date,observation_date:entry.observation_date};
  if(intent.mode==='source'&&intent.revision)sourceIntent.revision=intent.revision;
  return {entry,status:'BOUND',intent:sourceIntent};
 };
 if(intent.mode==='latest')return bound(preferredCatalogEntry(entries));
 if(intent.mode==='source'){
  const matches=entries.filter(entry=>entry.source_date===intent.source_date&&(!intent.revision||entry.revision===intent.revision));
  if(intent.observation_date&&matches.some(entry=>entry.observation_date!==intent.observation_date))return missing('SOURCE_OBSERVATION_CONFLICT');
  return bound(preferredCatalogEntry(matches));
 }
 if(intent.mode==='legacy'){
  const exactSource=entries.filter(entry=>entry.source_date===intent.legacy_date);
  if(exactSource.length)return bound(preferredCatalogEntry(exactSource));
 }
 const observation=intent.observation_date??intent.legacy_date,matches=entries.filter(entry=>entry.observation_date===observation&&entry.revision);
 if(intent.mode==='current'){
  const weekday=new Date(observation+'T00:00:00Z').getUTCDay();
  const weekend=weekday===0||weekday===6;
  const calendarMatches=sessionCalendar?.date===observation&&isSha256(sessionCalendar.calendar_sha256);
  const holiday=calendarMatches&&sessionCalendar.status==='CLOSED';
  const knownOpen=calendarMatches&&sessionCalendar.status==='OPEN';
  if(knownOpen&&!weekend){
   // The native catalog only admits this source after the same-day close.
   const sameDayClose=preferredCatalogEntry(entries.filter(entry=>entry.source_date===observation&&
    isLaterObservation(entry.observation_date,observation)&&entry.observation_date_basis==='PINNED_NATIVE_SESSION_INPUT'&&
    isSha256(entry.revision)&&isSha256(entry.generation)));
   if(sameDayClose)return bound(sameDayClose);
  }
  // A missing product does not prove a closure. Weekdays require same-date calendar evidence.
  if(!matches.length&&!knownOpen&&(weekend||holiday)){
   const entry=preferredCatalogEntry(entries.filter(item=>item.source_date<=observation));
   if(entry)return {...bound(entry),fallback:weekend?'NONTRADING_WEEKEND':'NONTRADING_HOLIDAY'};
  }
 }
 if(new Set(matches.map(entry=>entry.source_date)).size>1)return missing('AMBIGUOUS_OBSERVATION_DATE');
 return bound(preferredCatalogEntry(matches));
}
export function entryUrl(href,intent){
 const url=new URL(href);for(const key of ['date','source_date','observation_date','mode','revision'])url.searchParams.delete(key);
 if(['current','latest'].includes(intent.mode))url.searchParams.set('mode',intent.mode);
 if(intent.mode==='source'){url.searchParams.set('source_date',intent.source_date);if(intent.observation_date)url.searchParams.set('observation_date',intent.observation_date);if(intent.revision)url.searchParams.set('revision',intent.revision);}
 else if(intent.mode==='observation')url.searchParams.set('observation_date',intent.observation_date);
 else if(intent.mode==='legacy')url.searchParams.set('date',intent.legacy_date);
 return url.href;
}
