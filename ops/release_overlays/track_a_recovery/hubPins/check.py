"""Offline only. Run in separate isolated Python processes for each pin pair."""
import os,sys,json,hashlib,ast
from pathlib import Path as P
assert __debug__ and sys.flags.isolated and sys.dont_write_bytecode
kind=sys.argv[1]
base=P(os.environ['TH'])/'runtime'
root=base if kind=='live' else P(__file__).resolve().parent/kind
assert kind in ('stage','live','backup')
sys.path[:0]=[str(root),str(base)]
import hub_e1_sources as hub
assert P(hub.__file__)==root/'hub_e1_sources.py'
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
assert sha(root/'w6_v4_readers.json')==hub.READER_PIN
if kind=='backup':
 try:hub.v4_reader()
 except ValueError as exc:
  assert str(exc)=='source drift: a_auction_final.py'
  print('baseline',str(exc));sys.exit(0)
 raise AssertionError('unexpected original binding')
assert (hub.APP,hub.STAGE)==tuple(P(os.environ[k]) for k in ('Q','ST'))
contract,reader=hub.v4_reader()
for path in (hub.APP,hub.STAGE):
 assert sha(path/'infrastructure/a_auction_final.py')==hub.BRIDGE_SHA
 assert sha(path/'stage_center/candidate_input.py')==hub.READERS['candidate_sha256']
assert hub.BRIDGE_SHA=='08608adb60d87df19ea2e4e51adebc29c61bc2aa31098064473c45ec7b8e2552'
for src in (root/'w6_v4_readers.json',root/'hub_e1_sources.py',hub.APP/'infrastructure/a_auction_final.py',hub.STAGE/'infrastructure/a_auction_final.py'):
 try:hub.pinned(src,'0'*64)
 except ValueError as exc:assert str(exc).startswith('source drift')
 else:raise AssertionError('digest accepted')
for row in ({},{'match_basis':'FUTU_WAITING_OPEN_TWO_PRINTS'},{'is_virtual':False,'is_final_auction_match':True}):
 try:hub.terminal_evidence([row])
 except ValueError as exc:assert str(exc)=='BLOCKED_AUTHENTIC_PROVIDER'
 else:raise AssertionError('invalid proof accepted')
print(kind,'verified both V4 roots, reader',hub.READER_PIN,'4 digest negatives, 3 proof negatives')
