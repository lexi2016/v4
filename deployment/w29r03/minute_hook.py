"""A bounded child on the existing scheduler clock, independent of dispatch claims."""
import os
from pathlib import Path
import subprocess
import sys
from contracts.trading_calendar import load_market_calendar, resolve_market_states, TradingDayState


def due(now):
    hm=now.hour*100+now.minute
    states=resolve_market_states(load_market_calendar(),now.strftime("%Y%m%d"))
    opened={TradingDayState.FULL_TRADING_DAY,TradingDayState.HALF_TRADING_DAY_AM}
    if (states["a_share"]==TradingDayState.NON_TRADING_DAY and hm in (1205,1905,2205)
            or now.weekday()==4 and hm==2210 or hm in (745,825,855)):
        return "risk"
    if now.minute%10==5 and 1635<=hm<=2255 and any(states[k] in opened for k in ("a_share","hk_connect")):
        return "minutes"
    return None


class MinuteHook:
    def __init__(self, emit):
        self.child=None
        self.emit=emit

    def tick(self, now):
        if self.child:
            if self.child.poll() is None:
                return
            self.emit(dict(status="MARKET_CHILD_EXIT",code=self.child.returncode))
            self.child=None
        mode=due(now)
        if mode:
            env=dict(os.environ,OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1",VECLIB_MAXIMUM_THREADS="1")
            self.child=subprocess.Popen([sys.executable,"-B","-S","-m","ops.minute_daily",
                now.strftime("%Y%m%d"),mode],env=env,cwd=Path(__file__).resolve().parents[1],
                stdin=subprocess.DEVNULL,close_fds=True)
            self.emit(dict(status="MARKET_CHILD_START",mode=mode,pid=self.child.pid))

    def finish(self):
        if self.child:
            self.child.wait()
