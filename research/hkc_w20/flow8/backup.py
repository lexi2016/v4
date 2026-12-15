"""09:05 HK-only archive. Never alters publisher, input, watchlist or job receipts."""
import sys
from datetime import date, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'flow6'))
import daily
import hk057_live_job as live


def approved(w):
    proof=daily.witness(w)
    root=daily.radar.APP/'state/_live_premarket_2026'/w.stamp
    job=daily.load(root/'job_receipt.json')
    assert daily.sha((root/'job_receipt.json').read_bytes())==proof['job']
    names=(*live.upstream_names(w.target)[1:],live.v5_scan_marker_name(w.target))
    pairs=[(root/'inputs'/n,job['upstreams'][n]) for n in names]
    for n in live.output_name_mapping(w.target).values():
        pairs.append((root/'outputs'/n,job['local_outputs'][n]))
    return proof,pairs


def archive(out,pairs,drive):
    for p,seal in pairs:
        assert p.resolve()==p and p.is_file()
        pin={k:seal[k] for k in ('bytes','sha256')}
        assert live.source_seal(p.read_bytes())==pin
        receipt=out/(p.name+'.ack.json')
        if receipt.exists():
            ack=daily.load(receipt)
        else:
            ack=drive.publish([p])[p.name]
            assert live.DRIVE_ID.fullmatch(ack['id']) and all(ack[k]==v for k,v in pin.items())
            daily.dump(receipt,ack)
        assert live.DRIVE_ID.fullmatch(ack['id']) and all(ack[k]==v for k,v in pin.items())


def main(root):
    clock=daily.now()
    if not (date(2026,12,16)<=clock.date()<=date(2026,12,31) and time(9,5)<=clock.time()<time(9,16)):
        return 'NOOP_OUTSIDE_SLOT'
    w=daily.window(clock.date())
    if not w:return 'NOOP_CLOSED'
    assert root.resolve()==root and root.is_dir()
    out=root/'archive'/w.stamp
    assert out.resolve()==out
    out.mkdir(parents=True,exist_ok=True)
    with live.exclusive_date_lock(out/'.archive.lock'):
        proof,pairs=approved(w)
        if not (out/'local.json').exists():daily.dump(out/'local.json',proof)
        assert daily.load(out/'local.json')==proof
        try:
            config=daily.load(daily.radar.APP/'app/hk057_schedule_config.json')
            archive(out,pairs,live.GoogleDrive(config['gws_executable']))
        except Exception as exc:
            daily.dump(out/('pending-'+clock.strftime('%H%M%S%f')+'.json'),
                       dict(at=clock.isoformat(),error=type(exc).__name__,local='VERIFIED',remote='PENDING'))
            return 'LOCAL_VERIFIED_ARCHIVE_PENDING'
        return 'LOCAL_VERIFIED_ARCHIVED_6'

if __name__=='__main__':
    print(main(Path(sys.argv[1])))
