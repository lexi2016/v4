"""Read-only event lookup and a single on-demand research PNG."""
from argparse import ArgumentParser
from datetime import date
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

import pyarrow.parquet as pq

from database import ARCHIVE,BRIDGE,DIAG,IS,BIG,LEFT
from rules import BITS,TAG_NAMES,TAG_TEXT

HERE=Path(__file__).resolve().parent
BRANCHES={'ARCHIVE_2006_2007':('is',ARCHIVE),'IS_2008_2021':('is',IS),
          'REVEALED_DIAGNOSTIC':('diag',DIAG)}
OUTCOME_QUERY={'真大肉续涨':BIG,'一日游左尾':LEFT,'TRUE_BIG_MEAT':BIG,'ONE_DAY_LEFT_TAIL':LEFT,
               'OTHER':'OTHER','UNOBSERVED':'UNOBSERVED'}
TAGS=dict(zip(TAG_TEXT,TAG_NAMES,strict=True))

def files(root, day):
    if day:
        scope=ARCHIVE if day.year<2008 else IS if day.year<=2021 else DIAG
        phase,segment=BRANCHES[scope]
        return [root/phase/segment/f'{day:%Y-%m}.parquet']
    return sorted((p for phase,segment in BRANCHES.values()
                   for p in (root/phase/segment).glob('*.parquet')),key=lambda p:p.name,reverse=True)


def locate(root, day=None, code=None, label=None, *, use_bridge=True):
    filters=[]
    if day:
        filters.append(('event_date','=',day))
    if code:
        code=code.upper()
        if not re.fullmatch(r'\d{6}(?:\.(?:SZ|SH))?',code):
            raise ValueError('INVALID_SH_SZ_CODE')
        filters.append(('code','=',code if '.' in code else code+('.SH' if code.startswith('6') else '.SZ')))
    if label in OUTCOME_QUERY:
        filters.append(('path_label','=',OUTCOME_QUERY[label]))
    elif label and TAGS.get(label,label) not in BITS:
        raise ValueError('UNKNOWN_LABEL')
    for path in files(root,day):
        if not path.is_file():
            continue
        view=pq.read_table(path,filters=filters or None)
        if view.num_rows==0:
            continue
        if label and label not in OUTCOME_QUERY:
            bit=BITS[TAGS.get(label,label)]
            found=[i for i,m in enumerate(view['pre_tag_present_mask'].to_pylist()) if m&bit]
            if not found:
                continue
            view=view.take(found)
        view=view.sort_by([('event_date','descending'),('rank','ascending')]).slice(0,1)
        row=view.to_pylist()[0]
        if use_bridge and row['event_date'].year==2021:
            ref=root/'diag'/BRIDGE/f"{row['event_date']:%Y-%m}.parquet"
            if ref.is_file():
                display=pq.read_table(ref,filters=[('event_date','=',row['event_date']),('code','=',row['code'])])
                if display.num_rows==1:
                    visual=display.to_pylist()[0]
                    # Display-only rows never replace sealed IS outcomes or causal tags.
                    row['path']=[b if a['date'] is None else a for a,b in zip(row['path'],visual['path'],strict=True)]
                    row['window_bars_observed']=sum(b['bar_observed'] for b in row['path'])
                    row['partition_scope']=IS+' / +right diagnostic display'
        return row
    raise ValueError('NO_EVENT_MATCH')


def make_pdf(rows,out,pdf_python):
    with TemporaryDirectory(prefix='atlas-render-',dir=out.parent) as tmp:
        source=Path(tmp)/'pages.json'
        source.write_text(json.dumps(rows,default=str,ensure_ascii=False,allow_nan=False),'utf-8')
        subprocess.run([pdf_python,'-B',str(HERE/'render_atlas.py'),str(source),str(out)],check=True)


def png(row,output,pdf_python):
    output.parent.mkdir(parents=True,exist_ok=True)
    if output.exists() or output.suffix != '.png':
        raise ValueError('OUTPUT_MUST_BE_NEW_PNG')
    with TemporaryDirectory(prefix='atlas-chart-',dir=output.parent) as tmp:
        path=Path(tmp)/'chart.pdf'
        make_pdf([row],path,pdf_python)
        subprocess.run([pdf_python,'-B',str(HERE/'raster_atlas.py'),str(path),str(output)],check=True)
    if not output.is_file() or not output.stat().st_size:
        raise ValueError('PNG_OUTPUT_MISSING')


def main():
    p=ArgumentParser()
    p.add_argument('--dataset',type=Path,required=True)
    p.add_argument('--date',type=date.fromisoformat)
    p.add_argument('--code')
    p.add_argument('--label')
    p.add_argument('--output',type=Path)
    p.add_argument('--pdf-python',default=os.environ.get('ATLAS_PDF_PYTHON',sys.executable))
    p.add_argument('--pure-is',action='store_true',help='Require an IS date, skip the diagnostic right-hand display extension.')
    a=p.parse_args()
    if not (a.date or a.code or a.label) or a.pure_is and (a.date is None or not 2008<=a.date.year<=2021):
        p.error('At least one lookup key is required; pure IS requires a 2008–2021 date.')
    start=monotonic()
    row=locate(a.dataset,a.date,a.code,a.label,use_bridge=not a.pure_is)
    path=a.output or a.dataset/'exports'/f"{row['event_date']}_{row['code']}.png"
    png(row,path,a.pdf_python)
    print(json.dumps(dict(status='PASS',file=str(path),date=str(row['event_date']),code=row['code'],
                          rank=row['rank'],window=41,observed_bars=row['window_bars_observed'],
                          scope=row['partition_scope'],elapsed_seconds=monotonic()-start),ensure_ascii=False))


if __name__=='__main__':
    main()
