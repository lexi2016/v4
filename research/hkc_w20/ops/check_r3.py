"""Run only with the hash-verified W18 R3 independent synthetic witnesses."""
import os,sys,unittest
from pathlib import Path
if not __debug__:raise RuntimeError("validation requires assertions")
from datetime import date
from hashlib import sha256

witness=Path(os.environ['WITNESS'])
source=(witness/'test_verify_hk057_1214.py').read_bytes()
assert sha256(source).hexdigest()=='de33be60ff78fac5461b0ee37c474dfc2d5e2879aad6086308e3ba1525107337'
assert sha256((witness/'custody_before.json').read_bytes()).hexdigest()=='8256c549c52d9e8a03ede3001edffbd24dc638b0557e1030b54221acfaabd7a6'
os.environ['HK065_WITNESS_APP']=str(witness/'app')
os.environ['HK057_CUSTODY_MANIFEST']=str(witness/'custody_before.json')
import verify_hk057_1214 as check
assert Path(check.__file__).resolve().parent==Path(os.environ['CANDIDATE']).resolve()
for day in (date(2026,12,13),date(2028,1,3)):
    try:check.bind_session(day)
    except check.Missing:pass
    else:raise AssertionError(day)
check.bind_session(date(2027,1,4))
assert check.PRIOR_SESSION=='2026-12-31' and check.STATE.name=='20270104'
check.bind_session(date.fromisoformat(sys.argv[1]))
text=source.decode()
if sys.argv[1]=='2026-12-15':
    text=text.replace('2026-12-15','2026-12-16').replace('2026-12-14','2026-12-15').replace('2026-12-11','2026-12-14')
    assert check.PRIOR_SESSION=='2026-12-14' and check.STATE.name=='20261215'
sys.argv=[sys.argv[0]]
exec(compile(text,'synthetic_fixture','exec'))
