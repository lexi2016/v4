"""Bounded pre-open research preparation using the existing V4 and shared owners."""
from contextlib import contextmanager
from datetime import datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import textwrap

from .drive import BASE, now, require, Fault

PLIST = Path.home() / 'Library/LaunchAgents/com.lexi.v4.scheduler.plist'


def file_sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def locations(plist=PLIST):
    info = plist.stat()
    require(info.st_uid == os.getuid() and not info.st_mode & 0o022, 'SCHEDULER_OWNER')
    cfg = plistlib.loads(plist.read_bytes())
    paths = (cfg['WorkingDirectory'], cfg['EnvironmentVariables']['V4_SELECTOR_DATA_ROOT'],
             cfg['EnvironmentVariables']['V4_SHARED_DATA_ROOT'])
    result = tuple(Path(p) for p in paths)
    require(all(p.is_absolute() and p.resolve() == p and p.is_dir() for p in result),
            'SCHEDULER_PATHS')
    return result


# Import the active owners in a separate interpreter with the active app as cwd.
CHILD = r"""
import json, sys
from pathlib import Path
v = Path.cwd()
sys.path.insert(0, str(v / 'v5_morning_shared'))
from shared_data.market_calendar import evaluate_a_share_trade_date
from shared_data.a_share_security_master import publish_a_share_security_master, load_verified_a_share_security_master
from shared_data.store import StoreError
from shared_data.public_morning_news import load_shared_candidate_registry, collect_public_morning_news
from shared_data.morning_news import materialize_stock_mentions, read_morning_news
a = json.load(sys.stdin)
if a['op'] == 'quotes':
    from ops.research_panel_top200 import official_quotes
    from datetime import datetime, timedelta
    day = datetime.strptime(a['day'], '%Y%m%d').date()
    if not evaluate_a_share_trade_date(a['day']).get('eligible'):
        raise ValueError('NON_TRADING_DAY')
    prior = next(((day-timedelta(days=i)).strftime('%Y%m%d') for i in range(1,16)
                  if evaluate_a_share_trade_date((day-timedelta(days=i)).strftime('%Y%m%d')).get('eligible')), None)
    q, owner = official_quotes(a['input'], int(a['signal']))
    result = dict(prior=prior, package_ref=owner.package_ref, input_ref=owner.input_ref,
                  names={c: q[c]['name'] for c in a['codes'] if c in q})
elif a['op'] == 'calendar':
    from datetime import datetime, timedelta
    day = datetime.strptime(a['day'], '%Y%m%d').date()
    if not evaluate_a_share_trade_date(a['day']).get('eligible'):
        raise ValueError('NON_TRADING_DAY')
    prior = next(((day-timedelta(days=i)).strftime('%Y%m%d') for i in range(1,16)
                  if evaluate_a_share_trade_date((day-timedelta(days=i)).strftime('%Y%m%d')).get('eligible')), None)
    result = dict(prior=prior)
elif a['op'] == 'next_calendar':
    from datetime import datetime, timedelta
    day = datetime.strptime(a['day'], '%Y%m%d').date()
    def eligible(d):
        state = evaluate_a_share_trade_date(d.strftime('%Y%m%d'))
        if state.get('status') not in ('TRADING_DAY_READY', 'SKIPPED_NON_TRADING_DAY_WEEKEND',
                                        'SKIPPED_NON_TRADING_DAY_HOLIDAY'):
            raise ValueError('CALENDAR_UNKNOWN')
        return state['eligible']
    target = next((day+timedelta(days=i) for i in range(1, 16)
                   if eligible(day+timedelta(days=i))), None)
    if target is None:
        raise ValueError('CALENDAR_UNKNOWN')
    prior = next((target-timedelta(days=i) for i in range(1, 16)
                  if eligible(target-timedelta(days=i))), None)
    if prior is None:
        raise ValueError('CALENDAR_UNKNOWN')
    result = dict(target=str(target), prior=str(prior))
elif a['op'] == 'publish':
    if a.get('deadline'):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        if datetime.now(ZoneInfo('Asia/Shanghai')) >= datetime.fromisoformat(a['deadline']):
            raise ValueError('MASTER_SLOT_EXPIRED')
    try:
        result = publish_a_share_security_master(Path(a['store']), signal_date=a['signal'],
                                                selector_path=a['projection'])
    except StoreError as e:
        if 'conflict' in str(e).lower():
            raise ValueError('MASTER_IDENTITY_CONFLICT') from e
        raise
elif a['op'] == 'canonical':
    payload = read_morning_news(a['store'], a['day'])
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo('Asia/Shanghai')
    current = datetime.now(tz)
    day = datetime.strptime(a['day'], '%Y%m%d').date()
    articles, evidence = [], {}
    for article in payload['articles']:
        try:
            fetched = datetime.fromisoformat(article['fetched_at'].replace('Z', '+00:00'))
            if fetched.tzinfo is None or fetched.astimezone(tz).date() != day or fetched > current:
                continue
            if not article.get('body_text') or not article.get('url'):
                continue
            articles.append(article)
            evidence[article['url']] = dict(observed_at=fetched.isoformat(),
                published_at=article.get('published_at'),
                published_timezone_status=article.get('source_published_at_timezone_status', 'TIMEZONE_UNKNOWN'))
        except (KeyError, ValueError, TypeError):
            pass
    if not articles:
        raise ValueError('NO_VALID_CANONICAL_ARTICLES')
    candidates = [dict(stock_code=r['code'], stock_name=r['name']) for r in a['stocks']]
    mentions = materialize_stock_mentions(articles, candidates)
    result = dict(mentions=[{**m, **evidence.get(m.get('source_url'), {})} for m in mentions],
                  article_count=len(articles), source_status=payload['status'])
elif a['op'] == 'news':
    import os
    os.environ['V3_SHARED_A_SHARE_SECURITY_MASTER_ROOT'] = a['store']
    registry = dict(status='MASTER_IDENTITY_UNVERIFIED', rows=[])
    if a.get('master_run_id') and a.get('signal'):
        try:
            _, manifest = load_verified_a_share_security_master(a['store'], a['signal'])
            if manifest['run_id'] != a['master_run_id']:
                raise ValueError('MASTER_IDENTITY_CONFLICT')
            registry = load_shared_candidate_registry(a['store'], a['day'])
            _, after = load_verified_a_share_security_master(a['store'], a['signal'])
            if after['run_id'] != a['master_run_id']:
                raise ValueError('MASTER_IDENTITY_CONFLICT')
        except (OSError, ValueError, StoreError, KeyError):
            registry = dict(status='MASTER_IDENTITY_UNVERIFIED', rows=[])
    ready = registry['status'] == 'VERIFIED_PRIOR_SESSION_MASTER_MANIFEST_MATCH' and bool(registry['rows'])
    payload = collect_public_morning_news(a['day'], candidate_registry=registry['rows'] if ready else None)
    errors = []
    if not ready:
        errors.append('CANDIDATE_REGISTRY_NOT_READY')
    if not payload.get('articles') or not all(x.get('body_text') for x in payload['articles']):
        errors.append('ARTICLE_BODY_MISSING')
    if not payload.get('stock_mentions'):
        errors.append('STOCK_MENTIONS_ZERO')
    result = dict(payload=payload, registry_status=registry['status'],
                  status='PARTIAL' if errors else 'PASS', errors=errors)
else:
    raise ValueError('UNKNOWN_OPERATION')
print(json.dumps(result, ensure_ascii=False))
"""


CHILD = ("try:\n" + textwrap.indent(CHILD, "    ") +
         "\nexcept Exception as e:\n"
         "    message = str(e) if str(e) in ('EXISTING_MASTER_CONFLICT', 'ARTICLE_BODY_MISSING', "
         "'STOCK_MENTIONS_ZERO', 'MASTER_IDENTITY_CONFLICT', 'MASTER_SLOT_EXPIRED', 'CALENDAR_UNKNOWN') else type(e).__name__\n"
         "    print(json.dumps(dict(error=message)))\n"
         "    sys.exit(1)\n")


def invoke(v, args, timeout=50):
    r = subprocess.run([sys.executable, '-B', '-c', CHILD], cwd=v,
                       input=json.dumps(args, ensure_ascii=False), text=True,
                       capture_output=True, timeout=timeout)
    # Do not expose child stderr, source URLs or environment values in receipts.
    if r.returncode:
        try:
            error = json.loads(r.stdout)['error']
        except (ValueError, TypeError, KeyError):
            error = 'SHARED_OWNER_FAILED'
        raise Fault('SHARED_' + error if isinstance(error, str) and error.isidentifier()
                    else 'SHARED_OWNER_FAILED')
    return json.loads(r.stdout)


def bind_panel(day, z):
    """Bind the current pointer and its exact source, without reading the logical name column."""
    day8 = day.strftime('%Y%m%d')
    pointer = z / 'data_layer_interface_current/CURRENT_SELECTOR_READY_PANEL.json'
    p = json.loads(pointer.read_bytes())
    mp = Path(p['source_manifest_path'])
    require(mp.is_absolute() and mp.resolve() == mp and file_sha(mp) == p['source_manifest_sha256'],
            'MANIFEST_SHA')
    m = json.loads(mp.read_bytes())
    c = m['daily_symbol_coverage']
    signal = str(m['asof_date'])
    require(p['target_trade_date'] == day8 and p['source_date'] == p['selector_max_trade_date'] ==
            signal == str(m['target_date']) == str(c['target_date']) and
            p['generation_id'] == m['generation_id'] and
            p['selector_sha256'] == m['candidate_sha256']['selector'] and
            p['selector_path'] == m['candidates']['selector'] and
            m['market_basis']['A']['asof_date'] == int(signal) and
            m['status'] == 'CANDIDATE_READY', 'PANEL_IDENTITY')
    selector = Path(p['selector_path'])
    require(selector.is_absolute() and selector.resolve() == selector and
            selector.stat().st_size == p['selector_size'] and file_sha(selector) == p['selector_sha256'],
            'SELECTOR_SHA')
    ref, package = c['official_daily_input'], c['official_daily_package']
    ip, pp = Path(ref['path']), Path(package['path'])
    require(ip.is_absolute() and pp.is_absolute() and ip.resolve() == ip and pp.resolve() == pp and
            file_sha(ip) == ref['sha256'] and file_sha(pp) == package['sha256'], 'OFFICIAL_SHA')
    raw = json.loads(ip.read_bytes())
    require(str(raw['target_date']) == signal and raw['package'] == package, 'OFFICIAL_INPUT_IDENTITY')
    codes = c['accepted_target_codes']
    import re
    require(isinstance(codes, list) and len(codes) == len(set(codes)) == c['raw_accepted_count'] > 0
            and all(re.fullmatch(r'\d{6}\.(SH|SZ|BJ)', x) for x in codes), 'ACCEPTED_CODES')
    return dict(day=day8, signal=signal, input=ref, package=package, codes=codes,
                generation_id=p['generation_id'], selector_sha256=p['selector_sha256'],
                manifest_sha256=p['source_manifest_sha256'])


def projection_metadata(binding):
    import re
    identity = dict(generation_id=binding['generation_id'], manifest_sha256=binding['manifest_sha256'],
                    selector_sha256=binding['selector_sha256'], input_sha256=binding['input']['sha256'],
                    package_sha256=binding['package']['sha256'])
    require(all(isinstance(v, str) and re.fullmatch(r'[a-f0-9]{64}', v) for v in identity.values()),
            'PROJECTION_IDENTITY')
    return {b'w7.projection.identity.v1': json.dumps(identity, sort_keys=True,
            separators=(',', ':')).encode('ascii')}


def projection(binding, q):
    require(q['prior'] == binding['signal'] and q['package_ref'] == binding['package'] and
            q['input_ref'] == binding['input'], 'OFFICIAL_OWNER_BINDING')
    names = q['names']
    require(len(names) > 5000 and len(set(names.values())) == len(names), 'BROAD_UNIQUE_NAMES')
    require(set(names) == set(binding['codes']) and
            all(isinstance(n, str) and len(n.strip()) >= 2 for n in names.values()) and
            len({c[:6] for c in names}) == len(names), 'OFFICIAL_NAMES')
    return names


@contextmanager
def shared_lock(root):
    # Serialize our writers on the existing store directory without creating lock files.
    require(root.resolve() == root and root.is_dir() and root.stat().st_uid == os.getuid(),
            'SHARED_STORE_OWNER')
    fd = os.open(root, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


PROJECTION_OWNER = 'V5-214_W7_MAC_PRIMARY'
PROJECTION_ENV = 'W7_PROJECTION_DIR'
PROJECTION_TTL = timedelta(hours=24)


def projection_owner(path):
    require(path.is_dir() and path.resolve() == path and path.stat().st_uid == os.getuid(),
            'PROJECTION_OWNER')
    marker = path / 'owner.json'
    require(not marker.is_symlink() and marker.is_file() and marker.stat().st_uid == os.getuid(),
            'PROJECTION_MARKER')
    info = json.loads(marker.read_bytes())
    require(info.get('owner') == PROJECTION_OWNER and info.get('uid') == os.getuid(),
            'PROJECTION_MARKER')


def clear_projection(path):
    # An interrupted mkdir can leave an empty directory. The protected root and lock
    # identify this one fixed location. Unknown contents always remain untouched.
    require(path.is_dir() and path.resolve() == path and path.stat().st_uid == os.getuid(),
            'PROJECTION_OWNER')
    if not list(path.iterdir()):
        path.rmdir()
        return
    projection_owner(path)
    entries = list(path.iterdir())
    require(all(p.name in ('owner.json', 'selector.parquet') and not p.is_symlink()
                and p.is_file() and p.stat().st_uid == os.getuid() for p in entries),
            'PROJECTION_UNEXPECTED_FILE')
    for p in entries:
        p.unlink()
    path.rmdir()


@contextmanager
def managed_projection(root=None):
    """One parent-owned projection. The child inherits the lock until it exits.

    On a crash, the next exclusive invocation removes only this marked directory.
    At most one directory is retained. Its 24-hour expiry is recorded, and the
    next exclusive invocation removes it even if it has not yet expired.
    """
    root = Path(root) if root is not None else BASE / 'projection_tmp'
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(root.resolve() == root and root.stat().st_uid == os.getuid()
            and not root.stat().st_mode & 0o077, 'PROJECTION_ROOT')
    fd = os.open(root, os.O_RDONLY)
    path = root / 'w7-projection-active'
    created = False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.exists() or path.is_symlink():
            clear_projection(path)
        path.mkdir(mode=0o700)
        created_at = now()
        (path / 'owner.json').write_text(json.dumps(dict(owner=PROJECTION_OWNER, uid=os.getuid(),
            created_at=created_at.isoformat(), expires_at=(created_at + PROJECTION_TTL).isoformat())))
        created = True
        yield path, fd
    finally:
        try:
            if created:
                clear_projection(path)
        finally:
            os.close(fd)


@contextmanager
def projection_file(shared_write):
    supplied = os.environ.get(PROJECTION_ENV)
    if supplied:
        path = Path(supplied)
        require(path == BASE / 'projection_tmp/w7-projection-active', 'PROJECTION_PATH')
        projection_owner(path)
        target = path / 'selector.parquet'
        require(not target.exists() and not target.is_symlink(), 'PROJECTION_EXISTS')
        yield target
    else:
        require(not shared_write, 'MANAGED_PROJECTION_REQUIRED')
        with tempfile.TemporaryDirectory(prefix='w7-projection-') as tmp:
            yield Path(tmp) / 'selector.parquet'


def allowed_time(day, instant):
    return (instant.date() == day and instant.weekday() < 5 and instant.hour == 8
            and instant.minute in (15, 24, 28))


def prepare(day, *, publish=False, store=None, clock=now):
    """Read-only by default. Explicit publication uses only the existing master publisher."""
    v, z, shared = locations()
    binding = bind_panel(day, z)
    q = invoke(v, dict(op='quotes', day=binding['day'], signal=binding['signal'],
                       input=binding['input'], codes=binding['codes']))
    names = projection(binding, q)
    result = {k: binding[k] for k in ('day', 'signal', 'generation_id', 'selector_sha256', 'manifest_sha256')}
    result.update(status='PROJECTION_READY', count=len(names), source_time='UNKNOWN_DATE_ONLY',
                  official_package_sha256=binding['package']['sha256'])
    if not publish:
        return result
    root = Path(store).resolve() if store is not None else shared
    require(root == shared or root.is_relative_to(Path(tempfile.gettempdir()).resolve()),
            'TEST_STORE_OUTSIDE_TEMP')
    require(root != shared or allowed_time(day, clock()), 'SHARED_WRITE_OUTSIDE_NATURAL_SLOT')
    # The existing producer requires a three-column parquet; remove only this private temporary projection.
    import pyarrow as pa
    import pyarrow.parquet as pq
    with projection_file(root == shared) as path:
        table = pa.table(dict(trade_date=[binding['signal']] * len(names),
                              ts_code=list(names), name=list(names.values())))
        pq.write_table(table.replace_schema_metadata(projection_metadata(binding)), path)
        require(path.stat().st_size <= 9_000_000, 'PROJECTION_SIZE')
        with shared_lock(root):
            require(root != shared or allowed_time(day, clock()), 'SHARED_WRITE_OUTSIDE_NATURAL_SLOT')
            deadline = None
            if root == shared:
                instant = clock()
                require(allowed_time(day, instant), 'SHARED_WRITE_OUTSIDE_NATURAL_SLOT')
                deadline = (instant.replace(second=0, microsecond=0) + timedelta(minutes=1)).isoformat()
            ack = invoke(v, dict(op='publish', store=str(root), signal=binding['signal'],
                                 projection=str(path), deadline=deadline))
    return {**result, 'status': ack['status'], 'master_run_id': ack['run_id'],
            'reused': ack['reused']}
