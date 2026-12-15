"""Read only the ordered market aggregate prefix. Never open the constituents."""
import hashlib
import os
import pandas as pd


def line(f):
    b = bytearray()
    for _ in range(96):
        if f.tell() >= 68144:
            raise ValueError('market window byte ceiling')
        c = f.read(1)
        if c == b'\n':
            return bytes(b) + c
        if not c:
            break
        b.extend(c)
    raise ValueError('incomplete or oversized B60 record')


def breadth(path, expected=None):
    if path.name != 'PK20Y_PROP_QFQ_BREADTH.csv' or path.is_symlink():
        raise ValueError('unapproved aggregate')
    stat = path.stat()
    if stat.st_size != 127798:
        raise ValueError('unrecognized market file size')
    digest = hashlib.sha256()
    dates, rows = [], []
    previous = 0
    with path.open('rb', buffering=0) as f:
        header = line(f)
        if header.rstrip() != b'trade_date,valid_b60,above_ma60,source_observed':
            raise ValueError('B60 header')
        f.seek(26529)  # 20100104, pinned below by the bounded window hash
        while previous != 20161230:
            offset = f.tell()
            raw = line(f)
            d = int(raw[:8])
            if d <= previous or d > 20161230:
                raise ValueError('calendar order')
            previous = d
            if not dates:
                start = offset
            digest.update(raw)
            key, valid, above, size = map(int, raw.split(b','))
            if not (key == d and 0 <= above <= valid <= size and valid > 0):
                raise ValueError('invalid denominator')
            dates.append(str(d))
            rows.append((valid, above))
            if len(rows) == 1700:
                assert d == 20161230
        end = f.tell()
        if end != 68144:
            raise ValueError('unexpected boundary')
        assert os.fstat(f.fileno()).st_mtime_ns == stat.st_mtime_ns
    if expected and digest.hexdigest() != expected:
        raise ValueError('aggregate window changed')
    df = pd.DataFrame(rows, index=pd.to_datetime(dates).strftime('%Y-%m-%d'), columns=['valid','above'])
    assert dates[0] == '20100104' and len(df) == 1700
    assert df.groupby(df.index.str[:4]).size().tolist() == [242,244,243,238,245,244,244]
    df['b60'] = df.above / df.valid
    df['ma5'] = df.b60.rolling(5).mean()
    df['LEVEL'] = df.b60.ge(.5)
    df['MOM'] = df.b60.ge(df.ma5)
    info = dict(name=path.name, offset=start, stop_exclusive=end, file_bytes=stat.st_size,
                read_unit=1, first=dates[0], last=dates[-1], rows=len(df), min_valid=int(df.valid.min()),
                window_sha256=digest.hexdigest(), scope='all A incl BJ, daily proxy')
    return df, info
