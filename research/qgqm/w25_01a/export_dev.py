"""One-shot W23 projection. Run in a new empty directory with export sandbox."""
import hashlib, json, os, sys, time, resource
from pathlib import Path
import pyarrow as pa
import pyarrow.parquet as pq
import pyarrow.compute as pc

COLUMNS='trade_date code open high low close amount volume adjusted_pre_close_proxy proxy_gain denominator_status rankable'.split()
def sha(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()

def signed(p,h):
    assert p.resolve()==p and sha(p)==h,p.name
    return json.loads(p.read_bytes())

def cohorts():
    home=Path(os.environ['W23'])
    m=signed(home/'W23_A3_1_SHA256_MANIFEST.json','241d470ee6c7115bcf7ed58f9023c07dabcf62f4de99e15c0b06fe327db9ad4e')
    r={k:Path(v) for k,v in m['roots'].items()}
    a=signed(r['W']/'local/cv_lock.json','a9be5b77ac4f7de54620ecc4ef68560b67db6bd2de846b8ac91abb934d53f33f')['source']
    b=signed(r['L']/'local/cv_lock.json','642eb3853a2a5f91fee2bfae30700969476c0450be56e2bea5bfb17662aaf4bb')
    pool=signed(r['POOL'],'af90b0e503de9085f63957395900f6557a950b7bfd6aac6cdcc24ae3946f9630')
    v=signed(home/'a3_1_dev_verification.json',m['artifacts']['a3_1_dev_verification.json']['sha256'])
    drop=set(v['cohort_check']['dropped'])
    legacy=set(a['roster'])
    extra=set(b['tiers']['300']['roster'])-legacy-drop
    assert drop=={'000796.SZ'} and len(legacy)==60 and len(extra)==287 and not legacy&extra
    assert pool['excl_counts']['kb42']==42 and pool['excl_overlap']==0 and legacy|extra<=set(pool['unseen_codes'])
    assert a['source_panel_manifest']==b['panel_manifest_sha256']=='02256b4d5f154268f7d167e02841b2fbb08491f2931ecf3f48eb0eb930053fe8'
    meta=signed(r['DEV'].parent/'OUTPUT_MANIFEST.json',a['source_panel_manifest'])['files']
    return legacy,extra,r['DEV'],meta

def project(root,meta,year,ids):
    p=root/f'year={year}.parquet'
    assert p.resolve()==p and str(p) in meta
    end=min(f'{year}-12-31','2016-12-30')
    t=pq.read_table(p,columns=COLUMNS,partitioning=None,pre_buffer=False,use_threads=False,
        filters=[('code','in',sorted(ids)),('trade_date','>=',f'{year}-01-01'),('trade_date','<=',end)])
    assert t.column_names==COLUMNS and set(t['code'].unique().to_pylist())<=ids
    assert pc.max(t['trade_date']).as_py()<=end
    return t.replace_schema_metadata(None),dict(year=year,source_manifest_sha=meta[str(p)],rows=len(t))

def export(t,ids,label):
    p=Path(f'DEV_{label}_2010_2016_ISOLATED.parquet')
    assert not p.exists()
    with pq.ParquetWriter(p,t.schema,compression='zstd',write_page_index=True) as writer:
        for code in sorted(ids):
            one=t.filter(pc.equal(t['code'],code))
            assert 0<len(one)==len(one['trade_date'].unique())
            writer.write_table(one,row_group_size=len(one))
    with pq.ParquetFile(p) as f:
        m=f.metadata
        assert m.num_row_groups==len(ids) and f.schema.names==COLUMNS
        for i,code in enumerate(sorted(ids)):
            group=m.row_group(i)
            s=group.column(COLUMNS.index('code')).statistics
            d=group.column(COLUMNS.index('trade_date')).statistics
            assert s.min==s.max==code and s.null_count==d.null_count==0 and '2010-01-01'<=d.min<=d.max<='2016-12-30'
        audit=dict(name=p.name,rows=m.num_rows,columns=m.num_columns,row_groups=m.num_row_groups,
                   roster_sha=hashlib.sha256('\n'.join(sorted(ids)).encode()).hexdigest(),
                   bytes=p.stat().st_size,sha256=sha(p),mode='0444',foreign_row_groups=0)
    p.chmod(0o444)
    return audit

if __name__=='__main__':
    assert sys.dont_write_bytecode and __debug__
    pa.set_cpu_count(2);pa.set_io_thread_count(2)
    start=time.monotonic()
    a,b,root,meta=cohorts()
    if sys.argv[1:]==['canary']:
        for code in sorted({min(a),'600422.SH',max(a)}):
            assert code in a
            t,_=project(root,meta,2016,{code})
            print(code,len(t),t.slice(0,1).to_pylist())
        sys.exit(0)
    assert sys.argv[1:]==['export'] and not list(Path.cwd().glob('DEV_*.parquet'))
    chunks,trace=zip(*(project(root,meta,y,a|b) for y in range(2010,2017)))
    allrows=pa.concat_tables(chunks).sort_by([('code','ascending'),('trade_date','ascending')])
    assert len(allrows)==527244 and set(allrows['code'].unique().to_pylist())==a|b
    receipt=dict(legacy60=export(allrows,a,'LEGACY60'),extra287=export(allrows,b,'EXTRA287'))
    assert sum(x['rows'] for x in receipt.values())==len(allrows)
    receipt.update(columns=COLUMNS,trace=trace,overlap=0,source_other_symbol_decode='CANNOT_CONFIRM_ZERO',
                   wall_s=time.monotonic()-start,rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    Path('evidence/export.json').write_text(json.dumps(receipt,indent=2))
    print(receipt['legacy60'],receipt['extra287'])
