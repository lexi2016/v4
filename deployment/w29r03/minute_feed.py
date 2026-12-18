"""Minute OHLCV on the existing TDX Mac transport.
Protocol reference clong365/easy_tdx MIT 4820b4a0496899ece0b8ca4d7f4d66a5159da7f8.

Copyright (c) 2025-present easy-tdx contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
import math
import struct
from datetime import datetime
from pytdx.hq import TdxHq_API
from pytdx.exhq import TdxExHq_API
from pytdx.parser.base import BaseParser

HOSTS = {"A": [("180.153.18.170", 7709), ("60.191.117.167", 7709), ("115.238.56.198", 7709)],
         "HK": [("119.97.142.130", 7721), ("101.227.73.20", 7709), ("119.147.212.81", 7727)]}


class Bars(BaseParser):
    def read(self, symbol):
        code, exchange = symbol.split(".")
        market = {"SH": 1, "SZ": 0, "BJ": 2}[exchange]
        self.key = (market, code.encode(), 7, 1, 240, 0)
        inner = struct.pack("<HH22sHHIHHbbbbH4s", 0x122E, market, code.encode(), 7,
                            1, 0, 240, 0, 1, 1, 0, 1, 0, b"")
        self.send_pkg = struct.pack("<BIBHH", 0x1C, 0, 1, len(inner), len(inner)) + inner
        return self.call_api()

    def parseResponse(self, body):
        market, code, period, flag, count, start = struct.unpack_from("<H22sHBHI", body)
        if (market, code.rstrip(b"\0"), period, flag, count, start) != self.key or len(body) < 33 + 36 * count:
            raise ValueError("TDX_HEADER_OR_COUNT")
        data = []
        for i in range(count):
            d, seconds, o, h, low, c, amount, vol, _ = struct.unpack_from("<II7f", body, 33 + i * 36)
            if seconds % 60 or seconds >= 86400:
                raise ValueError("INVALID_SECONDS")
            data.append((str(d), seconds // 60, o, h, low, c, vol, amount))
        return data


def grid(lane, half):
    if lane == "A":
        return (*range(571, 691), *range(781, 901))
    return (*range(571, 721), *(() if half else range(781, 961)))


def validate(data, lane, day, half):
    times = grid(lane, half)
    if tuple(t for d, t, *_ in data if d == day) != times or len(data) != len(times):
        raise ValueError("MISSING_OR_DUPLICATE_MINUTES")
    for _, _, o, h, low, c, vol, amount in data:
        if not (all(map(math.isfinite, (o, h, low, c, vol, amount)))
                and 0 < low <= min(o, c) <= max(o, c) <= h and min(vol, amount) >= 0):
            raise ValueError("INVALID_OHLCV")
    if not any(row[6] > 0 for row in data):
        raise ValueError("ZERO_VOLUME_SESSION")
    return data


class Feed:
    def __init__(self, lane):
        self.lane = lane
        self.client = None
        self.index = 0

    def close(self):
        if self.client:
            self.client.disconnect()
            self.client = None

    def connect(self):
        hosts = HOSTS[self.lane]
        for _ in hosts:
            endpoint = hosts[self.index % len(hosts)]
            self.index += 1
            api = (TdxHq_API if self.lane == "A" else TdxExHq_API)(raise_exception=True)
            try:
                if api.connect(*endpoint, time_out=4):
                    self.client = api
                    self.endpoint = "%s:%s" % endpoint
                    return
            except OSError:
                pass
            api.disconnect()
        raise ConnectionError("NO_SOURCE")

    def get(self, symbol, day, half):
        if self.client is None:
            self.connect()
        if self.lane == "A":
            data = Bars(self.client.client, lock=self.client.lock).read(symbol)
        else:
            data = []
            for r in self.client.get_instrument_bars(7, 71, symbol[3:], 0, 400) or []:
                moment = datetime.strptime(r["datetime"], "%Y-%m-%d %H:%M")
                if moment.strftime("%Y%m%d") == day:
                    data.append((day, moment.hour * 60 + moment.minute, r["open"], r["high"],
                                 r["low"], r["close"], r["trade"], r["amount"]))
        return validate(data, self.lane, day, half)
