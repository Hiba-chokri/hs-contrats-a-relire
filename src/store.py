"""Storage layer: the live application data (SQLite).

Two stores are kept deliberately separate:
  - The LABELED TEST SETS stay as immutable JSON fixtures in `data/sets/`.
    They are never written to the database, so `python -m eval` is always
    reproducible.
  - The LIVE DATA — what the agent extracted, what it flagged, what the human
    decided — goes here, in `hs_control.db`.

Tables:
  extractions    one row per processed case: what was read (JSON), path taken
                 (cheap / vlm), confidence, cost, latency, routing reason.
                 `doc_type` says which control it is — 'supplier_invoice'
                 (3-way match) or 'expense_report' (policy check): same engine,
                 same tables, only the reference changes.
  discrepancies  one row per flagged problem, with its evidence.
  reviews        the human decision (approve / reject), and how long it took.
                 One per extraction: a decision is final; re-submitting a
                 document is a new run.
  audit_log      append-only trail of every decision and every hand-over to
                 another team, by the agent and the humans, plus logins,
                 refused actions and account changes. UPDATE and DELETE are
                 blocked by triggers.
  users          accounts and roles (see src/auth.py): passwords are stored
                 as salted hashes only.

Production note: moving from SQLite to PostgreSQL in H&S's cloud is only a
connection change — the schema is plain SQL (swap `INTEGER PRIMARY KEY
AUTOINCREMENT` for `BIGSERIAL`, `?` placeholders for `%s`, and the triggers for
a `REVOKE UPDATE, DELETE` on audit_log). Nothing above this module changes.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from src.orchestrator import RouteResult, route
from src.reconciliation import ReconResult, reconcile
from src.schemas import DocumentSet

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "hs_control.db"
DECISIONS = ("approve", "reject")

SCHEMA = """
CREATE TABLE IF NOT EXISTS extractions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    set_id           TEXT    NOT NULL,
    doc_type         TEXT    NOT NULL DEFAULT 'supplier_invoice',
    invoice_id       TEXT    NOT NULL,      -- id of the checked document
    supplier         TEXT    NOT NULL,      -- the other party (supplier / employee)
    source_format    TEXT    NOT NULL,
    fields_json      TEXT    NOT NULL,      -- the extracted document, as JSON
    path             TEXT    NOT NULL CHECK (path IN ('cheap', 'vlm')),
    confidence       REAL    NOT NULL,
    cost             REAL    NOT NULL,
    latency          REAL    NOT NULL,
    escalated_to_human INTEGER NOT NULL,
    reason           TEXT    NOT NULL,
    created_at       TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS discrepancies (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    extraction_id  INTEGER NOT NULL REFERENCES extractions(id),
    kind           TEXT    NOT NULL,
    ref            TEXT    NOT NULL,
    message        TEXT    NOT NULL,
    expected_json  TEXT,                    -- JSON keeps number vs text
    actual_json    TEXT,
    delta          REAL,
    severity       TEXT    NOT NULL CHECK (severity IN ('high', 'medium', 'low'))
);

CREATE TABLE IF NOT EXISTS reviews (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    extraction_id  INTEGER NOT NULL UNIQUE REFERENCES extractions(id),
    decision       TEXT    NOT NULL CHECK (decision IN ('approve', 'reject')),
    reviewer       TEXT    NOT NULL,
    comment        TEXT    NOT NULL DEFAULT '',
    seconds_to_decision REAL,               -- measured: case shown -> decision
    created_at     TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     TEXT    NOT NULL,
    actor          TEXT    NOT NULL,        -- 'agent' or the reviewer's name
    action         TEXT    NOT NULL,
    set_id         TEXT,
    extraction_id  INTEGER REFERENCES extractions(id),
    details_json   TEXT    NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS users (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    username         TEXT    NOT NULL UNIQUE,
    display_name     TEXT    NOT NULL,
    role             TEXT    NOT NULL,
    pw_hash          TEXT    NOT NULL,      -- salted PBKDF2, never the password
    salt             TEXT    NOT NULL,
    active           INTEGER NOT NULL DEFAULT 1,
    failed_attempts  INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS queue_reviews (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    challenge      TEXT    NOT NULL,        -- e.g. 'c06'
    sample_id      TEXT    NOT NULL,
    needs_change   INTEGER NOT NULL,        -- the reviewer's finding (1/0)
    reviewer       TEXT    NOT NULL,
    comment        TEXT    NOT NULL DEFAULT '',
    created_at     TEXT    NOT NULL,
    UNIQUE (challenge, sample_id)
);

CREATE INDEX IF NOT EXISTS ix_extractions_set ON extractions(set_id);
CREATE INDEX IF NOT EXISTS ix_discrepancies_ext ON discrepancies(extraction_id);
CREATE INDEX IF NOT EXISTS ix_audit_set ON audit_log(set_id);

CREATE TRIGGER IF NOT EXISTS audit_log_no_update
BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db_path() -> Path:
    """`HS_DB_PATH` overrides the default (used by tests)."""
    return Path(os.environ.get("HS_DB_PATH", DEFAULT_DB_PATH))


@contextmanager
def connect(path: Optional[Path] = None) -> Iterator[sqlite3.Connection]:
    """One transaction: commits on success, rolls back on any error."""
    conn = sqlite3.connect(path or db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(path: Optional[Path] = None) -> Path:
    """Create the tables if they don't exist. Safe to call on every start."""
    p = path or db_path()
    with connect(p) as conn:
        conn.executescript(SCHEMA)
        # Additive migrations for databases created by an earlier version.
        for table, column, ddl in MIGRATIONS:
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    return p


MIGRATIONS = [
    ("extractions", "doc_type", "TEXT NOT NULL DEFAULT 'supplier_invoice'"),
    ("reviews", "seconds_to_decision", "REAL"),
]


def _audit(conn: sqlite3.Connection, actor: str, action: str,
           set_id: Optional[str], extraction_id: Optional[int],
           details: dict) -> None:
    conn.execute(
        "INSERT INTO audit_log (created_at, actor, action, set_id, extraction_id,"
        " details_json) VALUES (?, ?, ?, ?, ?, ?)",
        (_now(), actor, action, set_id, extraction_id,
         json.dumps(details, ensure_ascii=False)),
    )


def log_event(actor: str, action: str, set_id: Optional[str] = None,
              extraction_id: Optional[int] = None, details: Optional[dict] = None,
              path: Optional[Path] = None) -> None:
    """Append one entry to the audit log (its own transaction)."""
    with connect(path) as conn:
        _audit(conn, actor, action, set_id, extraction_id, details or {})


def _doc_type(extraction_id: int, path: Optional[Path] = None) -> Optional[str]:
    with connect(path) as conn:
        row = conn.execute("SELECT doc_type FROM extractions WHERE id = ?",
                           (extraction_id,)).fetchone()
    return row["doc_type"] if row else None


def _authorise(user: Optional[dict], extraction_id: int) -> Optional[str]:
    """With a logged-in user: check their role may act on this document type
    and return the name to record (from the account, not from free text)."""
    if user is None:
        return None
    from src import auth  # local import: auth builds on this module
    doc_type = _doc_type(extraction_id)
    if doc_type is None:
        raise ValueError(f"unknown extraction {extraction_id}")
    return auth.require(user, f"review:{doc_type}", None, extraction_id)["display_name"]


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------

@dataclass
class ReadInfo:
    """How a document was read — the routing facts every case carries."""
    path: str                 # "cheap" | "vlm"
    confidence: float
    cost: float
    latency: float
    escalated_to_human: bool
    reason: str

    @classmethod
    def from_route(cls, r: RouteResult) -> "ReadInfo":
        return cls(r.path, r.extraction.confidence, r.cost, r.latency,
                   r.escalated_to_human, r.reason)


def save_case(case_id: str, doc_type: str, doc_id: str, party: str,
              source_format: str, fields_json: str, read: ReadInfo,
              discrepancies: list, check_name: str,
              path: Optional[Path] = None) -> int:
    """Persist one processed case of any control type (what was read + flags +
    audit entries) in a single transaction. Returns the extraction id.

    This is the reusable core: a supplier invoice and an expense report go
    through exactly the same storage, flags, human gate and audit trail."""
    with connect(path) as conn:
        cur = conn.execute(
            "INSERT INTO extractions (set_id, doc_type, invoice_id, supplier,"
            " source_format, fields_json, path, confidence, cost, latency,"
            " escalated_to_human, reason, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (case_id, doc_type, doc_id, party, source_format, fields_json,
             read.path, read.confidence, read.cost, read.latency,
             int(read.escalated_to_human), read.reason, _now()),
        )
        ext_id = cur.lastrowid

        for d in discrepancies:
            conn.execute(
                "INSERT INTO discrepancies (extraction_id, kind, ref, message,"
                " expected_json, actual_json, delta, severity)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ext_id, d.kind, d.ref, d.message,
                 json.dumps(d.expected, ensure_ascii=False),
                 json.dumps(d.actual, ensure_ascii=False), d.delta, d.severity),
            )

        _audit(conn, "agent", "extraction", case_id, ext_id, {
            "doc_type": doc_type, "path": read.path,
            "source_format": source_format, "confidence": read.confidence,
            "cost": read.cost, "latency": read.latency, "reason": read.reason,
        })
        _audit(conn, "agent", check_name, case_id, ext_id, {
            "discrepancies": len(discrepancies),
            "kinds": sorted({d.kind for d in discrepancies}),
        })
        if read.escalated_to_human:
            _audit(conn, "agent", "escalation", case_id, ext_id,
                   {"reason": read.reason})
        # The agent never approves or pays: it always hands over to a human.
        _audit(conn, "agent", "awaiting_human_review", case_id, ext_id, {})
    return ext_id


def save_processed(docset: DocumentSet, routed: RouteResult,
                   recon: ReconResult, path: Optional[Path] = None) -> int:
    """Persist one processed supplier-invoice set. Returns the extraction id."""
    inv = routed.extraction.invoice
    return save_case(docset.set_id, "supplier_invoice", inv.doc_id, inv.supplier,
                     docset.source_format, inv.model_dump_json(),
                     ReadInfo.from_route(routed), recon.discrepancies,
                     "reconciliation", path)


def process_docset(docset: DocumentSet, path: Optional[Path] = None) -> int:
    """Run the agent on a document set and persist the result.

    The check runs on what was EXTRACTED (not on the fixture), exactly as it
    would in production where the original data isn't known."""
    routed = route(docset)
    extracted = docset.model_copy(update={"invoice": routed.extraction.invoice})
    recon = reconcile(extracted)
    return save_processed(docset, routed, recon, path)


def record_review(extraction_id: int, decision: str, reviewer: str = "",
                  comment: str = "", seconds_to_decision: Optional[float] = None,
                  path: Optional[Path] = None, user: Optional[dict] = None) -> int:
    """Record the human decision and its audit entry. Returns the review id.

    `seconds_to_decision` is the measured time between the case being shown to
    the reviewer and the decision — the basis of the time-saved figures.

    With `user` (the logged-in account, as the UI always passes), the role must
    allow reviewing this document type (else auth.AccessDenied) and the
    reviewer name is taken from the account.

    Raises ValueError on a bad decision / empty reviewer, or if this extraction
    was already reviewed (decisions are final)."""
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {DECISIONS}")
    reviewer = (_authorise(user, extraction_id) or reviewer).strip()
    if not reviewer:
        raise ValueError("reviewer is required")
    with connect(path) as conn:
        row = conn.execute("SELECT set_id FROM extractions WHERE id = ?",
                           (extraction_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown extraction {extraction_id}")
        try:
            cur = conn.execute(
                "INSERT INTO reviews (extraction_id, decision, reviewer, comment,"
                " seconds_to_decision, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (extraction_id, decision, reviewer, comment.strip(),
                 None if seconds_to_decision is None else round(seconds_to_decision, 1),
                 _now()),
            )
        except sqlite3.IntegrityError as e:
            raise ValueError("this extraction has already been reviewed") from e
        n_flags = conn.execute(
            "SELECT COUNT(*) FROM discrepancies WHERE extraction_id = ?",
            (extraction_id,)).fetchone()[0]
        _audit(conn, reviewer, f"review.{decision}", row["set_id"], extraction_id,
               {"comment": comment.strip(), "open_discrepancies": n_flags,
                "seconds_to_decision": seconds_to_decision and round(seconds_to_decision, 1)})
        return cur.lastrowid


def record_handoff(extraction_id: int, actor: str, team: str, subject: str,
                   path: Optional[Path] = None, user: Optional[dict] = None) -> None:
    """Record that a follow-up was handed to another team (supplier, buyer,
    warehouse, treasury...). Nothing is sent: the hand-over is logged so the
    trail shows who passed what to whom, across teams."""
    actor = (_authorise(user, extraction_id) or actor).strip()
    if not actor:
        raise ValueError("actor is required")
    with connect(path) as conn:
        row = conn.execute("SELECT set_id FROM extractions WHERE id = ?",
                           (extraction_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown extraction {extraction_id}")
        if conn.execute("SELECT 1 FROM reviews WHERE extraction_id = ?",
                        (extraction_id,)).fetchone() is None:
            raise ValueError("hand-overs come after the human decision")
        _audit(conn, actor, "handoff", row["set_id"], extraction_id,
               {"team": team, "subject": subject})


def handoffs(extraction_id: int, path: Optional[Path] = None) -> list[dict]:
    with connect(path) as conn:
        rows = conn.execute(
            "SELECT created_at, actor, details_json FROM audit_log"
            " WHERE extraction_id = ? AND action = 'handoff' ORDER BY id",
            (extraction_id,)).fetchall()
    return [{"created_at": r["created_at"], "actor": r["actor"],
             **json.loads(r["details_json"])} for r in rows]


def decision_times(doc_type: Optional[str] = None,
                   path: Optional[Path] = None) -> list[float]:
    """Measured seconds-to-decision of every recorded review."""
    q = ("SELECT r.seconds_to_decision FROM reviews r JOIN extractions e"
         " ON e.id = r.extraction_id WHERE r.seconds_to_decision IS NOT NULL")
    args: tuple = ()
    if doc_type:
        q += " AND e.doc_type = ?"
        args = (doc_type,)
    with connect(path) as conn:
        return [r[0] for r in conn.execute(q, args).fetchall()]


def record_queue_review(user: dict, challenge: str, sample_id: str,
                        needs_change: bool, permission: str, comment: str = "",
                        path: Optional[Path] = None) -> None:
    """A reviewer's finding on a case from a prioritised queue (challenges
    05/06). Role-checked, one finding per case, audited — and it becomes a new
    label the model can learn from."""
    from src import auth
    who = auth.require(user, permission, sample_id)
    with connect(path) as conn:
        try:
            conn.execute(
                "INSERT INTO queue_reviews (challenge, sample_id, needs_change, reviewer,"
                " comment, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (challenge, sample_id, int(needs_change), who["display_name"],
                 comment.strip(), _now()))
        except sqlite3.IntegrityError as e:
            raise ValueError("ce dossier a déjà été relu") from e
        _audit(conn, who["username"], "queue.review", sample_id, None,
               {"challenge": challenge, "needs_change": bool(needs_change),
                "comment": comment.strip()})


def queue_reviews(challenge: str, path: Optional[Path] = None) -> list[dict]:
    with connect(path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM queue_reviews WHERE challenge = ? ORDER BY id", (challenge,))]


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------

def _extraction_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["fields"] = json.loads(d.pop("fields_json"))
    d["escalated_to_human"] = bool(d["escalated_to_human"])
    return d


def latest_extraction(set_id: str, path: Optional[Path] = None) -> Optional[dict]:
    with connect(path) as conn:
        row = conn.execute(
            "SELECT * FROM extractions WHERE set_id = ? ORDER BY id DESC LIMIT 1",
            (set_id,)).fetchone()
    return _extraction_dict(row) if row else None


def get_discrepancies(extraction_id: int, path: Optional[Path] = None) -> list[dict]:
    with connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM discrepancies WHERE extraction_id = ? ORDER BY id",
            (extraction_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["expected"] = json.loads(d.pop("expected_json"))
        d["actual"] = json.loads(d.pop("actual_json"))
        out.append(d)
    return out


def get_review(extraction_id: int, path: Optional[Path] = None) -> Optional[dict]:
    with connect(path) as conn:
        row = conn.execute("SELECT * FROM reviews WHERE extraction_id = ?",
                           (extraction_id,)).fetchone()
    return dict(row) if row else None


def audit_trail(set_id: Optional[str] = None,
                path: Optional[Path] = None) -> list[dict]:
    q = "SELECT * FROM audit_log"
    args: tuple = ()
    if set_id is not None:
        q += " WHERE set_id = ?"
        args = (set_id,)
    with connect(path) as conn:
        rows = conn.execute(q + " ORDER BY id", args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["details"] = json.loads(d.pop("details_json"))
        out.append(d)
    return out
