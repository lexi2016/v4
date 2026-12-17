import json
from q187_paths import OUT_DIR
import q187_tests as t
if __name__=='__main__':
    from q187_delta import context
    f,x,cf,p,l=context()
    r=t.test_4_full_universe_prior_rebuild_truncation_4_cutoffs(f,x,p,l)
    r['binding']={p.name:t.q187_guard.sha256_file(p) for p in OUT_DIR.glob('q187_*.py') if p.stem in
      ('q187_raw_panel','q187_temperament','q187_adj','q187_engine','q187_distill','q187_pit','q187_stress','q187_pool','q187_cut','q187_delta','q187_tests')}
    (OUT_DIR/'private/cut.json').write_text(json.dumps(r,indent=2))
    print(r)
