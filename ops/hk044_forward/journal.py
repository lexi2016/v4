"""Four transactionally appended journals with independent account state."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import sqlite3

from .evidence import canonical, require

CHAMPION = "LEDGER_CHAMPION_C_FIXED100K"
R106 = "LEDGER_R106_FIXED100K"
SHADOW = "LEDGER_R106_MOD_12_20_SHADOW"
RADAR = "LEDGER_MONSTER_RADAR_V4_WATCH_ONLY"
PAPER = (CHAMPION, R106, SHADOW)
BOOKS = (*PAPER, RADAR)

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS metadata (id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS events (
        sequence INTEGER PRIMARY KEY, session TEXT NOT NULL, phase TEXT NOT NULL,
        observed_at TEXT NOT NULL, input_sha256 TEXT NOT NULL, payload TEXT NOT NULL,
        UNIQUE (session, phase)
    )""",
)


@contextmanager
def transaction(path, create=False):
    mode = "rwc" if create else "rw"
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True,
                                 timeout=10, isolation_level=None)
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.execute("COMMIT")
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize(root, freeze, model, first_session, guard):
    root.mkdir(parents=True, exist_ok=True)
    for name in BOOKS:
        with transaction(root / f"{name}.sqlite3", create=True) as db:
            for statement in SCHEMA:
                db.execute(statement)
            body = canonical({
                "ledger_id": name, "freeze_sha256": freeze, "start_session": first_session,
                "initial_hkd": model["initial_hkd"] if name in PAPER else None,
                "role": "PAPER/MODELED" if name in PAPER else "WATCH_ONLY",
                "redlines": guard,
            })
            db.execute("INSERT INTO metadata VALUES (1, ?) ON CONFLICT DO NOTHING", (body,))
            require(db.execute("SELECT payload FROM metadata").fetchone()[0] == body,
                    "ledger configuration changed")


@dataclass(frozen=True)
class Book:
    connection: sqlite3.Connection
    schema: str = "main"

    def metadata(self):
        return self.connection.execute(f"SELECT payload FROM {self.schema}.metadata WHERE id = 1").fetchone()


@contextmanager
def stage_transaction(root, books):
    """Commit one stage across its ledger files via SQLite's rollback super-journal."""
    root = root.resolve()
    first = root / f"{books[0]}.sqlite3"
    connection = sqlite3.connect(f"{first.as_uri()}?mode=rw", uri=True, timeout=10, isolation_level=None)
    try:
        ledger_map = {books[0]: Book(connection)}
        for index, name in enumerate(books[1:], 1):
            schema = f"ledger{index}"
            path = root / f"{name}.sqlite3"
            connection.execute(f"ATTACH DATABASE ? AS {schema}", (f"{path.as_uri()}?mode=rw",))
            ledger_map[name] = Book(connection, schema)
        for book in ledger_map.values():
            mode = connection.execute(f"PRAGMA {book.schema}.journal_mode").fetchone()[0]
            require(mode in ("delete", "truncate", "persist"), "ledger requires a durable rollback journal")
            connection.execute(f"PRAGMA {book.schema}.synchronous = FULL")
        connection.execute("BEGIN IMMEDIATE")
        yield ledger_map
        connection.execute("COMMIT")
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def as_book(db):
    return db if isinstance(db, Book) else Book(db)


def event(db, session, phase):
    book = as_book(db)
    row = book.connection.execute(
        f"SELECT input_sha256, payload, observed_at FROM {book.schema}.events WHERE session = ? AND phase = ?",
        (session, phase),
    ).fetchone()
    return (row[0], json.loads(row[1]), row[2]) if row else None


def get_event(db, session, phase):
    previous = event(db, session, phase)
    require(previous is not None, f"missing frozen {phase} for {session}")
    return previous


def last_event(db, phase):
    book = as_book(db)
    row = book.connection.execute(
        f"SELECT session, payload FROM {book.schema}.events WHERE phase = ? ORDER BY sequence DESC LIMIT 1",
        (phase,),
    ).fetchone()
    return (row[0], json.loads(row[1])) if row else (None, None)


def radar_outcomes(db, session):
    book = as_book(db)
    return [json.loads(row[0]) for row in book.connection.execute(
        f"SELECT payload FROM {book.schema}.events WHERE session = ? AND (phase = ? OR phase LIKE ?) ORDER BY sequence",
        (session, "radar-outcome", "radar-outcome:%"),
    )]


def add(db, session, phase, stamp, sha, payload):
    book = as_book(db)
    book.connection.execute(
        f"INSERT INTO {book.schema}.events (session, phase, observed_at, input_sha256, payload) VALUES (?, ?, ?, ?, ?)",
        (session, phase, stamp.isoformat(), sha, canonical(payload)),
    )
