"""Dated four-group projection at the existing A producer completion boundary.

No acquisition or GET execution. Historical bootstrap is explicit and bounded;
the normal daily path evaluates only its target date and reuses validated history.
"""
from __future__ import annotations
import ast,hashlib,importlib.util,json,math,os,stat,struct,sys,time,zipfile
from collections import Counter
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from contextlib import contextmanager

from ops import research_panel_history_checkpoint as history_checkpoint

FLAGS=dict(RESEARCH_ONLY=True,production_allowed=False,buy_gate_updated=False,orders_sent=False)
GROUPS=('original','nav_smallk','nav_pullback','nav_breakout')
CONFIG=Path(__file__).resolve().parents[1]/'docs/handoffs/a_daily_dashboard_closure_20261029/SOURCE_CONFIG.json'
SCHEMA='v4.a_share.daily_product.v1'
LABEL_LINEAGE_SCHEMA='v4.a_share.daily_accepted_label_lineage.v1'
LABEL_LINEAGE_BINDING_SCHEMA='v4.a_share.daily_accepted_label_lineage_binding.v1'
CURRENT_UNIVERSE_EXCLUSION_REASONS=frozenset({'VERIFIED_BSE_OLD_CODE_REPLACED','VERIFIED_DELISTED_NO_CURRENT_BARS'})
STOCK_FRAME_COLUMNS=('ts_code','trade_date','name','market_type','exchange','open','high','low','close','volume')
STOCK_READ_SHARD_SYMBOLS=8

def current_daily_universe(snapshot):
 source=sorted(snapshot.get('original_target_codes') or snapshot['symbols'])
 eligible=snapshot.get('original_quarantine_eligible',{})
 if not isinstance(eligible,dict):raise ValueError('DAILY_QUARANTINE_ELIGIBILITY_INVALID')
 excluded={}
 for symbol in source:
  record=eligible.get(symbol)
  if not isinstance(record,dict):continue
  reason=record.get('reason_code')
  if (record.get('classification')=='QUARANTINED' and record.get('quarantine') is True
      and record.get('target_date_ready') is False and reason in CURRENT_UNIVERSE_EXCLUSION_REASONS):
   excluded[symbol]=reason
 active=[symbol for symbol in source if symbol not in excluded]
 return source,active,excluded

def current_universe_exclusion_summary(excluded):
 return dict(count=len(excluded),by_reason_code=dict(sorted(Counter(excluded.values()).items())))

def canonical(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False,default=lambda x:str(x) if isinstance(x,Decimal) else (_ for _ in ()).throw(TypeError(type(x).__name__))).encode()
def digest(v):return hashlib.sha256(canonical(v)).hexdigest()
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def reference(p):return dict(path=str(Path(p).resolve()),sha256=sha(p))
def checked(r,*,fingerprint=None):
 p=Path(r['path'])
 if not p.is_absolute() or p.is_symlink() or p.resolve(strict=True)!=p or (fingerprint or sha)(p)!=r['sha256']:raise ValueError('DAILY_SOURCE_PIN_DRIFT:'+str(p))
 return p
def save(p,v,immutable=False,*,compress_row=False):
 p=Path(p);raw=canonical(v)+b'\n'
 if immutable and p.exists():
  if p.read_bytes()!=raw:raise ValueError('DAILY_IMMUTABLE_CONFLICT:'+str(p))
  return reference(p)
 from ops.research_daily_capacity import serialized_write
 with serialized_write(p, raw, copies=3 if compress_row and sys.platform=='darwin' and 8192 <= len(raw) <= 1024*1024 else 1):
     p.parent.mkdir(parents=True,exist_ok=True)
     if compress_row and sys.platform=='darwin':
      from ops.research_storage_compaction import publish_daily_row
      return publish_daily_row(p,raw)
     tmp=p.with_name('.'+p.name+f'.{os.getpid()}.pending')
     with tmp.open('xb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
     os.replace(tmp,p);return reference(p)
def module(r,name):
 p=checked(r);raw=p.read_bytes();spec=importlib.util.spec_from_file_location(name,p);m=importlib.util.module_from_spec(spec);sys.modules[name]=m;exec(compile(raw,str(p),'exec'),m.__dict__);return m


def _restore_daily_pointer(path, raw):
    """Restore the exact owned bytes using its prepaid rollback allowance."""
    from ops.research_daily_capacity import serialized_write
    if raw is None:
        path.unlink(missing_ok=True)
        from ops.research_daily_capacity import current_writer
        writer=current_writer()
        if writer is not None:writer.observe(path)
        return
    with serialized_write(path,raw):
        temporary=path.with_name('.'+path.name+f'.{os.getpid()}.rollback.pending')
        with temporary.open('xb') as stream:
            stream.write(raw);stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)


def _publish_daily_pair(root, index, event, expected_index, *, statistics=None, statistics_pointer=None):
    """Keep the original index/event pair together across quota or I/O failure."""
    from ops.research_daily_capacity import prepaid_writes
    paths=(root/'index.json',root/'events/latest.json')
    before={path:path.read_bytes() if path.exists() else None for path in paths}
    if before[paths[0]]!=expected_index:
        raise ValueError('DAILY_PUBLICATION_INDEX_CAS_MOVED')
    after={paths[0]:canonical(index)+b'\n',paths[1]:canonical(event)+b'\n'}
    buffers=[(path,raw,1) for path,raw in after.items()]
    buffers.extend((path,raw,1) for path,raw in before.items() if raw is not None)
    stats_before=None
    if statistics_pointer is not None and statistics_pointer.exists():
        stats_before=statistics_pointer.read_bytes()
        buffers.append((statistics_pointer,stats_before,1))
    with prepaid_writes(buffers):
        for path,raw in before.items():
            if (path.read_bytes() if path.exists() else None)!=raw:
                raise ValueError('DAILY_PUBLICATION_PAIR_CAS_MOVED')
        try:
            save(paths[0],index)
            save(paths[1],event)
            if statistics is not None:statistics()
        except BaseException:
            for path,old in reversed(tuple(before.items())):
                now=path.read_bytes() if path.exists() else None
                if now==old:continue
                if now!=after[path]:raise ValueError('DAILY_PUBLICATION_ROLLBACK_CAS_CONFLICT')
                _restore_daily_pointer(path,old)
            # Optional statistics may have published its final module pointer.
            # Its immutable artifacts remain billed for the failed attempt.
            if statistics_pointer is not None:
                current=statistics_pointer.read_bytes() if statistics_pointer.exists() else None
                if current!=stats_before:
                    value=json.loads(current) if current is not None else {}
                    artifact=value.get('artifact') or {}
                    numeric=event['manifest']
                    bound=(value.get('date')==f"{event['data_date'][:4]}-{event['data_date'][4:6]}-{event['data_date'][6:]}"
                        and isinstance(artifact,dict) and artifact.get('path'))
                    if not bound:
                        raise ValueError('DAILY_STATISTICS_ROLLBACK_CAS_CONFLICT')
                    stored=json.loads(checked(artifact).read_bytes())
                    if stored.get('numeric_manifest')!=numeric:
                        raise ValueError('DAILY_STATISTICS_ROLLBACK_SOURCE_CONFLICT')
                    _restore_daily_pointer(statistics_pointer,stats_before)
            raise

def read_complete_daily_rows(parts,selected,target,*,workers=8,batch_size=128):
 """Read an already-complete daily checkpoint set concurrently and in scope order."""
 from concurrent.futures import ThreadPoolExecutor
 parts=Path(parts)
 if (not selected or selected!=sorted(set(selected)) or type(workers)is not int or workers<1
     or type(batch_size)is not int or batch_size<1):
  raise ValueError('DAILY_CHECKPOINT_BATCH_REQUEST_INVALID')
 paths=[(symbol,parts/(symbol+'.json')) for symbol in selected]
 if any(path.is_symlink() or not path.is_file() for _,path in paths):
  return None

 def read_one(entry):
  symbol,path=entry
  try:
   descriptor=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
  except OSError as error:
   from ops.research_daily_capacity import propagate_capacity_error
   propagate_capacity_error(error)
   raise ValueError('DAILY_CHECKPOINT_UNREADABLE:'+str(path)) from error
  try:
   with os.fdopen(descriptor,'rb') as stream:
    before=os.fstat(stream.fileno())
    raw=stream.read()
    after=os.fstat(stream.fileno())
   def stamp(value):
    return value.st_dev,value.st_ino,value.st_size,value.st_mtime_ns,value.st_ctime_ns
   try:
    current=path.stat(follow_symlinks=False)
   except OSError as error:
    from ops.research_daily_capacity import propagate_capacity_error
    propagate_capacity_error(error)
    raise ValueError('DAILY_CHECKPOINT_MOVED:'+str(path)) from error
   if (stamp(before)!=stamp(after) or stamp(before)!=stamp(current)
       or not stat.S_ISREG(after.st_mode)):
    raise ValueError('DAILY_CHECKPOINT_MOVED:'+str(path))
  except OSError as error:
   from ops.research_daily_capacity import propagate_capacity_error
   propagate_capacity_error(error)
   raise ValueError('DAILY_CHECKPOINT_UNREADABLE:'+str(path)) from error
  try:
   row=json.loads(raw)
  except (UnicodeError,json.JSONDecodeError) as error:
   from ops.research_daily_capacity import propagate_capacity_error
   propagate_capacity_error(error)
   raise ValueError('DAILY_CHECKPOINT_UNREADABLE:'+str(path)) from error
  if row.get('symbol')!=symbol or row.get('data_date')!=str(target):
   raise ValueError('DAILY_PARALLEL_CHECKPOINT_IDENTITY:'+symbol)
  ref=dict(path=str(path.resolve()),sha256=hashlib.sha256(raw).hexdigest())
  return row,ref

 ordered=[]
 worker_count=min(workers,len(paths))
 with ThreadPoolExecutor(max_workers=worker_count,thread_name_prefix='daily-checkpoint-read') as pool:
  for start in range(0,len(paths),batch_size):
   ordered.extend(pool.map(read_one,paths[start:start+batch_size]))
 return ordered

@lru_cache(maxsize=16384)
def _iso_ymd(value):
 return datetime.strptime(value,'%Y%m%d').strftime('%Y-%m-%d')

def iso(d):return _iso_ymd(str(d))
def tristate(v):return 'TRUE' if v is True else 'FALSE' if v is False else 'UNKNOWN'
def config():
 p=Path(os.environ.get('V4_RESEARCH_DAILY_PRODUCT_CONFIG') or CONFIG);v=json.loads(p.read_text())
 if v.get('schema')!='research_daily_product_sources.v1':raise ValueError('DAILY_SOURCE_CONFIG_SCHEMA')
 for k in ('engine','formula','tri_state_core','admission_helper','census'):checked(v[k])
 for ref in v.get('dated_g4_packages',{}).values():checked(ref)
 if v.get('future_calendar'):checked(v['future_calendar'])
 return v,reference(p)

def _exact_typed_end_fact(context,symbol):
 """Exact already-published source fact; never edits its source snapshot."""
 path=os.environ.get('V4_A_DAILY_TYPED_END_FACT_PATH');expected=os.environ.get('V4_A_DAILY_TYPED_END_FACT_SHA256')
 if not path and not expected:return None,None
 if not path or not expected:raise ValueError('TYPED_END_FACT_BINDING_INCOMPLETE')
 ref=dict(path=path,sha256=expected);proof=json.loads(checked(ref).read_bytes());item=context.snapshot['symbols'][symbol]
 if (proof.get('schema')!='V4_EXACT_002731_D30_TYPED_METADATA_V2' or symbol!='002731.SZ' or context.target!=20261030
     or proof.get('symbol')!=symbol or proof.get('target_date')!=context.target or 'history_end_date'in item
     or proof.get('source_generation')!=context.generation
     or context.generation!='d22220537892215832f0c01faeaadd11e282b4d65debf979152597a00d1829b5'
     or proof.get('snapshot')!=context.snapshot_ref
     or context.snapshot_ref['sha256']!='e3a475a74dfd494fbf3177779e634c94509542551a27a6f40802b1c7c6e0202e'
     or proof.get('producer_receipt')!=context.receipt_ref or proof.get('raw_refs')!=item['raw_files']
     or proof.get('original_missing_field')is not True or proof.get('original_reason')!='CURRENT_SYMBOL_HISTORY_END_MISMATCH'
     or proof.get('effective_history_end_date')!=context.target or proof.get('resolved_rows')!=2819
     or proof.get('historical_PIT')is not False or any(proof.get(k)!=v for k,v in FLAGS.items())):
  raise ValueError('TYPED_END_EXACT_SOURCE_SCOPE_CONFLICT')
 helper={key:context.config['admission_helper'][key]for key in ('path','sha256')}
 if proof.get('helper')!=helper or helper['sha256']!='7d67ba9898ebc1e816d082ae43ca0f51e3a9bc16278a589c0104524af925047a':raise ValueError('TYPED_END_HELPER_BINDING_CONFLICT')
 checked(helper);checked(proof['snapshot']);checked(proof['producer_receipt'])
 native=proof['native']
 if native not in item['raw_files'] or native['sha256']!='87c5e2c62f250f72a87cee8dafac4bddd69d38f36a23e6330539911e6dca50af':raise ValueError('TYPED_END_NATIVE_BINDING_CONFLICT')
 if context.d30_projection:
  checked(context.d30_projection.raw_ref(native))
  item=context.d30_projection.raw_item(item)
  q=module(proof['resolved_owner'],'dated_d30_original_raw_owner')
 else:
  checked(native)
  from ops import research_panel_qfq as q
  if sha(Path(q.__file__))!=proof['resolved_owner']['sha256']:raise ValueError('TYPED_END_ORIGINAL_RAW_OWNER_DRIFT')
 checked(proof['resolved_owner']);driver,_=q.authorities(checked(proof['driver']),checked(proof['formula']))
 raw=q.resolved_raw_history(symbol,item,context.target,driver)
 if len(raw)!=2819 or int(raw.trade_date.max())!=context.target:raise ValueError('TYPED_END_RESOLVED_HISTORY_CONFLICT')
 columns=('open','high','low','close','vol','amount');last=raw.loc[raw.trade_date.eq(context.target)]
 if len(last)!=1:raise ValueError('TYPED_END_TARGET_RAW_ROW_CONFLICT')
 target={key:float(last.iloc[0][key])for key in columns}
 if target!=proof['target_ohlcva'] or not all(math.isfinite(v)and v>0 for v in target.values()):raise ValueError('TYPED_END_TARGET_RAW_VALUES_CONFLICT')
 import pyarrow as pa
 from ops.research_panel_logical import parquet as pq
 if set(proof['paired_roles'])!={'selector','backtest'}:raise ValueError('TYPED_END_PAIRED_ROLES_CONFLICT')
 context.unchanged()
 for role,path in context.receipt['candidates'].items():
  bound=proof['paired_roles'][role]
  if (bound['path']!=path or bound['sha256']!=context.receipt['candidate_sha256'][role]
      or bound['generation_id']!=context.generation):raise ValueError('TYPED_END_PAIRED_REFERENCE_CONFLICT')
  if context.d30_projection and role=='selector':
   volume='volume'
   table=context.d30_projection.read(symbol,['open','high','low','close',volume,'amount'],start=context.target)
  else:
   p=Path(path);stamp=p.stat();schema=pq.read_schema(p)
   if (bound['stat']!={'size':stamp.st_size,'mtime_ns':stamp.st_mtime_ns}
       or q.panel_contract(p).get('generation_id')!=context.generation):raise ValueError('TYPED_END_PAIRED_REFERENCE_CONFLICT')
   volume='volume'if'volume'in schema.names else'vol';date=context.target if pa.types.is_integer(schema.field('trade_date').type)else str(context.target)
   table=pq.read_table(p,columns=['ts_code','trade_date','open','high','low','close',volume,'amount'],filters=[('ts_code','=',symbol),('trade_date','=',date)])
   if p.stat()!=stamp:raise ValueError('TYPED_END_PAIRED_TARGET_VALUES_CONFLICT')
  if len(table)!=1:raise ValueError('TYPED_END_PAIRED_TARGET_ROW_MISSING')
  record=table.to_pylist()[0];values={key:float(record[volume if key=='vol'else key])for key in columns}
  if values!=target or values!=bound['target_row']:raise ValueError('TYPED_END_PAIRED_TARGET_VALUES_CONFLICT')
 _exact_typed_acceptance_references(context,proof)
 context.unchanged();return proof,ref


def _exact_typed_acceptance_references(context,proof):
 """Metadata aggregation over real stock-specific accepted source receipts."""
 refs=proof.get('accepted_evidence')
 if not isinstance(refs,list)or len(refs)!=1:raise ValueError('TYPED_SOURCE_REFERENCE_SCOPE_CONFLICT')
 evidence=json.loads(checked(refs[0]).read_bytes())
 if (evidence.get('schema')!='V4_EXACT_002731_D30_EXISTING_SOURCE_REFERENCES_V1' or evidence.get('symbol')!='002731.SZ'
     or evidence.get('target_date')!=20261030 or evidence.get('source_generation')!=context.generation
     or evidence.get('snapshot')!=context.snapshot_ref or evidence.get('native')!=proof['native']
     or evidence.get('raw_refs')!=proof['raw_refs'] or evidence.get('producer_receipt')!=context.receipt_ref
     or evidence.get('historical_PIT')is not False or any(evidence.get(k)!=v for k,v in FLAGS.items())):raise ValueError('TYPED_SOURCE_REFERENCE_APPLICABILITY_CONFLICT')
 admission=json.loads(checked(evidence['original_source_admission']).read_bytes());rows=[r for r in admission['symbol_reconciliation']if r.get('symbol')=='002731'and r.get('market')==0]
 if (admission.get('target_date')!='20261030' or admission.get('technical_failure_count')!=0 or len(rows)!=1):raise ValueError('TYPED_SOURCE_ADMISSION_SCOPE_CONFLICT')
 row=rows[0];lineage=row.get('source_lineage',{})
 if (digest(row)!=evidence['original_source_row_sha256'] or row.get('classification')!='ACCEPTED' or row.get('quarantine')is not False
     or row.get('source_sha256_after')!=proof['native']['sha256'] or row.get('last_date_after')!=20261030 or row.get('target_date_ready')is not True
     or lineage.get('code')!='002731' or lineage.get('market')!=0 or lineage.get('target_date')!=20261030):raise ValueError('TYPED_SOURCE_ADMISSION_ROW_CONFLICT')
 for ref in row.get('raw_response_snapshots',[]):checked(ref)
 checked(lineage['input_ref']);checked(lineage['package'])
 activation=json.loads(checked(evidence['original_native_activation']).read_bytes());items=[r for r in activation['items']if r['symbol']=='002731.SZ']
 if (activation.get('canonical_activated')is not True or len(items)!=1 or digest(items[0])!=evidence['original_native_item_sha256']):raise ValueError('TYPED_SOURCE_NATIVE_ACTIVATION_CONFLICT')
 item=items[0]
 if item['original']['path']!=proof['native']['path'] or item['candidate']['sha256']!=proof['native']['sha256'] or item['backup']['sha256']!=item['original']['sha256']:raise ValueError('TYPED_SOURCE_NATIVE_IDENTITY_CONFLICT')
 checked(item['backup']);checked(item['candidate'])
 preparation=json.loads(checked(evidence['original_preparation']).read_bytes());entries=[r for r in preparation['items']if r['symbol']=='002731.SZ']
 if len(entries)!=1 or digest(entries[0])!=evidence['original_preparation_entry_sha256']or entries[0]['candidate']['sha256']!=row['source_sha256_before']:raise ValueError('TYPED_SOURCE_REPAIR_CHAIN_CONFLICT')
 checked(entries[0]['candidate']);capture=json.loads(checked(evidence['original_capture']).read_bytes())
 if (capture.get('symbol')!='002731.SZ' or str(capture.get('target_date'))!='20261030' or capture.get('response_error')is not None
     or capture.get('request',{}).get('code')!='002731' or capture['request'].get('market')!=0):raise ValueError('TYPED_SOURCE_RAW_CAPTURE_APPLICABILITY_CONFLICT')
 seed=json.loads(checked(evidence['seed_descriptor']).read_bytes());boundary=seed.get('delisting_first_session_boundaries',{}).get('002731.SZ')
 if (boundary!=evidence.get('first_retirement_session')or boundary.get('session_date')!=20261023
     or boundary.get('type')!='SZSE_DELISTING_CONSOLIDATION_FIRST_SESSION_NO_PRICE_LIMIT'
     or boundary.get('raw_source')!=entries[0]['candidate']):raise ValueError('TYPED_SOURCE_HISTORICAL_EXCEPTION_SCOPE_CONFLICT')
 checked(boundary['official_notice']);publication=json.loads(checked(evidence['paired_publication']).read_bytes())
 if publication.get('status')!='ACTUAL_PAIRED_READY_POINTERS_COMMITTED'or publication.get('generation_id')!=context.generation:raise ValueError('TYPED_SOURCE_PAIRED_PUBLICATION_CONFLICT')
 journal_ref=publication['publication_journal']
 if context.d30_projection:journal_ref=context.d30_projection.journal_ref(journal_ref)
 journal=json.loads(checked(journal_ref).read_bytes());published=json.loads(checked(publication['producer_receipt']).read_bytes())
 if journal.get('status')!='COMMITTED'or published.get('status')!='READY'or published.get('generation_id')!=context.generation:raise ValueError('TYPED_SOURCE_PAIRED_ACTUAL_STATUS_CONFLICT')
 for role,path in context.receipt['candidates'].items():
  if (publication['pointers'][role]['actual_target']!=path or journal['after'][role].strip()!=path
      or published['candidate_sha256'][role]!=context.receipt['candidate_sha256'][role]):raise ValueError('TYPED_SOURCE_PAIRED_ACTUAL_IDENTITY_CONFLICT')
 return refs


def _exact_typed_end_validator(helper,helper_ref,proof,*,derive_references=True):
 """Only two original metadata nodes get typed facts; all other AST remains."""
 import copy
 if helper_ref.get('sha256')!='7d67ba9898ebc1e816d082ae43ca0f51e3a9bc16278a589c0104524af925047a':raise ValueError('TYPED_END_HELPER_INTERFACE_DRIFT')
 source=checked(helper_ref);tree=ast.parse(source.read_text());functions=[n for n in tree.body if isinstance(n,ast.FunctionDef)and n.name=='verify_symbol_admission']
 if len(functions)!=1:raise ValueError('TYPED_END_HELPER_INTERFACE_DRIFT')
 original=functions[0]
 if ([arg.arg for arg in original.args.args]!=['code','target_date','source_contract','generation_receipt','quarantine','generation_id','quarantine_path']
     or original.args.posonlyargs or original.args.kwonlyargs or original.args.defaults or original.args.vararg or original.args.kwarg or original.decorator_list
     or hashlib.sha256(ast.dump(original,include_attributes=False).encode()).hexdigest()!=proof['helper_function_ast_sha256']):raise ValueError('TYPED_END_HELPER_INTERFACE_DRIFT')
 predicate=ast.parse("str(symbol.get('history_end_date')) != target_date",mode='eval').body
 nodes=[(i,n)for i,n in enumerate(original.body)if isinstance(n,ast.If)and ast.dump(n.test,include_attributes=False)==ast.dump(predicate,include_attributes=False)]
 expected=ast.parse("if str(symbol.get('history_end_date')) != target_date:\n return {'status':'UNKNOWN','reason':'CURRENT_SYMBOL_HISTORY_END_MISMATCH'}").body[0]
 if len(nodes)!=1 or ast.dump(nodes[0][1],include_attributes=False)!=ast.dump(expected,include_attributes=False):raise ValueError('TYPED_END_HELPER_PREDICATE_DRIFT')
 index,_=nodes[0];adapted=copy.deepcopy(original);adapted.body[index].test=ast.parse('str(_typed_history_end_date) != target_date',mode='eval').body
 lookup=ast.parse("references = [*symbol.get('accepted_evidence', [])]").body[0]
 assignments=[i for i,node in enumerate(original.body)if ast.dump(node,include_attributes=False)==ast.dump(lookup,include_attributes=False)]
 if len(assignments)!=1:raise ValueError('TYPED_END_HELPER_REFERENCE_LOOKUP_DRIFT')
 lookup_index=assignments[0];state={'used':False}
 def references(symbol):
  value=symbol.get('accepted_evidence',[])
  if not isinstance(value,list):raise ValueError('TYPED_END_EXISTING_REFERENCE_FIELD_INVALID')
  if 'accepted_evidence'not in symbol or value==[]:
   state['used']=True;return proof['accepted_evidence']
  return value
 if derive_references:adapted.body[lookup_index].value.elts[0].value=ast.parse('_typed_accepted_evidence(symbol)',mode='eval').body
 restored=copy.deepcopy(adapted);restored.body[index].test=copy.deepcopy(original.body[index].test)
 if derive_references:restored.body[lookup_index]=copy.deepcopy(original.body[lookup_index])
 if ast.dump(restored,include_attributes=False)!=ast.dump(original,include_attributes=False):raise ValueError('TYPED_END_HELPER_OTHER_AST_DRIFT')
 environment={**helper.__dict__,'_typed_history_end_date':proof['effective_history_end_date'],'_typed_accepted_evidence':references}
 exec(compile(ast.fix_missing_locations(ast.Module(body=[adapted],type_ignores=[])),str(source),'exec'),environment)
 validator=environment['verify_symbol_admission'];validator.typed_reference_state=state;return validator


def _census(r,asof,observation):
 p=checked(r)
 return _compiled_census(p,r['sha256'],asof,observation)


@lru_cache(maxsize=32)
def _compiled_census(p,source_sha,asof,observation):
 raw=p.read_bytes()
 if hashlib.sha256(raw).hexdigest()!=source_sha:raise ValueError('DAILY_CENSUS_SOURCE_CHANGED:'+str(p))
 tree=ast.parse(raw.decode());fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='analyze')
 class BindDate(ast.NodeTransformer):
  def visit_Constant(self,node):
   if type(node.value) is int and node.value in (20261027,20261028):return ast.copy_location(ast.Constant(asof if node.value==20261027 else observation),node)
   # Keep the reviewed R5 descriptor namespace stable; values carry actual dates.
   if isinstance(node.value,str):return ast.copy_location(ast.Constant(node.value.replace('D27','D28').replace('D26','D27')),node)
   return node
 env={'math':math};exec(compile(ast.fix_missing_locations(ast.Module(body=[BindDate().visit(fn)],type_ignores=[])),str(p),'exec'),env);return env['analyze']

class D30SelectorProjection:
 """Read the exact historical 002731 source through its pinned V4 projection."""
 symbol='002731.SZ'
 target=20261030
 schema='v4.a_share.d30_frozen_selector.v1'

 @classmethod
 def configured(cls,target):
  if target!=cls.target:return None
  path=os.environ.get('V4_A_DAILY_D30_SELECTOR_BINDING_PATH')
  expected=os.environ.get('V4_A_DAILY_D30_SELECTOR_BINDING_SHA256')
  if not path and not expected:return None
  if not path or not expected:raise ValueError('D30_SELECTOR_BINDING_INCOMPLETE')
  return cls(dict(path=path,sha256=expected))

 def __init__(self,binding_ref):
  self.ref=binding_ref
  self._identities={}
  binding=self._pinned_json(binding_ref)
  typed=dict(path=os.environ.get('V4_A_DAILY_TYPED_END_FACT_PATH'),
             sha256=os.environ.get('V4_A_DAILY_TYPED_END_FACT_SHA256'))
  if binding.get('schema')!=self.schema or binding.get('typed_fact')!=typed:
   raise ValueError('D30_SELECTOR_TYPED_FACT_BINDING')
  proof=self._pinned_json(typed)
  self.selector=proof['paired_roles']['selector']
  self.backtest=proof['paired_roles']['backtest']
  self.footer=binding['selector_contract']
  self.calendars=binding['observed_calendars']
  if (proof.get('schema')!='V4_EXACT_002731_D30_TYPED_METADATA_V2' or proof.get('symbol')!=self.symbol
      or proof.get('target_date')!=self.target or proof.get('source_generation')!=self.footer.get('generation_id')
      or self.footer.get('asof_date')!=self.target or self.footer.get('generation_manifest_path')!=proof['producer_receipt']['path']
      or self.footer['market_basis']['A']['price_basis']!='QFQ_ASOF' or self.footer.get('historical_PIT') is not False
      or set(self.calendars)!={'SH','SZ','BJ'}
      or any(not days or days!=sorted(set(days)) or days[-1]>self.target for days in self.calendars.values())):
   raise ValueError('D30_SELECTOR_ORIGINAL_METADATA_BINDING')
  self.native_relocation=binding['native_source_relocation']
  self.journal_relocation=binding['journal_relocation']
  witness=self._pinned_json(proof['accepted_evidence'][0])
  publication=self._pinned_json(witness['paired_publication'])
  if (self.native_relocation['original']!=proof['native']
      or self.journal_relocation['original']!=publication['publication_journal']):
   raise ValueError('D30_SELECTOR_RELOCATED_INPUT_IDENTITY')
  for relocation in (self.native_relocation,self.journal_relocation):
   original,retained=relocation['original'],relocation['retained']
   if original['sha256']!=retained['sha256'] or original['path']==retained['path']:
    raise ValueError('D30_SELECTOR_RELOCATED_INPUT_SHA_BINDING')
   path=checked(retained)
   self._identities[path]=self._stamp(path)
  producer=self._pinned_json(proof['producer_receipt'])
  for role,original in (('selector',self.selector),('backtest',self.backtest)):
   if (original['generation_id']!=proof['source_generation'] or producer['candidates'][role]!=original['path']
       or producer['candidate_sha256'][role]!=original['sha256']):
    raise ValueError('D30_SELECTOR_PAIRED_RECEIPT_BINDING')
  overlay=self._pinned_json(binding['overlay'])
  target=overlay['targets']['13']
  exact=self._pinned_json(binding['exact_replay'])
  if (not target.get('physical_reference_only') or target['path']!=self.selector['path']
      or target['old_sha256']!=self.selector['sha256'] or target['generation']!=self.footer['generation_id']
      or target['asof']!=str(self.target) or exact.get('status')!='OS_DENIED_ORIGINALS_FULL_FORWARD_INVERSE_EXACT_PASS'
      or any(binding[key]!={field:exact[section][field] for field in ('path','sha256')}
             for key,section in (('reader','source'),('overlay','manifest')))
      or exact['totals']['13']['old_rows']!=target['totals']['old_rows']):
   raise ValueError('D30_SELECTOR_OVERLAY_IDENTITY_BINDING')
  backtest=Path(self.backtest['path'])
  observed=backtest.stat()
  if self.backtest['stat']!={'size':observed.st_size,'mtime_ns':observed.st_mtime_ns}:
   raise ValueError('D30_SELECTOR_BACKTEST_STAT_BINDING')
  from ops.research_panel_qfq import panel_contract,sha as file_sha
  if file_sha(backtest)!=self.backtest['sha256'] or panel_contract(backtest)!=self.footer:
   raise ValueError('D30_SELECTOR_BACKTEST_SHA_OR_FOOTER_BINDING')
  self._identities[backtest]=self._stat_identity(observed)
  reader_path=checked(binding['reader'])
  before=self._stamp(reader_path)
  reader=module(binding['reader'],'v4_d30_frozen_selector_reader')
  self._identities[reader_path]=before
  self.overlay=reader.FrozenOverlay(Path(binding['overlay']['path']),binding['overlay']['sha256'],symbols={self.symbol})
  self.unchanged()

 def _pinned_json(self,ref):
  path=Path(ref['path'])
  self._identities[path]=self._stamp(path)
  raw=checked(ref).read_bytes()
  if hashlib.sha256(raw).hexdigest()!=ref['sha256']:raise ValueError('D30_SELECTOR_BINDING_CHANGED')
  return json.loads(raw)

 @staticmethod
 def _stat_identity(s):
  return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns

 @classmethod
 def _stamp(cls,path):
  return cls._stat_identity(path.stat())

 def raw_ref(self,ref):
  if ref['path']!=self.native_relocation['original']['path']:return ref
  if ref!=self.native_relocation['original']:raise ValueError('D30_SELECTOR_NATIVE_RELOCATION_CONFLICT')
  return {**ref,**self.native_relocation['retained']}

 def raw_item(self,item):
  return {**item,'raw_files':[self.raw_ref(ref) for ref in item['raw_files']]}

 def journal_ref(self,ref):
  if ref!=self.journal_relocation['original']:raise ValueError('D30_SELECTOR_JOURNAL_RELOCATION_CONFLICT')
  return self.journal_relocation['retained']

 def unchanged(self):
  if any(self._stamp(path)!=stamp for path,stamp in self._identities.items()):
   raise ValueError('D30_SELECTOR_BINDING_CHANGED')
  self.overlay.base.unchanged()

 def read(self,symbol,columns,*,start=None):
  if symbol!=self.symbol:raise ValueError('D30_SELECTOR_SYMBOL_OUTSIDE_TYPED_SCOPE')
  self.unchanged()
  table=self.overlay.read('13',symbols=[symbol],columns=columns,start=start,end=self.target)
  self.unchanged()
  return table


class SourceContext:
 def __init__(self,data_root,target,*,source_config=None,calendar_seed=None,timing_enabled=False):
  init_started=time.perf_counter() if timing_enabled else None
  self._timing_enabled=bool(timing_enabled);self._shared_calendar_seed_used=calendar_seed is not None;self._timing={'read_seconds':0.0,'event_cache_lock_wait_seconds':0.0,'event_cache_lock_hold_seconds':0.0}
  from ops.research_panel_qfq import panel_contract
  self.data_root=Path(data_root).resolve();self.target=int(target);self.config,self.config_ref=(source_config if source_config else config());self.root=self.data_root/'daily_products/a_share'
  from ops.research_storage_pair import current_binding
  self.pair_binding=current_binding(self.data_root)
  self.pointer=self.data_root/'data_layer_interface_current/CURRENT_SELECTOR_READY_PANEL.txt';self.backpointer=self.data_root/'backtest_panel_interface_current/CURRENT_BACKTEST_BASE_PANEL.txt'
  self.d30_projection=D30SelectorProjection.configured(self.target)
  if self.d30_projection:
   if Path(self.d30_projection.selector['path']).parents[3]!=self.data_root:
    raise ValueError('D30_SELECTOR_DATA_ROOT_BINDING')
   self.panel=Path(self.d30_projection.selector['path'])  # Original lineage identity only.
   self.footer=self.d30_projection.footer
  else:
   self.pointer_bytes=self.pair_binding.pointer_bytes('selector') if self.pair_binding else self.pointer.read_bytes();self.back_bytes=self.pair_binding.pointer_bytes('backtest') if self.pair_binding else self.backpointer.read_bytes()
   self.panel=Path(self.pointer_bytes.decode('utf-8-sig').strip());self.footer=panel_contract(self.panel);back=panel_contract(Path(self.back_bytes.decode('utf-8-sig').strip()))
   if self.footer.get('asof_date')!=self.target or self.footer.get('generation_id')!=back.get('generation_id'):raise ValueError('DAILY_PAIRED_GENERATION_OR_DATE_CONFLICT')
  self.generation=self.footer['generation_id'];self.receipt_ref=reference(Path(self.footer['generation_manifest_path']));self.receipt=json.loads(checked(self.receipt_ref).read_text());self.snapshot_ref=self.receipt['adjustment_snapshot'];self.snapshot=json.loads(checked(self.snapshot_ref).read_text());self.quarantine_ref=self.receipt['quarantine_manifest'];self.quarantine=json.loads(checked(self.quarantine_ref).read_text())
  if self.receipt.get('generation_id')!=self.generation or self.quarantine.get('generation_id')!=self.generation or self.snapshot.get('asof_date')!=self.target:raise ValueError('DAILY_RECEIPT_SNAPSHOT_IDENTITY_CONFLICT')
  if (self.footer.get('snapshot_file_sha256')!=self.snapshot_ref['sha256'] or self.receipt.get('snapshot_file_sha256')!=self.snapshot_ref['sha256'] or self.receipt['candidates']['selector']!=str(self.panel)):raise ValueError('DAILY_SNAPSHOT_SHA_CONFLICT')
  self.source_scope,self.scope,self.current_universe_exclusions=current_daily_universe(self.snapshot)
  if len(self.source_scope)!=len(set(self.source_scope)) or not self.source_scope or len(self.scope)!=len(set(self.scope)) or not self.scope:raise ValueError('DAILY_PROCESSED_UNIVERSE_INVALID')
  self._stock_scope=frozenset(self.scope)
  self.panel_stat=None if self.d30_projection else self.panel.stat();self.identity=dict(generation=self.generation,input_sha256=self.footer['input_sha256'],snapshot=self.snapshot_ref,selector_artifact_sha256=self.receipt['candidate_sha256']['selector'],asof=self.target,basis=self.footer['market_basis']['A'],historical_PIT=False)
  label_root=os.environ.get('V4_RESEARCH_EVENT_LABEL_SOURCE_ROOT')
  self.label_results,self.label_bindings,self.label_retained=label_index_bindings(Path(label_root),self.target) if label_root else ({},{},{})
  admission_snapshot=self.snapshot
  if self.d30_projection:
   symbol=self.d30_projection.symbol;items=self.snapshot['symbols']
   admission_snapshot={**self.snapshot,'symbols':{**items,symbol:self.d30_projection.raw_item(items[symbol])}}
  self.helper=module(self.config['admission_helper'],'dated_original_admission');self.hash_cache={};original_read=self.helper.read_json;self.helper.read_json=lambda p:admission_snapshot if Path(p)==Path(self.snapshot_ref['path']) else original_read(p);self.helper.sha256_file=self.cached_sha
  reader=self.pointer.with_name('DATA_LAYER_INTERFACE.py');self.reader_ref=reference(reader);from ops.research_panel_reader_compat import semantic_reader_identity;self.cache_reader_ref,self.reader_transport_provenance=semantic_reader_identity(self.reader_ref,self.config_ref);self.identity['reader_provenance']=dict(actual_reader=self.reader_ref,transport_equivalence=self.reader_transport_provenance);self.reader=module(self.reader_ref,'dated_original_shared_reader');from_binding=__import__('ops.research_storage_pair',fromlist=['bind_shared_reader']);from_binding.bind_shared_reader(self.reader,self.pair_binding);self._engine=None
  if self.d30_projection:self.identity['selector_projection']=self.d30_projection.ref
  calendar_started=time.perf_counter() if timing_enabled else None
  self._calendar_source_scan_seconds=0.0
  self.calendars=self._restore_calendar_seed(calendar_seed) if calendar_seed is not None else self._calendars()
  if timing_enabled:
   self._calendar_init_seconds=time.perf_counter()-calendar_started
   self._context_init_seconds=time.perf_counter()-init_started
  self._g4={}
 def export_calendar_seed(self):
  payload=dict(schema='v4.a_share.daily_product_calendar_seed.v1',generation=self.generation,target=self.target,
      source_identity_sha256=digest(self.identity),config_ref=self.config_ref,
      calendars={exchange:list(days) for exchange,days in self.calendars.items()})
  return dict(payload=payload,sha256=digest(payload))
 def _restore_calendar_seed(self,seed):
  payload=seed.get('payload') if isinstance(seed,dict) else None
  if (not isinstance(payload,dict) or seed.get('sha256')!=digest(payload)
      or payload.get('schema')!='v4.a_share.daily_product_calendar_seed.v1'
      or payload.get('generation')!=self.generation or payload.get('target')!=self.target
      or payload.get('source_identity_sha256')!=digest(self.identity)
      or payload.get('config_ref')!=self.config_ref):
   raise ValueError('DAILY_SHARED_CALENDAR_SOURCE_IDENTITY_CONFLICT')
  if self.config.get('future_calendar'):checked(self.config['future_calendar'])
  calendars=payload.get('calendars')
  if not isinstance(calendars,dict) or set(calendars)!= {'SH','SZ','BJ'}:
   raise ValueError('DAILY_SHARED_CALENDAR_SHAPE_CONFLICT')
  restored={}
  for exchange,values in calendars.items():
   if not isinstance(values,(list,tuple)) or any(type(day) is not int for day in values):
    raise ValueError('DAILY_SHARED_CALENDAR_DATE_TYPE_CONFLICT')
   if list(values)!=sorted(set(values)):
    raise ValueError('DAILY_SHARED_CALENDAR_ORDER_CONFLICT')
   try:
    if any(datetime.strptime(str(day),'%Y%m%d').strftime('%Y%m%d')!=str(day) for day in values):
     raise ValueError('DAILY_SHARED_CALENDAR_DATE_VALUE_CONFLICT')
   except ValueError as error:
    from ops.research_daily_capacity import propagate_capacity_error
    propagate_capacity_error(error)
    raise ValueError('DAILY_SHARED_CALENDAR_DATE_VALUE_CONFLICT') from error
   restored[exchange]=list(values)
  return restored
 @property
 def timing_snapshot(self):
  return dict(self._timing)
 def cached_sha(self,p):
  p=Path(p);s=p.stat();stamp=(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
  if str(p) in self.hash_cache:
   old,h=self.hash_cache[str(p)]
   if old!=stamp:raise ValueError('DAILY_REFERENCE_CHANGED:'+str(p))
   return h
  h=sha(p);self.hash_cache[str(p)]=(stamp,h);return h
 def unchanged(self):
  if self.pair_binding:self.pair_binding.assert_open()
  if self.d30_projection:
   self.d30_projection.unchanged();return
  s=self.panel.stat()
  if (self.pair_binding is None and (self.pointer.read_bytes()!=self.pointer_bytes or self.backpointer.read_bytes()!=self.back_bytes)) or (s.st_size,s.st_mtime_ns,s.st_ino)!=(self.panel_stat.st_size,self.panel_stat.st_mtime_ns,self.panel_stat.st_ino):raise ValueError('DAILY_GENERATION_CHANGED_DURING_PROJECTION')
 def _calendars(self):
  from ops.research_panel_logical import parquet as pq
  dates={e:set() for e in ('SH','SZ','BJ')}
  if self.d30_projection:
   dates={e:set(days) for e,days in self.d30_projection.calendars.items()}
  else:
   scan_started=time.perf_counter() if self._timing_enabled else None
   for batch in pq.ParquetFile(self.panel).iter_batches(columns=['exchange','trade_date'],batch_size=131072):
    for e,d in zip(batch.column(0).to_pylist(),batch.column(1).to_pylist()):
     if e in dates and int(d)<=self.target:dates[e].add(int(d))
   if self._timing_enabled:self._calendar_source_scan_seconds=time.perf_counter()-scan_started
  if self.config.get('future_calendar'):
   pinned=json.loads(checked(self.config['future_calendar']).read_text());periods=pinned['markets']['a_share']['holiday_periods'];day=datetime.strptime(str(self.target),'%Y%m%d')+timedelta(days=1)
   while day.year==pinned['year']:
    if day.weekday()<5 and not any(v['start']<=day.strftime('%Y%m%d')<=v['end'] for v in periods):
     for values in dates.values():values.add(int(day.strftime('%Y%m%d')))
    day+=timedelta(days=1)
  return {e:sorted(v) for e,v in dates.items()}
 def qualify(self,symbol):
  args=(symbol,str(self.target),self.footer,self.receipt,self.quarantine,self.generation,Path(self.quarantine_ref['path']))
  original=self.helper.verify_symbol_admission(*args)
  if (symbol!='002731.SZ' or self.target!=20261030 or original.get('reason')!='CURRENT_SYMBOL_HISTORY_END_MISMATCH'
      or 'history_end_date' in self.snapshot.get('symbols',{}).get(symbol,{})):return original
  proof,proof_ref=_exact_typed_end_fact(self,symbol)
  if proof is None:return original
  date_only=_exact_typed_end_validator(self.helper,self.config['admission_helper'],proof,derive_references=False)(*args)
  validator=_exact_typed_end_validator(self.helper,self.config['admission_helper'],proof)
  result=validator(*args)if date_only.get('reason')=='CURRENT_SYMBOL_ACCEPTANCE_REFERENCES_MISSING'else date_only
  if result.get('status')=='CURRENT_PRODUCER_ACCEPTED_FOR_REQUESTED_RESEARCH':
   result.update(history_end_date=str(proof['effective_history_end_date']),history_end_metadata=dict(
    schema='EXACT_D30_002731_TYPED_METADATA_CONSUMER_V2',original_missing_fields=proof['original_missing_fields'],original_admission=original,
    date_only_admission=date_only,effective_date_is_derived=True,evidence=proof_ref,original_helper=proof['helper'],
    derived_accepted_evidence=proof['accepted_evidence']if validator.typed_reference_state['used']else[],
    validator=reference(Path(__file__)),snapshot_bytes_unchanged=True))
  return result
 def read_stock_frames(self,symbols):
  """Read one bounded same-day shard through the existing authoritative Reader."""
  if self.d30_projection:
   return {}
  if (not 1<=len(symbols)<=STOCK_READ_SHARD_SYMBOLS or len(set(symbols))!=len(symbols)
      or not self._stock_scope.issuperset(symbols)):
   raise ValueError('DAILY_STOCK_SHARD_INPUT_SCOPE_CONFLICT')
  target=str(self.target)
  self.unchanged()
  frame=self.reader.load_selector_ready(columns=STOCK_FRAME_COLUMNS,
      filters=[('ts_code','in',list(symbols)),('trade_date','<=',target)],panel_path=self.panel,profile=None)
  self.unchanged()
  if not frame.ts_code.isin(symbols).all() or (frame.trade_date.astype(str)>target).any():
   raise ValueError('DAILY_STOCK_SHARD_SCOPE_CONFLICT')
  partitions={symbol:partition for symbol,partition in frame.groupby('ts_code',sort=False)}
  return {symbol:(symbol,self.generation,self.target,partitions.get(symbol,frame.iloc[:0]))
          for symbol in symbols}

 def prefetch_stock_frames(self,symbols):
  """Retain only the next adjacent tasks' frames in this owner worker."""
  self._stock_frame_seeds={}
  if len(symbols)<2:
   return
  started=time.perf_counter() if self._timing_enabled else None
  try:
   self._stock_frame_seeds=self.read_stock_frames(symbols)
  except (ValueError,KeyError,TypeError,OSError) as error:
   from ops.research_daily_capacity import propagate_capacity_error
   propagate_capacity_error(error)
   self.unchanged()
  finally:
   if started is not None:self._timing['read_seconds']+=time.perf_counter()-started

 def _read_frame(self,symbol):
  self.unchanged()
  if self.d30_projection:
   frame=self.d30_projection.read(symbol,list(STOCK_FRAME_COLUMNS)).to_pandas()
  else:
   seeds=getattr(self,'_stock_frame_seeds',None)
   seed=seeds.pop(symbol,None) if seeds else None
   if seed is not None and seed[:3]==(symbol,self.generation,self.target):
    frame=seed[3]
    if frame.ts_code.eq(symbol).all() and (frame.trade_date.astype(str)<=str(self.target)).all():
     self.unchanged()
     return frame
   # Preserve original profile/basis/date validation through the shared reader.
   frame=self.reader.load_selector_ready(columns=STOCK_FRAME_COLUMNS,
       filters=[('ts_code','=',symbol),('trade_date','<=',str(self.target))],panel_path=self.panel,profile=None)
  self.unchanged()
  return frame

 def read(self,symbol):
  started=time.perf_counter() if self._timing_enabled else None
  try:
   frame=self._read_frame(symbol).sort_values('trade_date',kind='stable')
   if frame.empty:return [],None
   if frame.trade_date.duplicated().any() or not frame.ts_code.eq(symbol).all() or not frame.exchange.astype(str).eq(symbol[-2:]).all() or not set(frame.market_type.astype(str))<={'A_SHARE','BJ'}:raise ValueError('DAILY_SYMBOL_PREFIX_CONFLICT:'+symbol)
   bars=[dict(trade_date=int(r.trade_date),open=str(r.open),high=str(r.high),low=str(r.low),close=str(r.close),vol=str(r.volume)) for r in frame.itertuples()]
   names=frame.name[frame.name.map(lambda value:isinstance(value,str) and bool(value.strip()))]
   name=names.iloc[-1].strip() if len(names) else None
   return bars,name
  finally:
   if started is not None:self._timing['read_seconds']+=time.perf_counter()-started
 def row_counts(self,symbols,*,batch_size=64):
  """Exact planning counts through the same Reader, at most 64 stocks in RAM."""
  selected=list(symbols)
  if (selected!=sorted(set(selected)) or not set(selected)<=set(self.scope)
      or type(batch_size)is not int or not 1<=batch_size<=64):
   raise ValueError('DAILY_COUNT_BATCH_SCOPE_INVALID')
  # Preserve the separately bound legacy typed projection's original Reader.
  if self.d30_projection:return {symbol:len(self.read(symbol)[0])for symbol in selected}
  counts={symbol:0 for symbol in selected}
  for start in range(0,len(selected),batch_size):
   batch=selected[start:start+batch_size]
   self.unchanged()
   frame=self.reader.load_selector_ready(columns=['ts_code','trade_date','market_type','exchange'],
       filters=[('ts_code','in',batch),('trade_date','<=',str(self.target))],panel_path=self.panel,profile=None)
   self.unchanged()
   if frame.empty:continue
   if (frame.duplicated(['ts_code','trade_date']).any() or not frame.ts_code.isin(batch).all()
       or not frame.exchange.astype(str).eq(frame.ts_code.astype(str).str[-2:]).all()
       or not set(frame.market_type.astype(str))<={'A_SHARE','BJ'}):
    raise ValueError('DAILY_SYMBOL_PREFIX_CONFLICT:'+','.join(batch))
   if frame.trade_date.map(int).gt(self.target).any():raise ValueError('DAILY_COUNT_TARGET_DATE_CONFLICT')
   counts.update({symbol:int(count)for symbol,count in frame.groupby('ts_code',sort=False,observed=True).size().items()})
  return counts
 def engine(self):
  if self._engine is None:self._engine=module(self.config['engine'],'dated_exact_original_engine');self.core=module(self.config['tri_state_core'],'dated_original_tristate')
  return self._engine
 def census(self,asof):
  ref=self.config['census'];path=checked(ref,fingerprint=self.cached_sha)
  return _compiled_census(path,ref['sha256'],asof,asof)
 def g4_reference(self,symbol,date,qualification):
  # Source is an existing bound dated package; never fetch in this projection.
  date=int(date);pin=self.config.get('dated_g4_packages',{}).get(str(date))
  if pin is None:
   syncpath=Path(os.environ.get('V4_RESEARCH_PANEL_RECEIPT_ROOT') or self.data_root.parent.parent/'research_panel_daily/receipts')/'a_sync_authority/official_daily'/str(date)/'input.json'
   if syncpath.is_file():pin=json.loads(syncpath.read_text()).get('package')
  if pin is None:return dict(date=date,correspondence_status='UNKNOWN',reason='RAW_G4_PREV_CLOSE_SOURCE_MISSING')
  if date not in self._g4:
   from ops._a_share_daily_sync_parts.official_daily_package import parse_package
   p=checked(pin);raw=p.read_bytes();parsed,_=parse_package(raw,date);values={}
   with zipfile.ZipFile(p) as z:
    blocks={name:z.read(name) for name in {lineage['md1_member']['name'] for _,lineage,_ in parsed.values()}}
    for (market,code),(bar,lineage,volume) in parsed.items():
     block=blocks[lineage['md1_member']['name']];previous=struct.unpack_from('<d',block,lineage['md1_byte_offset']+4)[0];values[code+'.'+{0:'SZ',1:'SH',2:'BJ'}[market]]=dict(date=date,close=bar['close'],prev_close=previous,ohlc={k:bar[k] for k in ('open','high','low','close')},source=pin)
   self._g4[date]=values
  value=self._g4[date].get(symbol)
  if value is None:return dict(date=date,correspondence_status='UNKNOWN',reason='RAW_G4_SYMBOL_ABSENT')
  matches=[]
  for r in qualification.get('verified_raw_sources',[]):
   raw=checked(r).read_bytes()
   for off in range(0,len(raw),32):
    if struct.unpack_from('<I',raw,off)[0]==date:
     prices=struct.unpack_from('<4I',raw,off+4);matches.append(all(Decimal(str(value['ohlc'][k])).quantize(Decimal('.01'))==Decimal(v)/100 for k,v in zip(('open','high','low','close'),prices)))
  return dict(value,correspondence_status='TRUE' if matches and all(matches) else 'UNKNOWN',reason=None if matches and all(matches) else 'RAW_G4_NATIVE_PARITY_UNCONFIRMED')

def source_inputs(context,symbol,bars,asof,qualification,*,retain=None,prefix_reuse=None):
 """Original formula/AST only; caller controls registered real computation."""
 engine=context.engine()
 if prefix_reuse is None:
  result=engine.compute(bars,'prefix')
  if retain is not None:retain(result)
  rows=result['rows']
 else:
  fields=('B1','B2','B3','突破','突破接十字星','零上二金','零下二金','一级买点','二级买点')
  if retain is not None or prefix_reuse.get('fields')!=fields:raise ValueError('CANNOT_CONFIRM_PREFIX_REUSE_CONSUMED_FIELDS')
  pins={'engine':'ae4243ec9582055fb6f2ee796978ad20e17f9dee7a56388063cbdbcb56ef0d1c','formula':'d35c9a30d7133420272ee5a2014f67ce64c0c7cd5a5ef9c16b846c025e2a05ac','tri_state_core':'e5bbeed5cfa665ef863f0cacb0bb6b13a17ebe957c1429eaaa8dea0acaf44a35','census':'75ed99318a149f2b57cbedd42618e5d5910d60ae2dd11f7fcb159c3fb3a6f2ef'}
  if any(context.config[k]['sha256']!=value or context.cached_sha(Path(context.config[k]['path']))!=value for k,value in pins.items()):raise ValueError('CANNOT_CONFIRM_PREFIX_CAUSALITY_PINS')
  if context.cached_sha(Path(context.config_ref['path']))!=context.config_ref['sha256']:raise ValueError('CANNOT_CONFIRM_PREFIX_CONFIG_DRIFT')
  if (prefix_reuse.get('symbol')!=symbol or prefix_reuse.get('generation')!=context.generation
      or prefix_reuse.get('identity')!=digest(context.identity) or prefix_reuse.get('config')!=digest(context.config)
      or prefix_reuse.get('config_ref')!=digest(context.config_ref) or prefix_reuse.get('qualification')!=digest(qualification) or prefix_reuse.get('target')!=context.target
      or not bars or bars[-1]['trade_date']!=int(asof) or int(asof)>context.target
      or tuple(b['trade_date'] for b in bars)!=prefix_reuse['dates'][:len(bars)]
      or digest(bars)!=prefix_reuse['prefix_sha256'].get(int(asof))):raise ValueError('CANNOT_CONFIRM_PREFIX_REUSE_IDENTITY_OR_PREFIX_DRIFT')
  proof_key=tuple((k,context.config[k]['path'],v) for k,v in pins.items())
  if getattr(context,'_history_prefix_causal_proof',None)!=proof_key:
   assignments={a['name']:engine.Parser(a['expression']).parse() for a in engine.inventory()['assignments']};proved=set();visiting=set()
   def visit(node):
    kind=node[0]
    if kind=='var':
     variable=node[1]
     if variable in {'OPEN','HIGH','LOW','CLOSE','VOL','DRAWNULL'}:return
     if variable not in assignments or variable in visiting:raise ValueError('CANNOT_CONFIRM_PREFIX_NONCAUSAL_VARIABLE:'+variable)
     if variable not in proved:
      visiting.add(variable);visit(assignments[variable]);visiting.remove(variable);proved.add(variable)
    elif kind=='call':
     if node[1] not in {'MA','EMA','SMA','REF','COUNT','BARSLAST','CROSS','HHV','LLV'}:raise ValueError('CANNOT_CONFIRM_PREFIX_NONCAUSAL_FUNCTION:'+node[1])
     for argument in node[2]:visit(argument)
    elif kind=='binary':visit(node[2]);visit(node[3])
    elif kind=='unary':visit(node[2])
    elif kind not in {'number','text'}:raise ValueError('CANNOT_CONFIRM_PREFIX_AST_UNKNOWN')
   for field in fields:visit(('var',field))
   context._history_prefix_causal_proof=proof_key
  rows=list(prefix_reuse['rows'][:len(bars)])
 last=rows[-1];signals=context.core.signals(last['values']);breakout={r['trade_date']:tristate(engine.boolean(r['values'].get('突破'))) for r in rows}
 answer=dict(symbol=symbol,rows=rows,source_bar_exact={'amount':0},index_sha256=context.config_ref['sha256'])
 census=context.census(asof) if isinstance(context,SourceContext) else _census(context.config['census'],asof,asof)
 summary,_=census(answer);stage=summary.get('stage','UNKNOWN')
 if stage=='UNKNOWN_NONPOSITIVE_OR_INVALID_PRICE':
  def verified_clean_suffix():
   identity=getattr(context,'identity',{});basis=identity.get('basis',{})
   if (not isinstance(qualification,dict)
       or qualification.get('status')!='CURRENT_PRODUCER_ACCEPTED_FOR_REQUESTED_RESEARCH'
       or not symbol.endswith(('.SH','.SZ','.BJ')) or type(asof)is not int
       or type(context.target)is not int or asof!=context.target or identity.get('asof')!=asof
       or identity.get('generation')!=context.generation or not identity.get('input_sha256')
       or not identity.get('selector_artifact_sha256') or not isinstance(identity.get('snapshot'),dict)
       or not identity['snapshot'].get('sha256') or basis.get('asof_date')!=context.target
       or basis.get('price_basis')!='QFQ_ASOF' or basis.get('volume_basis')!='QFQ_EVENT_VOLUME'
       or basis.get('amount_basis')!='RAW_TURNOVER' or len(rows)!=len(bars) or len(rows)<3):
    return None
   dates=tuple(row.get('trade_date') for row in rows)
   input_dates=tuple(bar.get('trade_date') for bar in bars)
   if (not all(type(day)is int for day in dates) or dates!=input_dates
       or not all(dates[index]<dates[index+1] for index in range(len(dates)-1))
       or tuple(breakout)!=dates or summary.get('symbol')!=symbol
       or summary.get('history_bars')!=len(rows) or summary.get('first')!=dates[0]
       or summary.get('last')!=dates[-1] or dates[-1]!=asof):
    return None
   parsed=[];last_nonpositive=None
   for index,(row,bar) in enumerate(zip(rows,bars)):
    values=row.get('values');ohlcv=row.get('ohlcv')
    if not isinstance(values,dict) or '突破' not in values or not isinstance(ohlcv,dict):
     return None
    raw=[ohlcv.get(key) for key in ('open','high','low','close','vol')]
    source_raw=[bar.get(key) for key in ('open','high','low','close','vol')]
    if any(value is None or isinstance(value,bool) for value in (*raw,*source_raw)):
     return None
    try:numeric=[float(value) for value in raw];source_numeric=[float(value) for value in source_raw]
    except (TypeError,ValueError,OverflowError):
     return None
    if (not all(math.isfinite(value) for value in (*numeric,*source_numeric))
        or numeric!=source_numeric):
     return None
    parsed.append(numeric)
    if any(value<=0 for value in numeric[:4]):last_nonpositive=index
   if last_nonpositive is None:return None
   suffix_start=last_nonpositive+1;suffix_rows=rows[suffix_start:];suffix_dates=dates[suffix_start:]
   if len(suffix_rows)<2:return None
   for open_,high,low,close,volume in parsed[suffix_start:]:
    if (min(open_,high,low,close)<=0 or volume<0
        or not low<=min(open_,close)<=max(open_,close)<=high):
     return None
   # The unchanged census receives the same indexed original formula rows;
   # only its structural window starts after the final finite nonpositive OHLC.
   suffix_summary,_=census({**answer,'rows':suffix_rows})
   anchor=suffix_summary.get('main_anchor_date')
   positions=[index for index,day in enumerate(dates) if day==anchor]
   if (suffix_summary.get('symbol')!=symbol or suffix_summary.get('history_bars')!=len(suffix_rows)
       or suffix_summary.get('history_first')!=suffix_dates[0] or suffix_summary.get('history_last')!=asof
       or str(suffix_summary.get('stage','UNKNOWN')).startswith('UNKNOWN')
       or type(anchor)is not int or len(positions)!=1):
    return None
   anchor_index=positions[0]
   if (anchor<=dates[last_nonpositive] or anchor_index-1<suffix_start
       or anchor_index>=len(rows)-1):
    return None
   # A later unknown breakout can hide a newer original key. It is safe only
   # when the original census's independent bullish volume key is provable.
   for index in range(anchor_index+1,len(rows)-1):
    if breakout[dates[index]]!='UNKNOWN':continue
    previous_volume=parsed[index-1][4]
    open_,close,volume=parsed[index][0],parsed[index][3],parsed[index][4]
    if not (previous_volume>0 and close>open_ and volume>=2*previous_volume):
     return None
   return suffix_summary
  suffix_summary=verified_clean_suffix()
  if suffix_summary is not None:
   # Change only the census stage and its selected original key anchor.
   summary={**summary,'stage':suffix_summary['stage'],'main_anchor_date':suffix_summary['main_anchor_date']}
 stage=summary.get('stage','UNKNOWN');known=not stage.startswith('UNKNOWN')
 baseline=dict(original={'YES':'TRUE','NO':'FALSE','UNKNOWN':'UNKNOWN'}[signals['membership']],nav_pullback='UNKNOWN' if not known else 'TRUE' if stage in {'D28_RECOVERY_BELOW_KEY_HIGH','PULLBACK_SUPPORT_OBSERVATION_NOT_CONFIRMED'} else 'FALSE',nav_breakout='UNKNOWN' if not known else 'TRUE' if stage in {'D28_BREAKOUT','ABOVE_KEY_CONTINUATION_DISTANCE_DISCLOSED'} else 'FALSE')
 return dict(original_breakout_by_date=breakout,baseline_memberships=baseline,old_main_anchor_date=summary.get('main_anchor_date'),qualification_status=qualification['status'],raw_g4_reference=context.g4_reference(symbol,asof,qualification))

def label_index_bindings(root,target):
 """Bind the indexed results and the exact proof for a republished dated view."""
 if not root.is_absolute() or root.is_symlink() or root.resolve(strict=True)!=root:raise ValueError('DAILY_LABEL_SOURCE_ROOT_INVALID')
 index=json.loads((root/'index.json').read_bytes());results={};bindings={};retained={}
 for day,sync in sorted(index.get('history_sync',{}).items()):
  if int(day)>target:continue
  refs=sync.get('stock_results',{});proof_ref=sync.get('current_view_validation');origins={}
  if refs and proof_ref:
   proof=json.loads(checked(proof_ref).read_bytes());identity=proof.get('source_identity',{})
   if (proof.get('schema')!='CURRENT_COMPLETED_HISTORY_VIEW_V1' or proof.get('status')!='VERIFIED_REUSED_NO_COMPUTE'
       or proof.get('numeric_manifest')!=sync.get('numeric_manifest') or str(identity.get('asof'))!=day
       or identity.get('generation')!=sync['source_generation'] or identity.get('input_sha256')!=sync['input_sha256']
       or any(proof.get(k)!=v for k,v in FLAGS.items())):
    raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_VIEW_PROOF_CONFLICT')
   origins=proof.get('retained_results',{})
   if not isinstance(origins,dict) or set(origins)!=set(refs) or any(not isinstance(origins[symbol],dict) or origins[symbol].get('result')!=ref for symbol,ref in refs.items()):
    raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_VIEW_RETAINED_RESULTS_CONFLICT')
  for symbol,ref in refs.items():
   results[symbol]=ref
   bindings[symbol]=(int(day),sync['source_generation'],sync['input_sha256'],sync.get('contract'))
   if symbol in origins:retained[symbol]=origins[symbol]
   else:retained.pop(symbol,None)
 return results,bindings,retained


def accepted_label_cache(context,symbol,rule_sha,cache,*,checkpoint_input=None,lineage_out=None):
 """Restore the original completed labels by their saved result/cache SHA."""
 if lineage_out is not None:lineage_out.clear()
 ref=getattr(context,'label_results',{}).get(symbol)
 if not ref:return cache
 result=json.loads(checked(ref).read_text())
 if result.get('status')!='COMPLETE_DESCRIPTIVE_NONPIT' or result.get('symbol')!=symbol or result.get('historical_PIT') is not False or any(result.get(k)!=v for k,v in FLAGS.items()):raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_RESULT_INVALID')
 cache_ref=result['history_cache'];dependencies={}
 previous=history_checkpoint.load_checkpoint_ref(cache_ref,dependencies=dependencies)
 if previous.get('rule_sha256')!=rule_sha or previous.get('rules_signature')!=digest(context.config):raise ValueError('DAILY_ACCEPTED_LABEL_RULE_IDENTITY_CONFLICT')
 identity=previous['source_identity'];asof=int(identity['asof']);coverage=previous['coverage'];count=len(previous['evaluations'])
 binding=getattr(context,'label_bindings',{}).get(symbol)
 retained=getattr(context,'label_retained',{}).get(symbol)
 binding_matches=(binding is None or (asof==binding[0] and result.get('contract')==binding[3]
     and (retained is not None or (identity.get('generation'),identity.get('input_sha256'))==binding[1:3])))
 if retained is not None and (retained.get('result')!=ref or retained.get('original_cache')!=cache_ref or retained.get('original_source_identity')!=identity):
  raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_VIEW_ORIGIN_CONFLICT')
 if (asof>context.target or coverage.get('requested_end')!=asof or identity.get('historical_PIT') is not False
     or coverage.get('historical_PIT') is not False or coverage.get('known_full_history') is not True or coverage.get('missing')!=[]
     or coverage.get('evaluated_dates')!=sorted(map(int,previous['evaluations'])) or coverage.get('evaluated_count')!=count
     or result.get('evaluated_dates')!=count or result.get('available_dates')!=count or result.get('remaining_dates')!=[]
     or not binding_matches):
  raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_DATE_OR_COVERAGE_CONFLICT')
 restored=count>len(cache['evaluations'])
 same_checkpoint=(isinstance(checkpoint_input,dict) and isinstance(checkpoint_input.get('base_ref'),dict)
                  and checkpoint_input['base_ref'].get('sha256')==cache_ref.get('sha256') and cache==previous)
 if lineage_out is not None and (restored or same_checkpoint):
  lineage_out.update(
   label_result_ref={key:ref[key] for key in ('path','sha256')},
   result_contract=result.get('contract'),
   history_checkpoint_ref=dict(cache_ref),
   historical_asof=asof,
   source_identity=dict(identity),
   rule_identity=dict(rule_sha256=previous['rule_sha256'],rules_signature=previous['rules_signature']),
   group_event_dates={group:sorted(date for date,row in previous['evaluations'].items()
                                  if isinstance(row,dict) and isinstance(row.get('groups'),dict)
                                  and row['groups'].get(group)=='TRUE') for group in GROUPS},
  )
 if not restored:return cache
 if checkpoint_input is not None:checkpoint_input.update(base_ref=cache_ref,base_dependencies=dependencies,retain_base=False)
 return previous


def contributing_label_lineage(candidate,initial_evaluations,final_evaluations,*,target):
 """Bind accepted provenance only to historical TRUE events retained in the final cache."""
 if not candidate:return {}
 group_event_dates={}
 for group,dates in candidate['group_event_dates'].items():
  retained=[]
  for date in dates:
   if int(date)>=int(target):continue
   first=initial_evaluations.get(date,{})
   final=final_evaluations.get(date,{})
   if (isinstance(first,dict) and isinstance(final,dict)
       and first.get('groups',{}).get(group)=='TRUE' and final.get('groups',{}).get(group)=='TRUE'):
    retained.append(iso(int(date)))
  if retained:group_event_dates[group]=retained
 if not group_event_dates:return {}
 return {key:value for key,value in candidate.items() if key!='group_event_dates'} | {'group_event_dates':group_event_dates}


def save_history_checkpoint(path,cache,checkpoint_input,*,observe=None):
 """Commit the delta selected by compute_stock after the caller's checks."""
 return history_checkpoint.write_checkpoint(path,cache,observe=observe,**checkpoint_input)


def daily_checkpoint_payload(row):
 """Keep accepted-label lineage and availability metadata outside numeric row bytes."""
 return {key:value for key,value in row.items()
         if key not in ('_daily_accepted_label_lineage','_daily_accepted_label_lineage_status')}


def validate_daily_label_lineage(lineage,target):
 """Check the compact per-stock provenance before publishing its numeric row."""
 required={'label_result_ref','result_contract','history_checkpoint_ref','historical_asof',
           'source_identity','rule_identity','group_event_dates'}
 if not isinstance(lineage,dict) or not required<=set(lineage):
  raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_INVALID')
 def valid_ref(ref):
  return (isinstance(ref,dict) and isinstance(ref.get('path'),str) and Path(ref['path']).is_absolute()
          and isinstance(ref.get('sha256'),str) and len(ref['sha256'])==64
          and all(char in '0123456789abcdef' for char in ref['sha256']))
 if not valid_ref(lineage['label_result_ref']) or not valid_ref(lineage['history_checkpoint_ref']) or not valid_ref(lineage['result_contract']):
  raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_REFERENCE_INVALID')
 identity=lineage['source_identity'];rule=lineage['rule_identity'];events=lineage['group_event_dates']
 try:asof=int(lineage['historical_asof']);identity_asof=int(identity['asof'])
 except (KeyError,TypeError,ValueError) as error:
  from ops.research_daily_capacity import propagate_capacity_error
  propagate_capacity_error(error)
  raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_IDENTITY_INVALID') from error
 if (identity_asof!=asof or identity.get('historical_PIT') is not False
     or not isinstance(rule,dict) or not isinstance(rule.get('rule_sha256'),str)
     or not isinstance(rule.get('rules_signature'),str) or not isinstance(events,dict) or not events):
  raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_IDENTITY_INVALID')
 retained_target=int(str(target).replace('-',''))
 for group,dates in events.items():
  if group not in GROUPS or not isinstance(dates,list) or not dates:
   raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_EVENTS_INVALID')
  try:normalized=[datetime.strptime(str(day),'%Y-%m-%d').strftime('%Y-%m-%d') for day in dates]
  except ValueError as error:
   from ops.research_daily_capacity import propagate_capacity_error
   propagate_capacity_error(error)
   raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_EVENTS_INVALID') from error
  if (normalized!=dates or normalized!=sorted(set(normalized))
      or any(int(day.replace('-',''))>=retained_target for day in normalized)):
   raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_EVENTS_INVALID')
 return lineage


def store_daily_label_lineage(parts,symbol,target,generation,input_sha256,row_content_sha256,lineage):
 """Pin one accepted-label lineage sidecar to a numeric stock-row checkpoint."""
 pointer=Path(parts)/'accepted_label_lineage'/(symbol+'.json')
 payload_ref=None
 if lineage:
  validate_daily_label_lineage(lineage,target)
  payload=dict(schema_version=LABEL_LINEAGE_SCHEMA,symbol=symbol,data_date=str(target),
               source_generation=generation,input_sha256=input_sha256,
               row_content_sha256=row_content_sha256,lineage=lineage,**FLAGS)
  payload_path=pointer.parent/'objects'/symbol/(digest(payload)+'.json')
  payload_ref=save(payload_path,payload,immutable=True)
  status='AVAILABLE'
 else:status='NO_ACCEPTED_LABEL_LINEAGE'
 binding=dict(schema_version=LABEL_LINEAGE_BINDING_SCHEMA,symbol=symbol,data_date=str(target),
              source_generation=generation,input_sha256=input_sha256,
              row_content_sha256=row_content_sha256,status=status,lineage_ref=payload_ref,**FLAGS)
 return save(pointer,binding)


def save_daily_stock_checkpoint(parts,path,row,*,generation,input_sha256,compress_row=True):
 """Persist lineage binding first, then the unchanged numeric checkpoint row."""
 payload=daily_checkpoint_payload(row)
 row_content_sha256=digest(payload)
 store_daily_label_lineage(parts,row['symbol'],row['data_date'],generation,input_sha256,
                           row_content_sha256,row.get('_daily_accepted_label_lineage'))
 return save(path,payload,immutable=True,compress_row=compress_row)


def load_daily_label_lineage(parts,symbol,target,generation,input_sha256,row_content_sha256):
 """Restore only the sidecar bound to this exact numeric row and run identity."""
 pointer=Path(parts)/'accepted_label_lineage'/(symbol+'.json')
 if not pointer.exists() and not pointer.is_symlink():return None,'LEGACY_LINEAGE_UNAVAILABLE'
 if pointer.is_symlink() or not pointer.is_file():raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_BINDING_INVALID')
 pointer_ref=reference(pointer);binding=json.loads(checked(pointer_ref).read_text())
 if (binding.get('schema_version')!=LABEL_LINEAGE_BINDING_SCHEMA or binding.get('symbol')!=symbol
     or binding.get('data_date')!=str(target) or binding.get('source_generation')!=generation
     or binding.get('input_sha256')!=input_sha256 or binding.get('row_content_sha256')!=row_content_sha256
     or any(binding.get(key)!=value for key,value in FLAGS.items())):
  raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_BINDING_CONFLICT')
 if binding.get('status')=='NO_ACCEPTED_LABEL_LINEAGE' and binding.get('lineage_ref') is None:return None,'VERIFIED_NONE'
 if binding.get('status')!='AVAILABLE':raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_STATUS_INVALID')
 ref=binding.get('lineage_ref')
 if not isinstance(ref,dict):raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_REFERENCE_INVALID')
 payload=json.loads(checked(ref).read_text())
 if (Path(ref['path']).name!=digest(payload)+'.json' or payload.get('schema_version')!=LABEL_LINEAGE_SCHEMA
     or payload.get('symbol')!=symbol or payload.get('data_date')!=str(target)
     or payload.get('source_generation')!=generation or payload.get('input_sha256')!=input_sha256
     or payload.get('row_content_sha256')!=row_content_sha256
     or any(payload.get(key)!=value for key,value in FLAGS.items())):
  raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_PAYLOAD_CONFLICT')
 return validate_daily_label_lineage(payload.get('lineage'),target),'VERIFIED_AVAILABLE'


def cached_daily_statistics(context,symbol,bars,calendar,groups,store):
 """Reuse the accepted durable owner without changing event or return rules."""
 from domains.research_daily_statistics import build_daily_event_statistics
 from domains.research_event_case_cache import EventCaseCache
 closes=[dict(date=iso(b['trade_date']),close=float(b['close']) if b['close'] is not None else None) for b in bars]
 dates=[iso(d) for d in calendar];asof=iso(context.target)
 # Original validation, provenance and price-distribution fields; no historical
 # return is evaluated for an empty event set.
 result=build_daily_event_statistics(close_rows=closes,market_calendar=dates,asof=asof,event_groups=[{**g,'event_dates':[]} for g in groups])
 basis=context.identity.get('basis')
 if not isinstance(basis,dict) or not context.reader_ref:raise ValueError('DAILY_CACHE_SEMANTIC_IDENTITY_UNBOUND')
 identity=dict(symbol=symbol,market=symbol[-2:],basis={k:v for k,v in basis.items() if k!='asof_date'},source_authority=dict(reader=getattr(context,'cache_reader_ref',context.reader_ref)),rule_sha256=groups[0]['rule_sha256'],formula_sha256=context.config['formula']['sha256'])
 event_groups=[sorted(d for d in group['event_dates'] if d<=asof) for group in groups]
 prepared=EventCaseCache.prepare(close_rows=closes,calendar=dates,asof=asof,
                                  event_dates={d for events in event_groups for d in events})
 all_groups={};counters=[]
 with event_case_cache_lock(context):
  cache=EventCaseCache(store)
  try:
   values=[cache.build_prepared(identity=identity,event_dates=events,prepared=prepared)
           for events in event_groups]
  finally:cache.close()
 for original,summary,events,value in zip(groups,result['groups'],event_groups,values):
  all_groups[original['group_id']]=value['horizons'];counters.append(dict(group=original['group_id'],**value['cache']))
  summary.update(status='AVAILABLE' if events else 'EMPTY_EVENT_SET',eligible_event_count=len(events))
  for h,horizon in value['horizons'].items():
   # Keep the established numerical contract byte-for-value; the complete
   # cases/conditional view is saved separately for the existing API.
   summary['horizons'][h]={k:v for k,v in horizon.items() if k not in ('conditional','cases')}
   summary['horizons'][h]['cases']=[{k:c[k] for k in ('event_date','target_date','status','detail_status','return_pct')} for c in horizon['cases'][:20]]
 return result,all_groups,counters


@contextmanager
def event_case_cache_lock(context):
 lock=getattr(context,'_event_case_cache_lock',None)
 if lock is None:
  yield
  return
 if not getattr(context,'_timing_enabled',False):
  with lock:yield
  return
 started=time.perf_counter();lock.acquire();acquired=time.perf_counter()
 context._timing['event_cache_lock_wait_seconds']+=acquired-started
 try:
  yield
 finally:
  context._timing['event_cache_lock_hold_seconds']+=time.perf_counter()-acquired
  lock.release()


def compute_stock(context,symbol,*,evaluate=None,history_dates=(),chart_capture=None,reuse_history_prefix=False,checkpoint_input=None):
 from domains.research_daily_product import evaluate_daily_product
 from domains.research_daily_statistics import build_daily_event_statistics
 history_dates=tuple(history_dates)
 evaluate=evaluate or evaluate_daily_product;bars,name=context.read(symbol);q=context.qualify(symbol);target=context.target;calendar=context.calendars[symbol[-2:]];rule_sha=sha(Path(__file__).resolve().parents[1]/'domains/research_daily_product.py')
 if q['status']=='CURRENT_PRODUCER_ACCEPTED_FOR_REQUESTED_RESEARCH' and (not bars or bars[-1]['trade_date']!=target or str(bars[0]['trade_date'])!=q['history_start_date']):q=dict(status='UNKNOWN',reason='ADMITTED_PREFIX_START_OR_TARGET_MISMATCH')
 captured=[]
 current_inputs=source_inputs(context,symbol,bars,target,q,**({'retain':captured.append} if chart_capture is not None or (reuse_history_prefix and history_dates) else {})) if bars and q['status']=='CURRENT_PRODUCER_ACCEPTED_FOR_REQUESTED_RESEARCH' else dict(original_breakout_by_date={},baseline_memberships={},old_main_anchor_date=None,qualification_status=q['status'],raw_g4_reference=None)
 current=evaluate(symbol=symbol,asof=target,fullprefix=bars,exchange_calendar=calendar,**current_inputs)
 cachefile=context.root/'history'/rule_sha/symbol/'checkpoint.json'
 dependencies={}
 local_ref,cache=history_checkpoint.read_checkpoint_state(cachefile,asof=target,dependencies=dependencies)
 base_ref=local_ref
 seed_root=getattr(context,'history_checkpoint_seed_root',None)
 if cache is None and seed_root is not None:
  dependencies={}
  base_ref,cache=history_checkpoint.read_checkpoint_state(Path(seed_root)/cachefile.relative_to(context.root),asof=target,dependencies=dependencies)
 if cache is None:cache=dict(rule_sha256=rule_sha,evaluations={},price_prefix_dates=[])
 inputs={'base_ref':base_ref,'base_dependencies':dependencies,'expected_ref':local_ref,'retain_base':bool(base_ref and Path(base_ref['path']).name=='checkpoint.json')}
 accepted_lineage_candidate={}
 cache=accepted_label_cache(context,symbol,rule_sha,cache,checkpoint_input=inputs,lineage_out=accepted_lineage_candidate)
 initial_evaluations=cache['evaluations']
 base_cache=cache;rules_signature=digest(context.config)
 if cache.get('rule_sha256')!=rule_sha:raise history_checkpoint.HistoryCheckpointError('DAILY_HISTORY_CACHE_RULE_IDENTITY_CONFLICT')
 if cache.get('rules_signature',rules_signature)!=rules_signature or q['status']!='CURRENT_PRODUCER_ACCEPTED_FOR_REQUESTED_RESEARCH':
  cache=dict(rule_sha256=rule_sha,evaluations={},invalidated_previous_source=True);accepted_lineage_candidate.clear();initial_evaluations={}
 else:cache={**cache,'evaluations':dict(cache['evaluations'])}
 cache['rules_signature']=rules_signature
 old_end=max(map(int,cache['evaluations']),default=0);old_prefix=[b for b in bars if b['trade_date']<=old_end]
 if cache.get('prefix_sha256') and digest(old_prefix)!=cache['prefix_sha256']:
  cache=dict(rule_sha256=rule_sha,evaluations={},invalidated_previous_source=True);accepted_lineage_candidate.clear();initial_evaluations={}
 if checkpoint_input is not None:
  if (cache.get('invalidated_previous_source') and not cache['evaluations']) or base_cache.get('rules_signature')!=cache.get('rules_signature'):
   inputs['base_ref']=None
  inputs['base_cache']=base_cache if inputs['base_ref'] is not None else None
  checkpoint_input.update(inputs)
 cache['evaluations'][str(target)]=dict(groups={g:current['groups'][g]['status'] for g in GROUPS},source_identity=context.identity,qualification=q,exact_full_conditions=True)
 # Explicit reuse is opt-in. Census/G4/qualification still use each cutoff;
 # only proven causal formula fields may come from the exact same full start.
 prefix_reuse=None
 if reuse_history_prefix and history_dates and q['status']=='CURRENT_PRODUCER_ACCEPTED_FOR_REQUESTED_RESEARCH':
  from types import MappingProxyType
  if not captured:raise ValueError('CANNOT_CONFIRM_PREFIX_FULL_RESULT_MISSING')
  result=captured[0];fields=('B1','B2','B3','突破','突破接十字星','零上二金','零下二金','一级买点','二级买点');dates=tuple(b['trade_date'] for b in bars)
  if (result.get('mode')!='prefix' or result.get('formula_sha256')!=context.config['formula']['sha256'] or result.get('field_count')!=51 or result.get('drawing_count')!=22
      or tuple(r['trade_date'] for r in result['rows'])!=dates):raise ValueError('CANNOT_CONFIRM_PREFIX_FULL_RESULT_IDENTITY')
  chain=hashlib.sha256(b'[');prefix_hashes={}
  for index,bar in enumerate(bars):
   if index:chain.update(b',')
   chain.update(canonical(bar));point=chain.copy();point.update(b']');prefix_hashes[bar['trade_date']]=point.hexdigest()
  frozen_rows=tuple(MappingProxyType(dict(trade_date=r['trade_date'],ohlcv=MappingProxyType(dict(r['ohlcv'])),values=MappingProxyType({field:r['values'][field] for field in fields}))) for r in result['rows'])
  prefix_reuse=MappingProxyType(dict(symbol=symbol,generation=context.generation,identity=digest(context.identity),config=digest(context.config),config_ref=digest(context.config_ref),qualification=digest(q),target=context.target,fields=fields,dates=dates,prefix_sha256=MappingProxyType(prefix_hashes),rows=frozen_rows))
 for day in history_dates:
  day=int(day)
  if day>=target or str(day) in cache['evaluations']:continue
  prefix=[b for b in bars if b['trade_date']<=day]
  if not prefix or prefix[-1]['trade_date']!=day:continue
  inputs=source_inputs(context,symbol,prefix,day,q,**({'prefix_reuse':prefix_reuse} if prefix_reuse is not None else {})) if q['status']=='CURRENT_PRODUCER_ACCEPTED_FOR_REQUESTED_RESEARCH' else dict(original_breakout_by_date={},baseline_memberships={},old_main_anchor_date=None,qualification_status=q['status'],raw_g4_reference=None)
  earlier=evaluate(symbol=symbol,asof=day,fullprefix=prefix,exchange_calendar=calendar,**inputs)
  cache['evaluations'][str(day)]=dict(groups={g:earlier['groups'][g]['status'] for g in GROUPS},source_identity=context.identity,qualification=q,exact_full_conditions=True,historical_PIT=False,historical_qualification_basis='CURRENT_GENERATION_FULL_PREFIX_NOT_HISTORICAL_ASOF_CERTIFICATION')
 evaluated=sorted(map(int,cache['evaluations']));expected=[b['trade_date'] for b in bars];complete=set(expected)<=set(evaluated)
 cache['prefix_sha256']=digest(bars);cache['source_identity']=context.identity;cache['coverage']=dict(requested_start=bars[0]['trade_date'] if bars else None,requested_end=target,evaluated_dates=evaluated,evaluated_count=len(evaluated),available_prefix_dates=len(expected),known_full_history=complete,historical_PIT=False,maximum_claim='DIRECTION_ONLY',historical_qualification_basis='CURRENT_GENERATION_FULL_PREFIX_NOT_HISTORICAL_ASOF_CERTIFICATION',unknown_by_group={g:sum(r['groups'][g]=='UNKNOWN' for r in cache['evaluations'].values()) for g in GROUPS},missing=[] if complete else ['HISTORICAL_FULL_CONDITION_BOOTSTRAP'])
 identity=dict(generation=context.generation,input=context.identity['input_sha256'],formula=context.config['formula']['sha256'],rule_sha256=rule_sha,asof=iso(target),market=symbol[-2:],basis='QFQ_ASOF',pit_status='NONPIT')
 accepted_label_lineage=contributing_label_lineage(accepted_lineage_candidate,initial_evaluations,cache['evaluations'],target=target)
 groups=[dict(group_id=g,event_dates=[iso(int(d)) for d,r in sorted(cache['evaluations'].items()) if r['groups'][g]=='TRUE'],rule_sha256=rule_sha,source_identity=identity) for g in GROUPS]
 store=os.environ.get('V4_RESEARCH_EVENT_CASE_CACHE');cached_groups=None;reuse=None
 if store:
  if not Path(store).is_absolute() or not Path(store).is_file():raise ValueError('EXISTING_DAILY_EVENT_CACHE_REQUIRED')
  statistics,cached_groups,reuse=cached_daily_statistics(context,symbol,bars,calendar,groups,Path(store))
 else:statistics=build_daily_event_statistics(close_rows=[dict(date=iso(b['trade_date']),close=float(b['close']) if b['close'] is not None else None) for b in bars],market_calendar=[iso(d) for d in calendar],asof=iso(target),event_groups=groups)
 row=dict(symbol=symbol,display_name=name,data_date=str(target),groups='|'.join(g for g in GROUPS if current['groups'][g]['status']=='TRUE'),pending_groups='|'.join(g for g in GROUPS if current['groups'][g]['status']=='UNKNOWN'),latest_new_anchor=str(next((current['groups'][g].get('anchor_date') for g in GROUPS if current['groups'][g].get('anchor_date')), '') or ''),reasons='|'.join(sorted({s for g in GROUPS for s in current['groups'][g].get('reasons',[])})),risk_clear=current.get('risk',{}).get('status','UNKNOWN'),evaluation=current,statistics=statistics,historical_coverage=cache['coverage'],qualification=q)
 if accepted_label_lineage:row['_daily_accepted_label_lineage']=accepted_label_lineage
 if cached_groups is not None:row['_daily_cached_groups']=cached_groups;row['_daily_cache_reuse']=reuse
 if chart_capture is not None and row['groups'] and captured:chart_capture(symbol,bars,captured[0])
 return row,cache,cachefile

from ops.research_storage_pair import paired_request


@paired_request
def materialize_daily_product(*,data_root,target,formula_result=None,symbols=None,history_dates=(),evaluate=None,output_root=None,original_charts=True,chart_png_renderer=None):
 """Called once from original run_a; no historical loop in normal daily mode."""
 context=SourceContext(data_root,target)
 if context.d30_projection and (symbols is None or tuple(symbols)!=(context.d30_projection.symbol,) or formula_result):
  raise ValueError('D30_SELECTOR_TYPED_SCOPE_REQUIRES_EXPLICIT_SINGLE_STOCK')
 if output_root is not None:context.root=Path(output_root).resolve()
 root=context.root;context.unchanged()
 index_start=(root/'index.json').read_bytes() if (root/'index.json').is_file() else None
 if formula_result and (str(context.panel)!=str(formula_result['selector']) or formula_result['selector_sha256']!=context.receipt['candidate_sha256']['selector']):raise ValueError('DAILY_FORMULA_COMPLETION_IDENTITY_CONFLICT')
 selected=sorted(symbols if symbols is not None else context.scope)
 if not set(selected)<=set(context.scope):raise ValueError('DAILY_PROJECTION_OUTSIDE_PROCESSED_UNIVERSE')
 rows=[];row_refs={};runkey=digest(dict(identity=context.identity,config=context.config_ref,symbols=selected,history_dates=list(history_dates)));parts=root/'checkpoints'/str(target)/runkey
 chart_gaps={}
 def capture(symbol,bars,result):
  try:
   from ops.render_original_formula_projection import retain_owner_result
   retain_owner_result(context,parts,symbol,bars,result)
  except Exception as error:
   from ops.research_daily_capacity import propagate_capacity_error
   propagate_capacity_error(error)
   chart_gaps[symbol]='RETAINED_RESULT_UNAVAILABLE:'+str(error)
 if symbols is None and not history_dates and evaluate is None:
  from ops.research_daily_product_parallel import prefill_missing
  chart_gaps.update(prefill_missing(context,parts,selected,original_charts=original_charts)['chart_gaps'])
 completed_rows=None
 if symbols is None and not history_dates and evaluate is None:
  completed_rows=read_complete_daily_rows(parts,selected,target)
 for i,symbol in enumerate(selected):
  checkpoint=parts/(symbol+'.json')
  if completed_rows is not None:
   row,row_ref=completed_rows[i]
  elif checkpoint.is_file():row=json.loads(checkpoint.read_text());row_ref=reference(checkpoint)
  else:
   try:
    checkpoint_input={}
    row,cache,path=compute_stock(context,symbol,evaluate=evaluate,history_dates=history_dates,checkpoint_input=checkpoint_input,**({'chart_capture':capture} if original_charts else {}))
    context.unchanged();save_history_checkpoint(path,cache,checkpoint_input)
   except (ValueError,KeyError,TypeError,OSError) as error:
    from ops.research_daily_capacity import propagate_capacity_error
    propagate_capacity_error(error)
    if isinstance(error,history_checkpoint.HistoryCheckpointError):raise
    row=dict(symbol=symbol,display_name=None,data_date=str(target),groups='',pending_groups='|'.join(GROUPS),latest_new_anchor='',reasons='SOURCE_ISOLATED:'+str(error),risk_clear='UNKNOWN',evaluation={'groups':{g:{'status':'UNKNOWN','reasons':['SOURCE_ISOLATED:'+str(error)]} for g in GROUPS}},statistics=None,historical_coverage={'known_full_history':False,'evaluated_count':0,'missing':['SOURCE_ISOLATED']},qualification={'status':'UNKNOWN','reason':str(error)})
   row.update(FLAGS)
   row_ref=save_daily_stock_checkpoint(parts,checkpoint,row,generation=context.generation,
                                       input_sha256=context.identity['input_sha256'],compress_row=True)
  inline_lineage=row.get('_daily_accepted_label_lineage')
  row_content_sha256=digest(daily_checkpoint_payload(row))
  accepted_lineage,lineage_status=load_daily_label_lineage(parts,symbol,target,context.generation,
                                                           context.identity['input_sha256'],row_content_sha256)
  if lineage_status=='LEGACY_LINEAGE_UNAVAILABLE' and inline_lineage:
   accepted_lineage=validate_daily_label_lineage(inline_lineage,target)
   lineage_status='LEGACY_INLINE_AVAILABLE'
  elif inline_lineage and (lineage_status!='VERIFIED_AVAILABLE' or inline_lineage!=accepted_lineage):
   raise history_checkpoint.HistoryCheckpointError('DAILY_ACCEPTED_LABEL_LINEAGE_ROW_CONFLICT')
  row.pop('_daily_accepted_label_lineage',None)
  if accepted_lineage:row['_daily_accepted_label_lineage']=accepted_lineage
  row['_daily_accepted_label_lineage_status']=lineage_status
  rows.append(row);row_refs[symbol]=row_ref
  if completed_rows is None or (i+1)%64==0 or i+1==len(selected):
   save(parts/'progress.json',dict(completed=i+1,total=len(selected),target_date=target,generation=context.generation,**FLAGS))
 completed_rows=None
 context.unchanged();counts={g:dict(Counter(r['evaluation']['groups'][g]['status'] for r in rows)) for g in GROUPS};candidates=[r for r in rows if r['groups']];unknown=sum(bool(r['pending_groups']) for r in rows)
 exclusions=current_universe_exclusion_summary(context.current_universe_exclusions)
 product=dict(schema_version=SCHEMA,status='PARTIAL_WITH_ROWS' if unknown else 'READY',data_date=str(target),observation_date=None,source_generation=context.generation,source_identity=context.identity,source_config=context.config_ref,processed_universe=selected,processed_count=len(rows),source_universe_count=len(context.scope),original_target_universe_count=len(context.source_scope),current_universe_exclusions=exclusions,sample_only=symbols is not None,unique_count=len(candidates),group_counts={g:counts[g].get('TRUE',0) for g in GROUPS},three_value_counts=counts,unknown_count=unknown,rows=[{k:v for k,v in row.items() if k in ('symbol','display_name','data_date','groups','pending_groups','latest_new_anchor','reasons','risk_clear')} for row in candidates],row_refs=row_refs,history_status='PARTIAL_NEEDS_BOOTSTRAP',history_bootstrap_in_daily_path=False,**FLAGS)
 content_sha=digest(product);version=root/'versions'/str(target)/context.generation/content_sha;artifact=save(version/'product.json',product,immutable=True);manifest=dict(schema_version='v4.a_share.daily_product_manifest.v1',data_date=str(target),source_generation=context.generation,input_sha256=context.identity['input_sha256'],snapshot=context.snapshot_ref,artifact=artifact,processed_count=len(rows),source_universe_count=len(context.scope),original_target_universe_count=len(context.source_scope),current_universe_exclusions=exclusions,counts=counts,status=product['status'],sample_only=symbols is not None,history_status=product['history_status'],**FLAGS);manifest_ref=save(version/'manifest.json',manifest,immutable=True)
 chart_descriptor=None
 if original_charts:
  try:
   from ops.render_original_formula_projection import finalize_owner_charts
   chart_descriptor=finalize_owner_charts(context,parts,product,manifest_ref,artifact,gaps=chart_gaps,png_renderer=chart_png_renderer)
  except Exception as error:
   from ops.research_daily_capacity import propagate_capacity_error
   propagate_capacity_error(error)
   chart_descriptor=dict(status='CANNOT_CONFIRM',numeric_manifest=manifest_ref,reason='CHART_FINALIZATION_FAILED:'+str(error))
 try:context.unchanged()
 except Exception as error:
  from ops.research_daily_capacity import propagate_capacity_error
  propagate_capacity_error(error)
  save(parts/'publication_error.json',dict(status='CANNOT_CONFIRM',reason='SOURCE_CHANGED_BEFORE_PUBLICATION:'+str(error),manifest=manifest_ref,artifact=artifact,original_charts=chart_descriptor,**FLAGS))
  raise
 if symbols is None:
  if ((root/'index.json').read_bytes() if (root/'index.json').is_file() else None)!=index_start:raise ValueError('DAILY_PUBLICATION_INDEX_CAS_MOVED')
  indexfile=root/'index.json';index=json.loads(indexfile.read_text()) if indexfile.is_file() else dict(schema_version='v4.a_share.daily_product_index.v1',dates={})
  index['dates'][str(target)]=manifest_ref;index['latest_date']=max(index['dates']);index['latest']=index['dates'][index['latest_date']]
  if chart_descriptor is not None:index.setdefault('original_charts',{})[str(target)]=chart_descriptor
  if os.environ.get('V4_RESEARCH_EVENT_CASE_CACHE'):
   items={};lineage_status_by_symbol={}
   for row in candidates:
    if row.get('_daily_cached_groups') is None:continue
    shard=dict(schema_version='v4.a_share.event_cases.v1',symbol=row['symbol'],data_date=str(target),numeric_manifest=manifest_ref,source_generation=context.generation,input_sha256=context.identity['input_sha256'],statistics_sha256=digest(row['statistics']),projection=(json.loads(checked(chart_descriptor['manifest']).read_text()).get('samples',{}).get(row['symbol'],{}).get('projection') if chart_descriptor and chart_descriptor.get('manifest') else None),groups=row['_daily_cached_groups'],cache_reuse=row['_daily_cache_reuse'],**FLAGS)
    lineaged=bool(row.get('_daily_accepted_label_lineage'))
    lineage_status_by_symbol[row['symbol']]=row.get('_daily_accepted_label_lineage_status','LEGACY_LINEAGE_UNAVAILABLE')
    if lineaged:shard['accepted_label_lineage']=row['_daily_accepted_label_lineage']
    shard_path=(version/'event_cases'/digest(shard)/(row['symbol']+'.json') if lineaged
                else version/'event_cases'/(row['symbol']+'.json'))
    items[row['symbol']]=save(shard_path,shard,immutable=True)
   cases_index=dict(schema_version='v4.a_share.event_cases_index.v1',data_date=str(target),numeric_manifest=manifest_ref,source_generation=context.generation,input_sha256=context.identity['input_sha256'],items=items,accepted_label_lineage_status_by_symbol=lineage_status_by_symbol,**FLAGS)
   lineaged=any(row.get('_daily_accepted_label_lineage') for row in candidates)
   legacy_index_path=version/'event_cases_index.json'
   cases_index_bytes=canonical(cases_index)+b'\n'
   legacy_index_matches=legacy_index_path.is_file() and legacy_index_path.read_bytes()==cases_index_bytes
   cases_index_path=(version/'event_cases_index'/(digest(cases_index)+'.json')
                     if lineaged or (legacy_index_path.exists() and not legacy_index_matches)
                     else legacy_index_path)
   index.setdefault('event_cases',{})[str(target)]=save(cases_index_path,cases_index,immutable=True)
  # Restore the original score/action projection at the real completion owner.
  # Numeric completion remains valid when one source is unknown; consumers
  # receive the explicit descriptor/gap rather than an older day's score.
  try:
   from ops.materialize_workbench_score_action import materialize as materialize_score_action
   score_action=materialize_score_action(context,product,manifest_ref)
  except Exception as error:
   from ops.research_daily_capacity import propagate_capacity_error
   propagate_capacity_error(error)
   score_action=dict(status='CANNOT_CONFIRM',reason='SCORE_MATERIALIZATION_FAILED:'+str(error),numeric_manifest=manifest_ref,**FLAGS)
  index.setdefault('score_action',{})[str(target)]=score_action
  # The numeric owner already holds A_LONG. Materialize only model-only missing
  # views, then attach their independent module without reacquiring that lock.
  v192_assets=None
  try:
   from ops.complete_workbench_v192_assets import at_numeric_completion,attach
   v192_assets=at_numeric_completion(context,product,manifest_ref)
   if v192_assets.get('module'):attach(index,{},v192_assets,root)
  except Exception as error:
   from ops.research_daily_capacity import propagate_capacity_error
   propagate_capacity_error(error)
   v192_assets=dict(status='CANNOT_CONFIRM',reason='V192_ASSET_COMPLETION_FAILED:'+str(error),numeric_manifest=manifest_ref,**FLAGS)
  if not v192_assets.get('module'):index.setdefault('v192_assets',{})[str(target)]=v192_assets
  from ops.research_daily_capacity import current_plan
  incremental_publication=current_plan() is not None
  if not incremental_publication:save(indexfile,index)
  statistics_root=os.environ.get('V4_WORKBENCH_STATISTICS_ROOT')
  from ops.research_storage_governance import configured_policy
  from ops.research_daily_capacity import enabled, downstream_root
  statistics_policy=configured_policy()
  if statistics_policy and enabled(statistics_policy):
   statistics_root=downstream_root(statistics_policy,'statistics',statistics_root)
  if statistics_root and not incremental_publication:
   try:
    from ops.build_mac_workbench import materialize_statistics
    materialize_statistics(root,Path(statistics_root))
   except (ValueError,OSError,KeyError,TypeError) as error:
    from ops.research_daily_capacity import propagate_capacity_error
    propagate_capacity_error(error)
    save(parts/'workbench_statistics_error.json',dict(status='CANNOT_CONFIRM',error=str(error),numeric_manifest=manifest_ref,**FLAGS))
  event=dict(schema_version='v4.a_share.daily_completion.v1',event_id=digest(manifest),data_date=str(target),source_generation=context.generation,input_sha256=context.identity['input_sha256'],artifact=artifact,manifest=manifest_ref,processed_count=len(rows),source_universe_count=len(context.scope),original_target_universe_count=len(context.source_scope),current_universe_exclusions=exclusions,unknown_count=unknown,status=product['status'],**FLAGS)
  if chart_descriptor is not None:
   event['original_charts']=chart_descriptor;event['event_id']=digest(dict(numeric_manifest=manifest_ref,original_charts=chart_descriptor))
  event['score_action']=score_action
  event['v192_assets']=index['v192_assets'][str(target)]
  event['event_id']=digest({k:v for k,v in event.items() if k!='event_id'})
  if incremental_publication:
   def publish_statistics():
    if not statistics_root:return
    try:
     from ops.build_mac_workbench import materialize_statistics
     materialize_statistics(root,Path(statistics_root))
    except (ValueError,OSError,KeyError,TypeError) as error:
     from ops.research_daily_capacity import propagate_capacity_error
     propagate_capacity_error(error)
     save(parts/'workbench_statistics_error.json',dict(status='CANNOT_CONFIRM',error=str(error),numeric_manifest=manifest_ref,**FLAGS))
   stats_pointer=(Path(statistics_root)/f'{str(target)[:4]}-{str(target)[4:6]}-{str(target)[6:]}'/'latest.json' if statistics_root else None)
   _publish_daily_pair(root,index,event,index_start,statistics=publish_statistics,statistics_pointer=stats_pointer)
  else:save(root/'events/latest.json',event)
 return dict(manifest=manifest_ref,artifact=artifact,status=product['status'],data_date=str(target),source_generation=context.generation,processed_count=len(rows),source_universe_count=len(context.scope),original_target_universe_count=len(context.source_scope),current_universe_exclusions=exclusions,unique_count=len(candidates),unknown_count=unknown,history_status=product['history_status'],**FLAGS)
