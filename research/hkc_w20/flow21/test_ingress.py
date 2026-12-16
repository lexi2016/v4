"""Synthetic, in-process contract test only. No scheduler, network, scoring or orders."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import v5_hk_catalyst as sender
from test_continuity import DAY, PRIOR, fixture, net, authority as src, clock
import hk057_live_job as receiver
import hk_premarket_independent_merger as merger
import radar


class Ingress(unittest.TestCase):
    def test_0830_to_0839(self):
        self.assertIs(radar.v5, src)
        w = src.window_for(DAY)
        self.assertEqual(w.previous, PRIOR)
        now = w.cutoff + timedelta(minutes=2)
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz)

        def news(window, lang, deadline):
            rows = [dict(NEWS_ID="10" if lang=="EN" else "11", TITLE="ISOLATED NOTICE",
                         LONG_TEXT="ISOLATED", STOCK_CODE="00002", STOCK_NAME="TEST",
                         FILE_TYPE="PDF", FILE_LINK="/fixture", DATE_TIME=f"{DAY:%d/%m/%Y} 08:00")]
            return net.encode(dict(result=json.dumps(rows),loadedRecord=1,recordCnt=1,
                                   hasNextRow=False,lang={"EN":"E","ZH":"C"}[lang]))
        def failure(*args, **kwargs):
            raise src.Fail("HK_SOURCE_TRANSIENT", "RemoteDisconnected")
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve()
            out=root/"pair"/w.stamp
            local=root/"radar"
            for p in (out, local, root/"receiver"):
                p.mkdir(parents=True)
            saved=Path.stat
            def virtual(p, **kwargs):
                real=saved(p, **kwargs)
                if p.parent not in (out,local):
                    return real
                ns=int((now+timedelta(seconds=1 if p.suffix==".json" else 0)).timestamp()*1e9)
                fields=list(real)
                fields[8]=fields[9]=ns/1e9
                return os.stat_result(fields,dict(st_mtime_ns=real.st_mtime_ns,st_ctime_ns=real.st_ctime_ns))
            with patch.object(net,"DATA",root/"data"), patch.object(net,"EVIDENCE",root/"index"), \
                    patch.object(src,"_hkex",news), patch.object(src,"get_bytes",failure), \
                    patch.object(net.time,"sleep"), patch.object(sender,"datetime",Clock), \
                    patch.object(receiver,"HKC_PAIR_ROOT",out.parent),patch.object(os,"getppid",return_value=1), \
                    patch.object(Path,"stat",virtual), patch.object(net.requests.Session,"get",side_effect=AssertionError):
                _, digest=fixture(net.DATA)
                net.save_classes(PRIOR,b"fixture",{f"{i+1:05d}":("","", "股票" if i else "ETF",True)
                                                    for i in range(600)})
                csvs, report=sender.build(w,root/"NO_PDF","natural_slot",w.cutoff)
                proof=report["coverage"]["roster"]
                self.assertEqual(proof["roster_sha256"],digest)
                self.assertEqual(proof["roster_mode"],"T1_FALLBACK")
                self.assertEqual(proof["asof_date"],PRIOR.isoformat())
                for name,blob in csvs.items():
                    (out/name).write_bytes(blob)
                self.assertEqual(sender.commit_hkc(out,w,csvs,report)["status"],"LOCAL_COMMITTED")
                # Exact same source calls as radar.main. Five fixture rows test serialization only.
                a=src._sse(clock())
                b,_=src._szse(DAY,clock())
                members,evidence=src.roster(a,b,DAY)
                self.assertEqual(evidence["roster_sha256"],digest)
                five=[(0.1,"HK."+code,"FIXTURE") for code in sorted(members)[:5]]
                radar.publish(local,w,radar.render(five,now,w),lambda:now)
                inputs,files,_=receiver.freeze_inputs(root/"receiver",None,local,DAY,w.deadline,False)
                self.assertEqual(sorted(v["source"] for v in files.values()),["HKC_LOCAL_PAIR"]*3+["LOCAL_HK_OUTBOX"])
                accepted=receiver.admit_securities(inputs,files,DAY,PRIOR,w.deadline,{})
                self.assertTrue(merger.valid_paired_scan(accepted,DAY))
                self.assertEqual(accepted["coverage"]["roster"]["roster_mode"],"T1_FALLBACK")
                print("FIXTURE ONLY | target",DAY,"prior",PRIOR,"T1_FALLBACK | 4/4 inputs | admit_securities OK | no official approval")

if __name__ == "__main__":
    unittest.main(verbosity=2)
