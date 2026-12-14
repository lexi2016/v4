"""Synthetic two-row Arrow fixture. No historical data or panel publication."""
import sys,os,uuid,json,hashlib
from pathlib import Path
root=Path.cwd()
sys.path.insert(0,str(root/'src/ops'))
import research_panel_logical as r
import pyarrow as pa
from pyarrow import parquet as pq
folder=root/'proof'/('fixture-'+uuid.uuid4().hex);folder.mkdir()
path=folder/'delta.parquet'
table=pa.table({'ts_code':['TEST_ONE','TEST_TWO'],'trade_date':[20261214]*2,'close':[1.0,2.0]})
pq.write_table(table,path)
d=r.descriptor(path)
assert str(uuid.UUID(d['volume_uuid']))==d['volume_uuid']
anchor=folder/'test.logical'
def mount(desc):
 anchor.write_bytes(r.anchor_bytes(table.schema,[desc],rows=2))
 return r.LogicalFile(anchor)
def reject(fn):
 try:fn()
 except (ValueError,OSError):return
 raise AssertionError('accepted unauthenticated descriptor')
def all_reads(desc):
 file=mount(desc)
 r.validate_closure(anchor)
 assert file.read(columns=['ts_code','close'], filters=[('ts_code','==','TEST_TWO')]).to_pylist()==[dict(ts_code='TEST_TWO',close=2.0)]
 assert len(list(file.iter_batches(batch_size=1)))==2 and file.metadata.row_group(0).num_rows==2
all_reads(d)
drift=dict(d,stat=dict(d['stat'],device=d['stat']['device']+1))
all_reads(drift)
legacy={k:v for k,v in d.items() if k!='volume_uuid'}
all_reads(legacy)
link=folder/'link.parquet';link.symlink_to(path)
for bad in [dict(legacy,stat=drift['stat']),dict(drift,volume_uuid=str(uuid.uuid4())),
            dict(drift,sha256='0'*64),dict(drift,path=str(link))]+[dict(drift,stat=dict(drift['stat'],**{k:0})) for k in ('inode','size','mtime_ns')]:
 f=mount(bad)
 reject(lambda:r.validate_closure(anchor))
 reject(lambda:f.read())
 reject(lambda:list(f.iter_batches()))
 reject(lambda:f.metadata.row_group(0))
old=path.read_bytes()
info=path.stat()
path.write_bytes(old[:41]+bytes([old[41]^1])+old[42:]);os.utime(path,ns=(info.st_atime_ns,info.st_mtime_ns))
assert r.stamp(path)==d['stat']
reject(lambda:mount(drift).read())
path.write_bytes(old);os.utime(path,ns=(info.st_atime_ns,info.st_mtime_ns))
def replace():
 with r._verified_block(drift) as source:
  path.rename(folder/'original.parquet');path.write_bytes(old)
reject(replace)
print('Synthetic macOS volume UUID, simulated drift accepted only with new proof. Legacy unchanged OK. 7 negative descriptors x4, same-stat content change and concurrent replacement rejected. No formal data accessed.')
