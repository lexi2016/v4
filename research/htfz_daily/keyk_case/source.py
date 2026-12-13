"""Pinned V4 single-symbol records, dated calendar and index-only prefix."""
from datetime import date
import hashlib
import struct
import zlib
from ..io import INPUT,ROOT,Path,verified,read,sha,np,pd,pq

CODE='000547.SZ'
RAW=struct.Struct('<5If2I')


def fixture(key):
    return verified(INPUT[key])


def days(first,last):
    calendar=read(fixture('calendar'))['SSE_calendar_reference']['date_keys']
    result=[int(k) for k in calendar if first<=int(k)<=min(last,20251231)]
    if last>=20260101:
        closed=set(map(int,read(fixture('closures'))['known_non_trading_dates']))
        result.extend(k for k in map(int,pd.bdate_range('20260101',str(last)).strftime('%Y%m%d')) if k not in closed)
    assert sorted(set(result))==result
    return result


def bar(day,prices,v,reset=False):
    if not v:
        return dict(d=day,o=None,h=None,l=None,c=None,v=None,reset=True)
    o,h,l,c=map(float,prices)
    assert 0<l<=min(o,c)<=max(o,c)<=h and v>0 and np.isfinite(h)
    return dict(d=day,o=o,h=h,l=l,c=c,v=int(v),reset=bool(reset))


def study():
    scope=read(fixture('scope'))
    assert scope['input']==INPUT['is'] and scope['last']=='2021-12-31'
    t=pq.read_table(fixture('is'),columns=['date','ts_code','is_halt','volume','raw_open','raw_high','raw_low',
                    'raw_close','ref_prev_close'],use_threads=False)
    rows=t.to_pylist()
    assert [int(r['date'].replace('-','')) for r in rows]==days(20060104,20211231)
    bars=[]
    prev=None
    for r in rows:
        assert r['ts_code']==CODE
        gap=r['is_halt']
        reset=gap or prev is None or abs(r['ref_prev_close']-prev)>1e-6
        bars.append(bar(r['date'],[r['raw_'+k] for k in ('open','high','low','close')],
                        None if gap else r['volume'],reset))
        prev=None if gap else r['raw_close']
    assert sum(bool(x['v']) for x in bars)==3404
    return bars


def index_only():
    """Never traverse any other member. Limit inflate output to the exact calendar prefix."""
    meta=read(fixture('index'))
    pin=read(fixture('history'))['archive']
    assert meta['path']==pin['path'] and meta['sha256']==pin['sha256'] and meta['matched_bound_sha256']
    member=meta['indices']['000001.SH']
    cal=days(19901219,20211231)
    assert cal[0]==19901219 and cal[-1]==20211231
    length=len(cal)*RAW.size
    b=bytearray()
    with open(pin['path'],'rb',buffering=0) as f:
        h=struct.unpack('<4s5H3I2H',f.read(30))
        assert h[0]==b'PK\x03\x04' and h[3]==8 and h[7]==208894 and h[8]==member['bytes']
        assert f.read(h[-2]).decode()==member['member']=='sh\\lday\\sh000001.day'
        f.seek(h[-1],1)
        z=zlib.decompressobj(-15)
        for _ in range(h[7]):
            b.extend(z.decompress(f.read(1),length-len(b)))
            if len(b)==length:
                break
    assert len(b)==length
    result=[]
    for expected,(d,o,h,l,c,*_) in zip(cal,RAW.iter_unpack(b),strict=True):
        assert expected==d
        if d>=20060104:
            assert 0<l<=c<=h
            result.append(dict(d=date.fromisoformat(str(d)).isoformat(),v=1,c=c/100,reset=False))
    return result,dict(member=member['member'],observed_bytes=len(b),last=result[-1]['d'],
                       prefix_sha256=hashlib.sha256(b).hexdigest(),archive_pin=pin['sha256'],whole_archive_rehashed=False)
