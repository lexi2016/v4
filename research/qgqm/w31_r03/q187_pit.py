"""As-of events for two separately versioned financial statements."""
import numpy as np
import pandas as pd

KEYS=['code6','report_date']

def _leg(d,day,value):
    """A conflicting pair with no time-of-day ordering is unknown until a fresh release."""
    events=d[KEYS+[value]].assign(ann_date=day).dropna(subset=['ann_date'])
    events=events.drop_duplicates()
    keys=KEYS+['ann_date']
    conflict=events.duplicated(keys,keep=False)
    events.loc[conflict,value]=np.nan
    return events.drop_duplicates(keys).assign(**{value+'_seen':True})

def events_asof(df):
    d=df.copy()
    d['report_date']=d.report_date.astype(str)
    income=pd.to_datetime(d.ann_date.astype(str),format='%Y%m%d',errors='raise').dt.strftime('%Y%m%d')
    assert (income>=d.report_date).all()
    own=pd.to_datetime(d.get('cfo_ann_date',pd.Series(pd.NaT,index=d.index)),
                       format='%Y%m%d',errors='coerce').dt.strftime('%Y%m%d')
    # CPD estimate is computed from one row. 178E stores max(NP notice, CFO notice).
    same=d.cfo_src.isin(['MGJYXJJE_EST','EM_178E_2026Q3_EXACT'])
    release=own.where(d.cfo_src.eq('CASHFLOW') & own.ge(d.report_date))
    release=release.where(~same,income)
    # Separate release timelines. A CFO release NEVER repeats the NP carried by its input row.
    events=_leg(d,income,'np_yi').merge(_leg(d,release,'cfo_yi'),how='outer',
                                        on=KEYS+['ann_date'],validate='1:1')
    events=events.sort_values(KEYS+['ann_date']).reset_index(drop=True)
    # Forward-fill event pointers, not values. A disclosed missing or conflicting value
    # must supersede its predecessor, rather than inheriting a stale PASS.
    grid=events.groupby(KEYS,sort=False).ngroup()
    for col in ('np_yi','cfo_yi'):
        updates=pd.Series(events.index).where(events[col+'_seen'].notna())
        last=updates.groupby(grid,sort=False).ffill()
        if col=='np_yi':
            has_income=last.notna()
        events[col]=last.map(events[col])
    # CFO-only rows do not activate a quarter before the income statement is available.
    events=events.loc[has_income].sort_values(['code6','ann_date','report_date'])
    rep=events.report_date.astype('int64')
    latest=rep.groupby(events.code6,sort=False).cummax()
    return events.loc[rep.eq(latest),KEYS+['ann_date','np_yi','cfo_yi']].copy()

def align(dates,codes,df,red30):
    from q183_pit import build_pit_fin_matrix_strict
    return build_pit_fin_matrix_strict(dates,codes,events_asof(df),red30)[0]
