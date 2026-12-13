import sys,os,importlib
from pathlib import Path
import pytest
role=sys.argv[1]
folder=Path('backend').absolute()
tests=Path(os.environ['O'])/'tests'
sys.path[:0]=[os.environ['AP' if role=='precapture' else 'ST'],str(tests)]
import infrastructure
infrastructure.__path__.insert(0,str(folder/role/'infrastructure'))
import stage_center._live_collectors_parts as collectors
collectors.__path__.insert(0,str(folder/role/'stage_center/_live_collectors_parts'))
import stage_center.hk_stage8 as hk
hk.__path__.insert(0,str(folder/role/'stage_center/hk_stage8'))
from infrastructure import a_auction_final as af
assert Path(af.__file__)==folder/role/'infrastructure/a_auction_final.py'
from ops import _run_stage_center_nodes_parts as parts
parts.__path__.insert(0,str(folder/role/'ops/_run_stage_center_nodes_parts'))
from ops._run_stage_center_nodes_parts import node_entry
assert str(folder/role) in node_entry.__file__
if role=='stage':
 os.environ['BOOT']=f"import sys,importlib;sys.path.insert(0,{os.environ['ST']!r});import stage_center.hk_stage8 as h;h.__path__.insert(0,{hk.__path__[0]!r});importlib.reload(h.rtdata)\n"
 importlib.reload(hk.rtdata)
 from stage_center.hk_stage8 import watchdog
 assert all(str(folder/role) in mod.__file__ for mod in (watchdog,hk.rtdata))
sys.path[:0]=[str(folder/'hub'),os.environ['H'],str(folder/'supervisor')]
name=Path('box/test_bound_'+role+'.py').absolute()
source=(tests/'test_a_auction_final.py').read_text().replace('assert "patches/prep" in node.__file__','assert "/backend/'+role+'/" in node.__file__')
name.write_text(source+Path('newtests.txt').read_text())
target=[str(name)]+([str(tests/'test_lease.py')] if role=='stage' else [])
print('TEST',role,af.__file__,node_entry.__file__)
sys.exit(pytest.main(['-q','--tb=short','-p','no:cacheprovider',*target]))
