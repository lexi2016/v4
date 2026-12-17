"""Run one independent read-only review. Preserve exact output, log and run metadata."""
import json,subprocess,time,sys,os,hashlib
from pathlib import Path
from q187_paths import OUT_DIR as root
def review(n):
    assert n in (0,1,2) and sys.dont_write_bytecode
    dr=root/'private'/f'audit{n}'
    dr.mkdir(exist_ok=False)
    prompt=(root/'inputs/redteam_prompt.md').read_text()
    if n:
        prompt+='\n仅定向复审修复与直接影响，旧报告见 private/audit'+str(n-1)+'/result.json。'
    cmd=['codex','exec','-m','gpt-6.2-sol','-c','model_reasoning_effort="high"','--sandbox','read-only',
         '--ephemeral','--skip-git-repo-check','-C',str(root),'--output-schema',str(root/'inputs/redteam_schema.json'),
         '-o',str(dr/'result.json'),'-']
    ver=subprocess.check_output(['codex','--version'],text=True).strip()
    paths=sorted([*root.glob('q187*.py'),*root.glob('QGQM_187_*.csv'),*root.glob('inputs/*'),
                  root/'QGQM_187_UNIT_TESTS.json',root/'QGQM_187_MAIN_REPORT.md',root/'QGQM_187_FINANCE.json'])
    def binding():
        return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    before=binding()
    (dr/'binding.json').write_text(json.dumps(before,indent=2))
    t=time.monotonic()
    with (dr/'review.log').open("wb") as log:
        result=subprocess.run(cmd,input=prompt.encode(),stdout=log,stderr=log,timeout=3600)
    meta=dict(version=ver,model='gpt-6.2-sol',reasoning='high',sandbox='read-only',rc=result.returncode,
              elapsed_s=round(time.monotonic()-t,2),unchanged=before==binding(),rework=n)
    (dr/'meta.json').write_text(json.dumps(meta,indent=2))
    print(meta)
    result.check_returncode()
    assert meta['unchanged']
    raw=(dr/'result.json').read_bytes()
    a=json.loads(raw)
    (root/'QGQM_187_REDTEAM_AUDIT.json').write_bytes(raw)
    (root/'QGQM_187_REDTEAM_AUDIT.md').write_text(a["audit_markdown"]+"\n")
    print(a['verdict_187'],len(a['blocking_defects']))
if __name__=="__main__":
    review(int(sys.argv[1]))
