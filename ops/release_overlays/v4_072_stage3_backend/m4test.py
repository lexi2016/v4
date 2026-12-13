from pathlib import Path
import datetime, os, json, struct, hashlib, sys
import pytest
sys.path.insert(0,os.environ['M'])
import ops
ops.__path__=[str(Path("backend/main/ops").resolve()),*ops.__path__]
from ops import research_panel_adjustment_inputs as ia, research_panel_delta as delta
assert all('/backend/main/ops' in m.__file__ for m in [ia,delta])
code='600000.SH'
target=20261211
hashof=lambda b:hashlib.sha256(b).hexdigest()
class Sim(datetime.datetime):
    @classmethod
    def now(cls,zone):
        return cls(2026,12,11,16,20,22,tzinfo=zone)

def fixture(root):
    raw=struct.pack('<I28x',target)
    src=root/'test.day'
    src.write_bytes(raw)
    digest=hashof(raw)
    merged=root/(code+'.'+digest+'.day')
    merged.write_bytes(raw)
    line=dict(current_native=dict(path=str(src),sha256=digest),added_dates=[target],frozen_native=None,
              policy="FROZEN_NATIVE_WHOLE_ROW_THEN_DAILY_MISSING_KEYS_V1")
    return merged,digest,line

@pytest.mark.parametrize('fault',['real','missing','stale','cross','before','legacy','bytes','clock','reopen','tamper','mismatch','symlink'])
def test_binding(tmp_path,monkeypatch,fault):
    p,h,l=fixture(tmp_path)
    if fault!='stale':monkeypatch.setattr(ia,'datetime',Sim)
    if fault=='before':
        class Early(Sim):
            @classmethod
            def now(cls,zone):
                return cls(2026,12,11,12,20,tzinfo=zone)
        monkeypatch.setattr(ia,'datetime',Early)
    name=p.with_suffix('.receipt.json')
    if fault=='legacy': name.write_text(json.dumps(l))
    if fault=='symlink':name.symlink_to('test.day')
    if fault=='bytes':p.write_bytes(b'0'*32)
    if fault in ('bytes','symlink'):
        with pytest.raises((OSError,ValueError,RuntimeError)):ia._bind_increment_clock(p,code,h,target,l)
        return
    proof,pin=ia._bind_increment_clock(p,code,h,target,l)
    old=name.read_bytes()
    assert hashof(old)==pin
    if fault=='legacy':assert proof==l and old==json.dumps(l).encode()
    if fault=='reopen':
        assert ia._bind_increment_clock(p,code,h,target,l)==(proof,pin) and name.read_bytes()==old
    if fault=='clock':
        proof['data_available_at']='2026-12-12T16:20:22+08:00'
        name.write_text(json.dumps(proof));pin=hashof(name.read_bytes())
    if fault=='mismatch':proof['native_sha256']='bad'
    if fault=='tamper':name.write_bytes(old+b' ')
    ref=dict(path=str(p),sha256=h,original_ref=proof,source_role='native',
             native_update_receipt=dict(path=str(name),sha256=pin))
    if fault=='missing':ref.pop('native_update_receipt')
    snap=dict(symbols={code:dict(raw_files=[ref])})
    def bind():
        return delta._increment_clocks({'_source':lambda ref,**kwargs:Path(ref['path'])},snap,
                      20261214 if fault=='cross' else target,[code])['symbols'][code]
    if fault in ('mismatch','tamper','clock'):
        with pytest.raises((ValueError,RuntimeError)):bind()
    else:
        out=bind()
        assert out['pit_certified'] is False
        if fault in ('real','reopen'):
            assert out['data_available_at']=='2026-12-11T16:20:22+08:00'
        else:
            assert out['status']=='CANNOT_CONFIRM' and out['data_available_at'] is None

if __name__=='__main__':
    sys.exit(pytest.main(['-q','-p','no:cacheprovider','--tb=short',__file__]))
