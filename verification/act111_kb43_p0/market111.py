"""Read bounded OHLCVA once, preserving exactly the sealed ACT109R feature route."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
import warnings

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.stats import rankdata

from source111 import native
import market109r as frozen

BOARDS = ("MAIN", "GEM", "STAR", "BJ", "A_BOARD_UNRESOLVED")
START_BJ = 20211115
LOT = {"MAIN": (100, 100), "GEM": (100, 100), "STAR": (200, 1), "BJ": (100, 1)}
INDEX = {b:i for i,b in enumerate(BOARDS)}


def symbol(entry):
    code, board = entry["code"], entry["board"]
    blob = native.numeric(entry)
    rows, idx, factor, breadth, actions = frozen.projected_rows(entry, blob)
    b, ret, one, amp, sums = frozen.close_features(rows, idx, factor, frozen.CTX["src"])
    tape = frozen.tactic_tape(b, idx, sums, frozen.CTX["ordinals"])
    px = frozen.initialize_daily(b, rows, idx, ret, one, amp, board)
    facts = frozen.facts_for(tape, b, rows, idx, px, sums)
    orders = frozen.golden_rows(code, tape, b, idx, sums,
                                 frozen.adjusted_shape(b, idx, len(breadth)))
    extra = np.zeros((3, len(breadth)), dtype=np.float64)
    extra[0, idx] = rows["open"] * .01
    extra[1, idx] = one
    extra[2, idx] = rows["volume"]
    return code, px, facts, orders, breadth, dict(actions), len(blob), extra


def read(entries, dates, daily, workers, *, sample):
    px, facts, extra = {}, {}, {}
    core, counts, actions = [], 0, Counter()
    B = np.zeros((2, len(dates)), dtype=np.int32)

    def consume(result):
        nonlocal counts
        code, q, f, orders, b, act, nbytes, sparse = result
        px[code], facts[code], extra[code] = q, f, sparse
        B[:] += np.array((b > 0, b == 2))
        actions.update(act)
        core.extend(orders)
        counts += nbytes
        if len(px) % 500 == 0:
            print(f"ACT111 verified {len(px)}/{len(entries)} signed native ranges, {counts} bytes",
                  flush=True)

    if sample:
        frozen.init(dates)
        for e in entries:
            consume(symbol(e))
    else:
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"),
                                 initializer=frozen.init, initargs=(dates,)) as pool:
            for row in pool.map(symbol, entries, chunksize=5, buffersize=2*workers):
                consume(row)
        expected = np.array([[x["breadth"]["known"], x["breadth"]["above"]] for x in daily]).T
        native.require(np.array_equal(B, expected) and len(px) == 5256 and counts == 164254016,
                       "signed market coverage not reproduced")
    breadth = np.divide(B[1], B[0], out=np.full(len(dates), np.nan), where=B[0] > 0)
    return px, facts, extra, core, breadth, B, dict(
        signed_ranges=len(px), admitted_rows=counts//32, numeric_bytes=counts,
        action_events=dict(actions), prohibited_2024_plus_bytes=0,
        market_data_20261203_bytes_read=0, market_data_20261204_bytes_read=0, native_write_count=0)


def rolls(values, width):
    v = np.pad(values, ((0, 0), (width-1, 0)), constant_values=np.nan)
    return sliding_window_view(v, width, axis=1)


def div(num, den):
    return np.divide(num, den, out=np.full(np.broadcast_shapes(np.shape(num), np.shape(den)), np.nan),
                     where=np.isfinite(den) & (den != 0))


def sample_mean(v, axis=0):
    return div(np.nansum(v, axis=axis), np.isfinite(v).sum(axis=axis))


def minimum_lot_shares(available, raw_open, minimum, increment):
    # If the binary division lands slightly above an integer, reject any
    # quantity whose actual cost would exceed the available cash.
    max_shares = np.floor(np.nextafter(available / raw_open, np.inf))
    quantity = np.where(max_shares >= minimum,
                        minimum + ((max_shares-minimum)//increment)*increment, 0)
    quantity = np.where(quantity*raw_open > available, quantity-increment, quantity)
    return np.where(quantity >= minimum, quantity, 0).astype(np.int64)


class History:
    def __init__(self, entries, dates, px, extra):
        self.codes = np.array(sorted(px))
        self.size = len(self.codes)
        self.n = len(dates)
        self.dates = np.array(dates)
        self.ids = {c:i for i,c in enumerate(self.codes)}
        refs = {x["code"]: x for x in entries}
        self.b = np.array([INDEX[refs[c]["board"]] for c in self.codes], dtype=np.int8)
        self.first = np.searchsorted(self.dates, [refs[c]["first_admitted_date"] for c in self.codes])
        self.left = self.first == 0
        self.listed = np.arange(self.n) >= self.first[:,None]
        self.listed[self.b == INDEX["BJ"]] &= self.dates >= START_BJ
        self.open = np.stack([px[c]["open"] for c in self.codes])
        self.close = np.stack([px[c]["close"] for c in self.codes])
        self.amt = np.stack([px[c]["amt"] for c in self.codes])
        self.raw_open = np.stack([extra[c][0] for c in self.codes])
        one = np.stack([extra[c][1] for c in self.codes]).astype(bool)
        volume = np.stack([extra[c][2] for c in self.codes])
        self.good = np.stack([px[c]["good"] for c in self.codes]) & self.listed
        self.real = self.good & (volume > 0) & (self.amt > 0) & np.isfinite(self.amt)
        self.buy = self.good & ~one
        self.sell = self.good & ~one
        j = np.arange(self.n, dtype=np.int32)
        self.next_sell = np.minimum.accumulate(np.where(self.sell, j, self.n)[:,::-1], axis=1)[:,::-1]
        self.raw_only = one
        self.age = np.cumsum(self.good, axis=1, dtype=np.uint16)
        self.bucket = np.digitize(self.age, [20,60,120])
        previous = np.pad(self.close[:,:-1], ((0,0),(1,0)), constant_values=np.nan)
        self.ret = np.where(self.listed & np.pad(self.listed[:,:-1], ((0,0),(1,0))),
                            self.close / previous - 1., np.nan)
        self.oc = np.where(self.listed, self.close/self.open - 1., np.nan)
        self.co = np.where(np.isfinite(self.ret), self.open/previous - 1., np.nan)
        self.logret = np.log1p(self.ret)
        self.market = sample_mean(self.ret)
        self.down = div((self.ret < 0).sum(axis=0), np.isfinite(self.ret).sum(axis=0))
        self.amount20, self.qamt = self.make_ranks()
        self.logs = {"cc": self.leave_one(self.ret), "oc": self.leave_one(self.oc),
                     "co": self.leave_one(self.co)}
        z = self.logs["cc"]
        self.cc_prefix = np.pad(np.cumsum(np.where(np.isfinite(z),z,0.), axis=1), ((0,0),(1,0)))
        self.cc_obs = np.pad(np.cumsum(np.isfinite(z), axis=1, dtype=np.int32), ((0,0),(1,0)))
        self.betas = np.full((self.size,self.n), np.nan)
        self.beta_done = np.zeros(self.n, bool)

    def make_ranks(self):
        amount = np.where(self.real, self.amt, np.nan)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            med = np.median(rolls(amount, 20), axis=2)
        quant = np.full(med.shape, np.nan)
        for b in range(4):
            i = np.flatnonzero(self.b == b)
            if len(i) == 0:
                continue
            v = med[i,:]
            sizes = np.isfinite(v).sum(axis=0)
            ranks = (rankdata(v, axis=0, nan_policy="omit")-.5) / np.maximum(sizes,1)
            ranks[:,sizes < 20] = np.nan
            quant[i,:] = ranks
        return med, quant

    def leave_one(self, values):
        counts = np.isfinite(values).sum(axis=0)
        den = counts - np.isfinite(values)
        num = np.nansum(values, axis=0) - np.nan_to_num(values, nan=0.)
        return np.log1p(div(num, den))

    @staticmethod
    def slope(x, y, rows, min_days):
        cov = (np.where(rows,x*y,0.).sum(axis=1) -
               div(np.where(rows,x,0.).sum(axis=1)*np.where(rows,y,0.).sum(axis=1), rows.sum(axis=1)))
        var = np.where(rows,x*x,0.).sum(axis=1) - div(np.where(rows,x,0.).sum(axis=1)**2,
                                                      rows.sum(axis=1))
        return div(cov,np.where((var>0) & (rows.sum(axis=1)>=min_days),var,np.nan))

    def beta(self, d, downside=False):
        if d < 65:
            return np.full(self.size,np.nan)
        if self.beta_done[d] and not downside:
            return self.betas[:,d]
        x = self.logs["cc"][:,d-64:d-4]
        y = self.logret[:,d-64:d-4]
        rows = np.isfinite(x) & np.isfinite(y)
        complete = rows.all(axis=1)
        if downside:
            return self.slope(x, y, complete[:,None] & rows & (x<0), 12)
        self.betas[:,d] = self.slope(x,y,rows,60)
        self.beta_done[d] = True
        return self.betas[:,d]

    def market_path(self, i, start, end, *, at_open=False):
        if end == start:
            return 0. if at_open else self.logs["oc"][i,start]
        last_interior = end - int(at_open)
        full = self.cc_obs[i,last_interior+1] - self.cc_obs[i,start+1]
        if full != last_interior-start:
            return np.nan
        a = self.cc_prefix[i,last_interior+1] - self.cc_prefix[i,start+1]
        return self.logs["oc"][i,start] + a + (self.logs["co"][i,end] if at_open else 0.)

    def quantity(self, ids, raw, available):
        q = np.zeros(len(ids),dtype=np.int64)
        for name,(minlot,step) in LOT.items():
            mask = self.b[ids] == INDEX[name]
            q[mask] = minimum_lot_shares(available[mask],raw[mask],minlot,step)
        return q
