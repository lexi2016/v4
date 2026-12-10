#!/usr/bin/env python3
"""Offline three-leg A-share research rehearsal over owner-signed inputs."""
import argparse
import csv
import fcntl
from datetime import date, datetime, time, timedelta
from hashlib import file_digest
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
CST = ZoneInfo('Asia/Shanghai')
V193_MODEL_SHA = 'a3c7d1e66b3674ceda81f70bd5724c30ace6c0a40e29eda931932734b76adaa1'
COLUMNS = ['ts_code','stock_name','line_id','sub_strategy','score_or_rank','frozen_ts']
CONTROLS = dict(RESEARCH_ONLY=True, FIT=0, orders_sent=False, production_allowed=False,
                buy_gate_updated=False, port_8873_calls=0, port_18874_calls=0,
                VAL12_reads=0, VAULT_reads=0, v5_writes=0, market='A', FIT_B1_60=0,
                FIT_OLD28_R1=0, FIT_193=0, hub_writes=0, non_a_rows=0,
                mixed_market_parquet_blocks_opened=0)

def sha(path):
    with path.open('rb') as stream:
        return file_digest(stream,'sha256').hexdigest()

def read(path):
    return json.loads(path.read_text(encoding='utf-8'))

def verified(binding):
    path=(ROOT/Path(binding['path']).expanduser()).resolve()
    if re.search(r'(?i)(?:^|[/_. -])(val12|vault)(?:$|[/_. -])',str(path)):
        raise ValueError('SEALED_INPUT_DENIED')
    if sha(path)!=binding['sha256']:
        raise ValueError(f'INPUT_SHA_MISMATCH {path.name}')
    return path

def publish_local(path, data):
    pending=path.with_name(path.name+'.pending')
    pending.write_text(data,encoding='utf-8')
    pending.replace(path)

def to_json(value):
    return json.dumps(value,ensure_ascii=False,indent=2)+'\n'

def session_open(day, calendars):
    calendar=calendars.get(day.year)
    if calendar is None or calendar['year']!=day.year:
        raise ValueError(f'MISSING_OFFICIAL_CALENDAR_YEAR {day.year}')
    key=day.strftime('%Y%m%d')
    return day.weekday()<5 and all(not h['start']<=key<=h['end']
             for h in calendar['markets']['a_share']['holiday_periods'])

def previous_session(day, calendar):
    step=day-timedelta(days=1)
    while not session_open(step,calendar):
        step-=timedelta(days=1)
    return step

def signed_chain(base,signal,calendar,input_root,physical_day_pins):
    rows=[]
    step=base
    while step<signal:
        step+=timedelta(days=1)
        if not session_open(step,calendar):
            continue
        path=input_root/f'{step.isoformat()}.json'
        if not path.is_file():
            raise ValueError(f'SIGNED_INCREMENT_MISSING {step.isoformat()}')
        entry=read(path)
        if entry['date']!=step.isoformat():
            raise ValueError('SIGNED_INCREMENT_DATE_MISMATCH')
        bindings=entry['files']
        owner_path=verified(bindings['receipt'])
        receipt=read(owner_path)
        if (receipt['date']!=entry['date'] or type(receipt.get('FIT')) is not int or receipt['FIT']!=0
                or receipt.get('RESEARCH_ONLY') is not True or receipt.get('production_allowed') is not False
                or receipt.get('orders_sent') is not False or receipt.get('buy_gate_updated') is not False
                or not receipt['status'].startswith('DATA_APPEND_COMPLETE')):
            raise ValueError('OWNER_RECEIPT_BINDING_MISMATCH')
        known=physical_day_pins.get(entry['date'])
        scope=receipt.get('physical_scope', {})
        if known is None:
            if (scope.get('data_basis')!='PROPORTIONAL_QFQ_SH_SZ_RESEARCH' or scope.get('exchanges')!=['SH','SZ']
                    or scope.get('non_a_rows')!=0 or scope.get('bj_excluded') is not True):
                raise ValueError(f'OWNER_PHYSICAL_SCOPE_UNKNOWN {step}')
        elif any(bindings[role]['sha256']!=fingerprint for role,fingerprint in known.items()):
            raise ValueError(f'OWNER_PHYSICAL_PIN_MISMATCH {step}')
        files={'receipt':owner_path}
        for role in ('bridge','base','pool','market'):
            pin=bindings[role]
            if receipt['files'][Path(pin['path']).name]['sha256']!=pin['sha256']:
                raise ValueError(f'OWNER_RECEIPT_INPUT_HASH_MISMATCH {step} {role}')
            files[role]=verified(pin)
        entry['files']={key:{'path':str(path),'sha256':bindings[key]['sha256']} for key,path in files.items()}
        rows.append(entry)
    if not rows or rows[-1]['date']!=signal.isoformat():
        raise ValueError('SIGNED_SIGNAL_INCREMENT_REQUIRED')
    return rows

def offline_guard(event,args):
    if event.startswith('socket.') or event=='os.system':
        raise PermissionError(f'OFFLINE_ONLY {event}')
    if event=='open' and isinstance(args[0],(str,bytes,os.PathLike)):
        if re.search(r'(?i)(?:^|[/_. -])(?:val12|vault)(?:$|[/_. -])',os.fsdecode(args[0])):
            raise PermissionError('SEALED_INPUT_DENIED')


def checked_v193_tools(config):
    script=verified(config['v193']['script'])
    settings=verified(config['v193']['config'])
    result=read(verified(config['v193']['regression_receipt']))
    check=result['regression']
    if (result['signal_date']!='2026-10-15' or result['FIT']!=0 or result['model_sha256']!=V193_MODEL_SHA
            or (check['status'],check['common_actual'],check['common_expected'],
                check['top5_overlap'],check['top5_expected'],check['spearman'])!=('PASS',25,25,5,5,1.0)):
        raise ValueError('V193_1015_REGRESSION_GATE_FAILED')
    return script,settings


def run_v193(tools,signal,directory,receipt):
    script,settings=tools
    artifact_root=directory/'v193'
    with (directory/'v193.log').open('wb') as stream:
        process=subprocess.run([sys.executable,str(script),'--date',signal,'--config',str(settings),
                                '--output',str(artifact_root)],stdout=stream,stderr=subprocess.STDOUT,
                               check=False)
    receipt['component_exit_codes']['193_RANK_V1']=process.returncode
    if process.returncode:
        raise ValueError(f'V193_FORWARD_EXIT {process.returncode} {directory / "v193.log"}')
    artifact=artifact_root/signal/'v193_result.json'
    result=read(artifact)
    if (result['status']!='PASS_RESEARCH_INFERENCE' or result['signal_date']!=signal or result['FIT']!=0
            or result['data_basis']!='PROPORTIONAL_QFQ_SH_SZ_RESEARCH' or result['exchanges']!=['SH','SZ']
            or result['model_sha256']!=V193_MODEL_SHA or result['pit_certified'] is not False
            or result['bj_excluded'] is not True or result['hub_writes']!=0):
        raise ValueError('V193_FORWARD_RECEIPT_BINDING_MISMATCH')
    top=result['raw_top5']
    if len(top)!=5 or len({row['ts_code'] for row in top})!=5:
        raise ValueError('V193_FORWARD_TOP5_COUNT_MISMATCH')
    rows=[]
    for rank,row in enumerate(top,1):
        code=row['ts_code']
        score=float(row['score'])
        if (row['rank']!=rank or not re.fullmatch(r'\d{6}\.(SH|SZ)',code)
                or not row['stock_name'] or not float('-inf')<score<float('inf')):
            raise ValueError('V193_BAD_OUTPUT_IDENTITY')
        rows.append([code,row['stock_name'],'LINE1_V4','193_RANK_V1',f'{score:.10f}'])
    receipt.update(v193_status='PASS_RESEARCH_INFERENCE',v193_result_sha256=sha(artifact),
                   v193_result_path=str(artifact),v193_candidate_counts=result['candidate_counts'])
    return rows


def simulate(args, config, directory, receipt):
    cal={int(year):read(verified(binding)) for year,binding in config['calendars'].items()}
    target=date.fromisoformat(args.signal_date)
    day=target+timedelta(days=1)
    while not session_open(day,cal):
        day+=timedelta(days=1)
    clock=datetime.combine(day,time(8,25),CST)
    if previous_session(day,cal)!=target:
        raise ValueError('INVALID_DRY_RUN_SIGNAL_SESSION')
    receipt.update(signal_date=target.isoformat(),execution_date=clock.date().isoformat(),
                   clock_kind='DRY_RUN_SIMULATED')
    engine=verified(config['engine'])
    owner=verified(config['owner'])
    static=verified(config['names'])
    dependencies={key:str(verified(item)) for key,item in config['core_dependencies'].items()}
    input_root=ROOT/Path(config['signed_inputs']).expanduser()
    chains=signed_chain(date.fromisoformat(config['base_date']),target,cal,input_root,config['physical_day_pins'])
    v193_tools=checked_v193_tools(config)
    with Path(chains[-1]['files']['market']['path']).open(newline='',encoding='utf-8-sig') as stream:
        markets=list(csv.DictReader(stream))
    if len(markets)!=1 or markets[0]['trade_date']!=target.isoformat() or markets[0]['market_regime'] not in {f'R{i}' for i in range(1,6)}:
        raise ValueError('BAD_MARKET_GATE')
    market=markets[0]
    regime=market['market_regime']
    receipt.update(market_regime=regime,route_breadth=float(market['breadth']))
    manifest=directory/'bound_inputs.json'
    publish_local(manifest,to_json(dict(signal_date=target.isoformat(),increments=chains,
        owner=str(owner),b157=str(Path(config['b157']).expanduser()),base_pins=config['base_pins'],
        core_dependencies={key:{'path':path,'sha256':config['core_dependencies'][key]['sha256']}
                           for key,path in dependencies.items()})))
    legs=[('b1','B1-60','b1_60_scores.csv','final_score')]
    if regime=='R1':
        legs.append(('pft','OLD28_R1','old28_r1_scores.csv','raw_score'))
    status={'OLD28_R1':'PASS_R1' if regime=='R1' else 'BLOCKED_NON_R1',
            '193_RANK_V1':'NOT_RUN'}
    receipt.update(leg_status=status,component_exit_codes={})
    rows=[]
    with static.open(newline='',encoding='utf-8-sig') as stream:
        names={row['ts_code']:row['name'].strip() for row in csv.DictReader(stream)}
    for action,leg,filename,score in legs:
        log=directory/f'{action}.log'
        with log.open('wb') as stream:
            child=subprocess.run([sys.executable,str(engine),action,str(manifest),str(directory)],
                                 stdout=stream,stderr=subprocess.STDOUT,check=False)
        receipt['component_exit_codes'][leg]=child.returncode
        if child.returncode:
            raise ValueError(f'ENGINE_EXIT {leg} {child.returncode} {log.name}')
        with (directory/filename).open(newline='',encoding='utf-8') as stream:
            top=[row for _,row in zip(range(5),csv.DictReader(stream))]
        if len(top)!=5 or len({row['ts_code'] for row in top})!=5:
            raise ValueError(f'INCOMPLETE_TOP5 {leg}')
        for row in top:
            code=row['ts_code']
            day_col='signal_date' if action=='b1' else 'trade_date'
            if not re.fullmatch(r'\d{6}\.(SH|SZ)',code) or not names.get(code) or row[day_col]!=target.isoformat():
                raise ValueError(f'BAD_OUTPUT_IDENTITY {leg}')
            if action=='b1' and row['edge20_pass']!='True':
                raise ValueError('B1_EDGE20_GATE_FAILED')
            if action=='pft' and (row['market_regime']!='R1' or row['stock_guard_pass']!='True'):
                raise ValueError('OLD28_R1_GATE_FAILED')
            value=float(row[score])
            if not float('-inf')<value<float('inf'):
                raise ValueError('NONFINITE_SCORE')
            rows.append([code,names[code],'LINE1_V4',leg,f'{value:.10f}'])
        if action=='b1':
            receipt['b1_b60']=read(directory/'b1_receipt.json')['b60']
            status[leg]='PASS'
    rows.extend(run_v193(v193_tools,target.isoformat(),directory,receipt))
    if len(rows)!=15:
        raise ValueError(f'EXPECTED_15_ROWS actual={len(rows)} market={regime}')
    status['193_RANK_V1']=receipt['v193_status']
    freeze=clock
    if freeze.date()!=clock.date() or freeze.time()>=time(9,15):
        raise ValueError('FREEZE_CUTOFF_EXCEEDED')
    stamp=freeze.isoformat(timespec='seconds')
    payload=io.StringIO(newline='')
    writer=csv.writer(payload,lineterminator='\n')
    writer.writerow(COLUMNS)
    writer.writerows([*row,stamp] for row in rows)
    name=f'HTFZ_LINE1_3LEG_PREMARKET_{clock:%Y%m%d}_DRY_RUN.csv'
    dest=directory/name
    publish_local(dest,payload.getvalue())
    receipt.update(frozen_ts=stamp,rows=len(rows),unique_codes=len({r[0] for r in rows}),
                   csv={'path':str(dest),'bytes':dest.stat().st_size,'sha256':sha(dest)},
                   input_binding_sha256=sha(manifest),status='PASS_LOCAL_DRY_RUN')
    receipt.update(hub_upload='DISABLED_DRY_RUN',hub_calls=0)
    return 0


def main():
    global ROOT
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run',action='store_true',required=True)
    parser.add_argument('--signal-date','--date',required=True)
    parser.add_argument('--config',type=Path,default=ROOT/'premarket_config.json')
    args=parser.parse_args()
    date.fromisoformat(args.signal_date)
    config_path=args.config.resolve()
    ROOT=config_path.parent
    config=read(config_path)
    now=datetime.now(CST)
    directory=ROOT/config['outputs']/f'dry_{args.signal_date}'
    if not directory.resolve().is_relative_to(ROOT):
        raise ValueError('OUTPUT_OUTSIDE_ISOLATED_DIR')
    sys.dont_write_bytecode=True
    sys.addaudithook(offline_guard)
    directory.mkdir(parents=True,exist_ok=True)
    with (directory/'run.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            print(to_json({'status':'NOOP_ALREADY_RUNNING','directory':str(directory)}),end='')
            return 0
        receipt=dict(CONTROLS,started_at=now.isoformat(),dry_run=True,hub_calls=0,
                     v193_status='NOT_RUN')
        start=monotonic()
        try:
            code=simulate(args,config,directory,receipt)
        except (OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired) as error:
            receipt.update(status='FAILED',failure_type=type(error).__name__,failure=str(error))
            code=1
        receipt.update(elapsed_seconds=round(monotonic()-start,3),exit_code=code,
                       actual_finished_at=datetime.now(CST).isoformat())
        publish_local(directory/'run_receipt.json',to_json(receipt))
        print(to_json(receipt),end='')
        return code


if __name__=='__main__':
    sys.exit(main())
