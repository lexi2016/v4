"""Fill an omission in the early bridge only from exact keys of the same supplier."""
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc


def recover(reader,quotes,facts,checks):
    keys=['ts_code','trade_date']
    existing=quotes[['code','trade_date']].rename(columns={'code':'ts_code'})
    joined=existing.merge(facts[keys],on=keys,how='left',indicator=True,validate='1:1')
    missing=joined.loc[joined._merge.eq('left_only'),keys]
    if missing.empty:
        return facts,dict(missing=0,recovered=0)
    assert missing.trade_date.between('2010-01-04','2014-12-31').all()
    helper,_,_=reader.context()
    selection=pa.array(sorted(set(missing.ts_code).union(checks)))
    wanted=set(missing.trade_date.str.replace('-',''))
    proof,parts={},[]
    cols=keys+['turnover_rate','circ_mv','float_share','close','total_mv','total_share']
    seen=set()
    for (_,name,_,_,_),pf in helper.stream('daily_basic',lambda n:n[-16:-8] in wanted,trace=proof):
        day=name[-16:-8]
        assert day not in seen
        seen.add(day)
        frame=pf.read(columns=cols,use_threads=False)
        assert frame['trade_date'].unique().to_pylist()==[day]
        take=pc.is_in(frame['ts_code'],value_set=selection)
        parts.append(frame.filter(take))
    assert seen==wanted
    raw=pa.concat_tables(parts).to_pandas(use_threads=False)
    raw['trade_date']=pd.to_datetime(raw.trade_date,format='%Y%m%d').dt.strftime('%Y-%m-%d')
    assert not raw.duplicated(keys).any()
    cross=facts.merge(raw,on=keys,validate='1:1',suffixes=('','_raw'))
    assert set(checks)<=set(cross.ts_code)
    for field in ('turnover_rate','circ_mv','float_share'):
        np.testing.assert_allclose(cross[field],cross[field+'_raw'],rtol=0,atol=1e-10)
    sub=missing.merge(raw,on=keys,validate='1:1')
    sub['arithmetic_warning']=((sub.circ_mv/(sub.close*sub.float_share)-1).abs().gt(.001)
                              |(sub.total_mv/(sub.close*sub.total_share)-1).abs().gt(.001))
    patched=pd.concat([facts.assign(from_archive=False),
                       sub[facts.columns].assign(from_archive=True)],ignore_index=True)
    assert not patched.duplicated(keys).any()
    return patched,dict(missing=len(missing),recovered=len(sub),by_code=sub.ts_code.value_counts().to_dict(),
                        days=len(seen),raw_match=len(cross),blocks=proof)
