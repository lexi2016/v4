"""Seal both clocks and all pre-trade decisions before loading any labels."""
import gc
import resource

from .io import ARCHIVE, ROOT, INPUT, np, pd, save, sha, table
from .ledger import Book
from .market import Native
from .proposal import BITS, FAIL, STATE, BLOCK, Demand, first_failure, seeds


def store_masks(v, tag, policy):
    ii, dd = np.nonzero(v.elig | (policy.parent >= 0))
    k, t = policy.known[ii, dd], policy.truth[ii, dd]
    code = first_failure(k, t)
    assert not np.any(t & ~k)
    frame = pd.DataFrame(dict(i=ii.astype(np.int16), d=dd.astype(np.int16),
                              known=k, truth=t, first_failure=code, active_a=policy.parent[ii, dd],
                              state=policy.state[ii, dd]))
    assert (code == 0).sum() == (frame.state == STATE.index("NEW")).sum()
    table(tag + "_mask", frame)
    return dict(rows=len(frame), eligible=int(v.elig.sum()), first=dict(zip(FAIL, np.bincount(code, minlength=len(FAIL)))),
                states=dict(zip(STATE, np.bincount(frame.state, minlength=len(STATE)))))


def store_book(tag, book):
    table(tag + "_days", book.days)
    table(tag + "_ranking", pd.DataFrame(book.candidates, columns=["d", "i", "rank", "a"]))
    table(tag + "_orders", pd.DataFrame(book.orders, columns=["d", "day", "i", "rank", "side", "status"]))
    contrib, trades = [], []
    for lot in book.lots:
        item = {k: val for k, val in vars(lot).items() if k != "pnl"}
        item["profit"] = sum(lot.pnl.values())
        trades.append(item)
        contrib.extend((lot.i, lot.decision, d, val) for d, val in lot.pnl.items())
    table(tag + "_lots", pd.DataFrame(trades))
    table(tag + "_pnl", pd.DataFrame(contrib, columns=["i", "decision", "day", "profit"]))
    return dict(orders=dict(book.flags), lots=len(trades), max_error=book.max_error, confirms=len(book.candidates))


def execute(v):
    daily = seeds(v)
    settings = dict(dates=list(v.dates), symbols=list(v.names), field_bits=BITS, event_status=STATE,
                    first_failure=FAIL, blocked=BLOCK, industries=v.tags, industry_gaps=v.missing_industry,
                    eligible=int(v.elig.sum()), seeds=sum(map(len, daily)))
    save(ARCHIVE / "index.json", settings)
    anchor_fields = ["i", "a", "B", "S", "U", "W_volume", "origin"]
    table("seeds", pd.DataFrame(((x.i, x.a, x.score, x.support, x.center, x.volume, x.origin)
                                 for group in daily for x in group), columns=anchor_fields))
    print("frozen features", settings["seeds"], flush=True)
    checks = {}
    for clock in ("R08", "R03"):
        for arm in ("0", "A"):
            for bp in (60, 75):
                tag = f"{clock}_{arm}_{bp}"
                policy = Native(v, v.elig) if arm == "0" else Demand(v)
                book = Book(v, policy, clock, bp).run()
                checks[tag] = store_book(tag, book)
                if arm == "A":
                    checks[tag]["bitmap"] = store_masks(v, tag, policy)
                del policy, book
                gc.collect()
                print("account sealed", tag, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, flush=True)
    save(ARCHIVE / "accounts.json", checks)
    files = {f.name: sha(f) for f in ARCHIVE.iterdir() if f.is_file()}
    save(ARCHIVE / "sealed.json", dict(files=files, task=INPUT["owner"], lock=sha(ROOT / "checks/accounts.lock.json")))
