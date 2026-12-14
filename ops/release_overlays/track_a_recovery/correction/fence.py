from pathlib import Path as P
import os,plistlib,json
e=plistlib.loads(P(os.environ['M']).read_bytes())['EnvironmentVariables']
root=P(e['V4_RESEARCH_PANEL_A_DATA_ROOT']);tdx=P(e['V4_RESEARCH_PANEL_A_TDX_ROOT'])
cache=root/'runtime/cache/data_layer_daily_formula_increment_update_v1'
dest=[cache,root/'selector_ready_panels/data_layer_daily_formula_increment_update_v1',root/'backtest_panels/data_layer_daily_formula_increment_update_v1',P(e['V4_RESEARCH_PANEL_A_RETURN_ROOT']),tdx.parent/'adjustment_inputs/futu_rehab/research_carry/20261214',P.cwd()/'proof',P.cwd()/'evidence']
profile='(version 1)\n(allow default)\n(deny network*)\n(deny file-write*)\n(allow file-write* (literal "/dev/null") (literal "/dev/tty")\n'
for path in dest:assert path.resolve(strict=True)==path;profile+=f'(subpath "{path}")\n'
profile+=f'(literal "{tdx.parent}/adjustment_inputs/futu_rehab/.futu_rehab_owner.lock"))\n'
for path in [cache/'qfq_publication.json',cache/'qfq_readiness.json',cache/'qfq_expected_current.json',cache/'qfq_raw_history_binding.json',cache/'qfq_tdx_official_source.json']:
 profile+=f'(deny file-write* (literal "{path}"))\n'
for k in ('SELECTOR','BACKTEST'):
 path=P(P(e['V4_RESEARCH_PANEL_A_'+k+'_POINTER']).read_text().strip())
 profile+=f'(deny file-write* (subpath "{path.parent}"))\n'
profile+='(allow file-write* (subpath "/private/tmp") (subpath "/dev/fd"))\n'
P('increment.sb').write_text(profile)
