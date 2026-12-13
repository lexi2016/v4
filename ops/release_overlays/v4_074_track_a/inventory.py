from baseline import *
import csv
pl=[plistlib.loads((Path.home()/'Library/LaunchAgents'/(label+'.plist')).read_bytes()) for label in labels]
jobs=[p.get('EnvironmentVariables',{}) for p in pl]
m=jobs[0]; es=jobs[1]; ep=jobs[2]; en=jobs[3]
if __name__=='__main__':
 c=Path(m['V4_A_DAILY_D30_SELECTOR_BINDING_PATH'])
 print(c)
 for z in csv.DictReader((Path(os.environ["PRE"])/'box/measured-32.csv').open()):
  val=jobs[labels.index(z['label'])][z['key']]
  print(z['key'],val.replace(str(Path.home()/'Library/Application Support/com.lexi.v35.local'),'OLD')[:119])
 print('native',[(k,str(v).replace(str(V),'V')[:112]) for k,v in en.items() if any(n in k for n in ('LEDGER','MAIN','HOURLY','STAGE','ARCHIVE'))][:12])
 print('runtime roots',*(str(x['ProgramArguments'][2:4])[:182] for x in pl[1:4]))
