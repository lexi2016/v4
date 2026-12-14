"""Read only the pinned HK057 securities calendar. No Connect permissions."""
from datetime import date
import hashlib,json
from pathlib import Path

CALENDAR=Path.home()/'Library/Application Support/com.lexi.hk057.track-b/app/hkex_sessions_2026_2027.json'
SHA='2f6dc7cb1907dcd8a88352a637253d16bde0e5c33be6eb26fc3bd684823811fb'

def sessions():
    if CALENDAR.is_symlink():raise ValueError('calendar symlink')
    raw=CALENDAR.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=SHA:raise ValueError('HK057 calendar pin')
    data=json.loads(raw)
    return tuple(map(date.fromisoformat,data['session_dates']))
