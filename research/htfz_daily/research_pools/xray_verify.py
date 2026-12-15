"""Re-read only the HTFZ input. Evaluate every 044 lamp with a signal-day truncation."""
from pathlib import Path
import os
import numpy as np
import pandas as pd

from archetype_data import bind, END, save, read, digest
from xray_features import methods, environment, lamp_history
from xray_outcomes import SEAL, KEY


def verify(j):
    assert digest(j/'decisions.json')==SEAL
    assert digest(j/'decisions.csv')==read(j/'decisions.json')['decisions']
    d=pd.read_csv(j/'decisions.csv',dtype={'trade_date':str})
    op=methods(j)
    r,dates=bind()
    sh,b,_=environment(r,dates[:30],END)
    raw=sh[sh.ts_code.isin(d.ts_code)].groupby('ts_code')
    checks=0
    fields=['stage','prev_stage','proof','raw19','brick19','trend_push','fresh_green',
            'held_green','shape_push','q12','wave_n']
    assert d[fields].notna().all().all() and not d.duplicated(KEY).any()
    for idx,(c,t) in enumerate(d.groupby('ts_code')):
        bars=raw.get_group(c).reset_index(drop=True)
        for day,row in t.set_index('trade_date').iterrows():
            sample=bars[bars.trade_date<=day]
            assert sample.trade_date.iat[-1]==day
            end=lamp_history(sample,op,True).loc[day]
            assert all(row[k]==end[k] for k in fields)
            np.testing.assert_allclose(row.wave_sum,end.wave_sum,rtol=0,atol=1e-10,equal_nan=True)
            assert b.loc[day,'on']==row['on']
            checks+=1
        if not (idx+1)%200:
            print(idx+1,checks,flush=True)
    assert checks==3626
    save(j/'verify.json',dict(rows=checks,codes=d.ts_code.nunique(),fields=fields+['wave_sum'],
         errors=0,decision_contract=SEAL,verifier=digest(__file__),
         note='D prefix per symbol. Market width cross-check is separate. Not publication evidence.'))


if __name__=='__main__':
    verify(Path(os.environ['J']))
