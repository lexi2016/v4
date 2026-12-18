from pathlib import Path
import sys,os,pytest
j=Path(os.environ['J'])
sys.path[:0]=[str(j),str(j/'upstreams')]
import ops
ops.__path__=[str(Path.cwd()/'main/ops'),*ops.__path__]
raise SystemExit(pytest.main(['-p','no:cacheprovider','-q','--basetemp='+str(Path.cwd()/"cases"/("ensure"+str(os.getpid()))),str(j/"tests/test_macos_research_panel_daily_ensure.py")]))
