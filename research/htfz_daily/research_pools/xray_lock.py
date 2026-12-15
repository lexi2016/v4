"""Build a standalone offline method capsule from two pinned algorithm files, never their drivers."""
import ast
import hashlib
import json
import os
from pathlib import Path

OPS='7ceef1cc11309c0c846efcd17e6972005cb4a9bafafa75682515785d2c146042'
DNA='784a68a476646ad7f03714d7a520483c1caadb5ca3ef907a58341f5ffecc15c6'
HANDOFF='dc004d1d89fb0dd2f7f70b5817756b90dd157dad3e3decc3eb30619b1b03b26c'
LOCK='b42e7d7de4ca0c76a137e4797f6bb5a25057461823adb37766e0d6a09e81e596'
OP_LAMP="""DEFAULT_M_CW LOCKED_W18_09_POOLED_RMS Stage4Params ChipCapacityParams
BreakoutGuardParams BrickParams EntryParams StopOneBarParams ExitClosedLoopParams QGQMOperatorConfig
np_softmax to_causal_hfq split_suspension_segments tdx_sma compute_tdx_kdj true_range_series
_causal_hhvbars compute_base_primitives scale_series _decode_4state_online_1d op_stage4_dualclock
compute_s1_detector""".split()
D_LAMP='_lag split_causal_segments _reference_red _bear_guard _cost_update _decode _stage_op'.split()
OP_FORM="""op_chip_capacity op_breakout_and_guard _compute_core_brick_values
_compute_cunzai_b_and_r19_block op_brick_signals op_entry_family integrate_top_override
compute_didi_detector compute_fangmaifei_v14 op_exit_closed_loop""".split()
D_FORM="""_stable _old_proxy_wave _wave_status_certified compute_lockup_wave_proxy
_distribution_high_s1 compute_zge_three_questions_features""".split()
COLORS={'-1':'未知','0':'黄潜伏','1':'绿主升','2':'橙派发','3':'红阴跌'}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def project(src,wanted):
    tree=ast.parse(src)
    out=[]
    for n in tree.body:
        if isinstance(n,(ast.FunctionDef,ast.ClassDef)):
            name=n.name
        elif isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name):
            name=n.targets[0].id
        else:
            continue
        if name in wanted:
            out.append(n)
    assert len(out)==len(wanted)
    code=ast.unparse(ast.Module(body=out,type_ignores=[]))
    for n in ast.walk(ast.parse(code)):
        assert not isinstance(n,(ast.Import,ast.ImportFrom,ast.Global,ast.Nonlocal))
        if isinstance(n,ast.Name):
            assert n.id not in {'open','exec','eval','compile','os','sys','__import__','Path','requests'}
        if isinstance(n,ast.Attribute):
            assert not n.attr.startswith(('read_','to_csv','to_parquet','to_pickle','to_json'))
    return code+'\n'


def store(path,txt):
    with path.open('x',encoding='utf8') as h:
        h.write(txt)
    path.chmod(0o444)


def freeze(target):
    op,model,txt=Path(os.environ['OPS']),Path(os.environ['DNA']),Path(os.environ['HOFF'])/'转交航天发展_PROMPT.txt'
    assert (sha(op),sha(model),sha(txt),sha('XRAY.md'))==(OPS,DNA,HANDOFF,LOCK)
    a,b=op.read_text(),model.read_text()
    # Exact parameter instructions before the W25 feature engine calls primitives.
    frame=b.split('def compute_zge_three_questions_features(',1)[1]
    params=frame[frame.index('    cfg = op_mod.QGQMOperatorConfig'):frame.index('    p = op_mod.compute_base_primitives')]
    assert 'st.gamma = 7.5' in params and 'st.fast_hl_bot = 14' in params
    src="""from dataclasses import dataclass, field
import numpy as np
import pandas as pd
import sys
""" + project(a,OP_LAMP)+project(b,D_LAMP)
    src+='\nCOLORS='+repr(COLORS)+'\n'
    src+="""def identify(seg):
    op_mod = sys.modules[__name__]
"""+params+"""    p = op_mod.compute_base_primitives(seg)
    stage = _stage_op(seg,p,cfg,op_mod)['stage']
    stage, lock = _bear_guard(stage,p['ca'],p['wl'],p['yl'],_reference_red(p))
    return stage,lock
"""
    compile(src,'lamp','exec')
    lamp=target/'FOUR_STAGE_W25_01B.py'
    store(lamp,src)
    # Isolate real ordinary turnover from strict clock certification. Never invoke the
    # original amount shortcut when the denominator is unavailable.
    ops=project(a,OP_FORM)
    tree=ast.parse(ops)
    found=0
    for node in ast.walk(tree):
        if isinstance(node,ast.Assign) and ast.unparse(node.targets[0])=='turn_cond':
            assert 'pit_certified' in ast.unparse(node.value) and 'fallback' in ast.unparse(node.value)
            node.value=ast.parse("chip['pit_turnover_rate'] >= theta.min_turn_pct",mode='eval').body
            found+=1
    assert found==1
    ops=ast.unparse(tree)
    dna=project(b,D_FORM)
    at='    chip = op_mod.op_chip_capacity(seg, p, pit, cfg.chip)'
    assert dna.count(at)==1
    dna=dna.replace(at,"    chip = op_mod.op_chip_capacity(seg, p, None, cfg.chip)\n    chip['pit_turnover_rate'] = pit")
    tree=ast.parse(dna)
    fn=next(n for n in tree.body if n.name=='compute_zge_three_questions_features')
    ret=fn.body[-1].value.args[0]
    assert isinstance(ret,ast.Dict)
    for k,v in {'raw19':"br['brick_19_resonance']", 'j':'j','vr_ex':'vr',
                'prior_j':'prev_j','overhead10':"gd['no_overhead_s1_ok']",
                'overhead20':'no_overhead_heavy_20','clean':'clean',
                'alive':'alive','not_aftershock':'not_aftershock',
                'up3':'up3','q12':'q12_base','break_pressure':"gd['key_k_down']"}.items():
        ret.keys.append(ast.Constant(k))
        ret.values.append(ast.parse(v,mode='eval').body)
    body=ops+'\n'+ast.unparse(tree)+'\n'
    compile(body,'shapes','exec')
    store(target/'SHAPES.py',body)
    record=dict(OPS=OPS,DNA=DNA,handoff=HANDOFF,rules=LOCK,stage_sha256=sha(lamp),
                formulas_sha256=sha(target/'SHAPES.py'),map=COLORS,parameter_source=params,
                override=False,fit=0,declared_stage_min_valid=114,allowlist=[OP_LAMP,D_LAMP,OP_FORM,D_FORM],
                inputs='Only two Python algorithm files and text handoff. No table, loader or trade engine.',
                turnover='observed ordinary checked independently; not release-certified; no fallback')
    store(target/'lamp.json',json.dumps(record,ensure_ascii=False,indent=2))
    print(record['stage_sha256'],record['formulas_sha256'],sha(target/'lamp.json'))


if __name__=='__main__':
    if not __debug__:
        raise RuntimeError('assertions required')
    freeze(Path(os.environ['J']))
