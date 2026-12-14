from pathlib import Path as P
import os,json,re,plistlib
e=plistlib.loads(P(os.environ['M']).read_bytes())['EnvironmentVariables']
base=P(e['V4_RESEARCH_PANEL_A_DATA_ROOT'])
cache=base/'runtime/cache/data_layer_daily_formula_increment_update_v1'
root=P(e['V4_STORAGE_PAIR_ROOT'])
selector=P(e['V4_RESEARCH_PANEL_A_SELECTOR_POINTER'])
back=P(e['V4_RESEARCH_PANEL_A_BACKTEST_POINTER'])
out=P(e['V4_RESEARCH_PANEL_A_RETURN_ROOT'])
profile=['(version 1)','(allow default)','(deny network*)','(deny file-write*)','(allow file-write* (literal "/dev/null") (literal "/dev/tty") (subpath "/dev/fd")']
for path in [root/'metadata.lock',cache/'qfq_publish.lock']:
 assert path.resolve(strict=True)==path
 profile.append(f'(literal "{path}")')
for path in [cache/n for n in ['qfq_adjustment_input.json','tdx_official_adjustment_fallback.json','qfq_readiness.json','qfq_expected_current.json','qfq_publication.json']]+[selector,selector.with_suffix('.json'),back,root/'current.json']:
 assert path.resolve(strict=True)==path
 profile.extend([f'(literal "{path}")',f'(regex #"^{str(path).replace(".", "[.]")}[.][a-z0-9_]+$")'])
profile.append(f'(regex #"^{str(cache).replace(".", "[.]")}/[.]adjustment-current-[0-9a-f]+-[0-9a-f]+[.]pending$")')
profile.extend([f'(subpath "{P.cwd()}/evidence")',f'(regex #"^{str(out).replace(".", "[.]")}/qfq_[0-9a-f]+/manual_supplement(/.*)?$")',
 f'(regex #"^{str(root).replace(".", "[.]")}/generations/[0-9a-f]+[.]json([.][a-z0-9_]+)?$")',')'])
for item in (root/"generations").glob("*.json"):profile.append(f'(deny file-write* (literal "{item}"))')
P('publish.sb').write_text('\n'.join(profile)+'\n')
