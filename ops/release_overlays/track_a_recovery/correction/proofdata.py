def volume_binding(old_reader,root):
 report=read(P('evidence/verified-blocks.json'))
 assert report['pair']==read(root/'current.json')['current']
 pair=read(pinned(report['pair']))
 assert pair['identity']['asof_date']==20261214 and pair['identity']['generation_id']==read(P(os.environ['J'])/'evidence/status.json')['prior_generation']
 entries={}
 assert set(pair['roles'])=={'selector','backtest'}
 for role,r in pair['roles'].items():
  check=report['roles'][role]
  assert check['source']==r['sha256'] and len(check['volumes'])==1 and check['verified']==sum(check['volumes'].values())
  entries[r['sha256']]=dict(path=str(pinned(r)),volume_uuid=next(iter(check['volumes'])),count=check['verified'])
 return dict(reader=old_reader,anchors=entries,snapshot=pair['identity']['snapshot_file_sha256'],generation_id=pair['identity']['generation_id'])
