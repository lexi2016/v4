"""Daily cross-sections and the signed native confirmation feed."""
import pickle
from types import SimpleNamespace

from .io import INPUT, dates_ok, np, pd, read, verified

PRIORITY = {"A_LOW_ABSORB": 0, "B2_NON_LU_STRONG_REV": 1, "B1_LIMIT_UP_NEXT": 2}


class SignedEvents(pickle.Unpickler):
    def find_class(self, mod, name):
        if mod == "models20" and name in ("Tape", "Intent"):
            return SimpleNamespace
        if mod.startswith(("pandas", "numpy")):
            return super().find_class(mod, name)
        raise ValueError((mod, name))


def events():
    pins = INPUT["old"]
    source = read(verified(pins["r08"]))["tape"]["tape_artifact"]
    assert source == pins["tape"]
    with verified(source).open("rb") as stream:
        sessions, data = SignedEvents(stream).load()
    assert len(data) == 4301
    for tape in data.values():
        tape.fresh.clear()
        for day, (kind, amount, paths) in tape.main.items():
            orders = paths["0"]
            assert len(orders) <= 1 and all(x.weight == 1 and x.day > day for x in orders)
            tape.main[day] = kind, amount, (int(orders[0].day), orders[0].reason) if orders else (None, "")
    return sessions, data


class Market:
    def __init__(self, sessions, symbols):
        self.names = np.asarray(sorted(symbols))
        self.cal = pd.DatetimeIndex(sessions)
        self.dates = self.cal.strftime("%Y-%m-%d").to_numpy()
        dates_ok(self.dates)
        assert self.cal.is_unique and self.cal.is_monotonic_increasing and len(self.cal) == 3890
        self.n, self.nd = len(self.names), len(self.cal)
        self.shape = self.n, self.nd
        self.o, self.c = self.blank(), self.blank()
        self.live, self.ok, self.lu, self.ld, self.resume = [np.zeros(self.shape, bool) for _ in range(5)]
        self.term = np.full(self.n, -1, int)
        self.signals = [[] for _ in self.cal]

    def blank(self):
        return np.full(self.shape, np.nan)

    def attach(self, records):
        for i, symbol in enumerate(self.names):
            if symbol not in records:
                continue
            t = records.pop(symbol)
            block = i, slice(t.first, t.first + len(t.halt))
            self.o[block], self.c[block] = t.adjusted_open, t.adjusted_close
            self.live[block], self.ok[block] = ~t.halt, t.open_valid
            self.lu[block], self.ld[block], self.resume[block] = t.limit_up, t.limit_down, t.resume
            if t.terminal is not None:
                self.term[i] = int(t.terminal)
            for d, (kind, amount, trigger) in t.main.items():
                self.signals[d].append((PRIORITY[kind], amount, i, kind, trigger))
        assert not records and sum(map(len, self.signals)) == 387327
        for group in self.signals:
            group.sort(key=lambda x: x[:3])


def baseline_market():
    calendar, records = events()
    frame = Market(calendar, records)
    frame.attach(records)
    return frame


class Native:
    name = "0"

    def __init__(self, market, eligible=None):
        self.market, self.eligible = market, eligible

    def offer(self, d, held, cooldown):
        return [(i, -1, kind, trigger, None) for _, _, i, kind, trigger in self.market.signals[d]
                if i not in held and i not in cooldown and (self.eligible is None or self.eligible[i, d])]

    def exit_at_close(self, lot, day):
        return None
