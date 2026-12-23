"""SQLite state: proposals, the reviewer's decisions, runs, and an audit log of
every write sent to the CRM. This file is what makes re-runs safe.

Proposal statuses
  pending     waiting for a reviewer
  applying    approved, write in progress (claimed, so a double-click cannot write twice)
  applied     approved, written to the CRM and read back   (a decision: never re-proposed)
  rejected    reviewer said no                              (a decision: never re-proposed,
              unless the reviewer reopens it by hand from the History page)
  failed      approved, but the CRM write failed; can be retried
  stale       the CRM changed after the proposal was made; refused at approval
  superseded  a later run no longer produces this finding
"""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DECIDED = ("applied", "rejected")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, status TEXT, stats TEXT);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY, fingerprint TEXT UNIQUE, kind TEXT, title TEXT, confidence TEXT,
    location_slug TEXT, account_id TEXT, payload TEXT, status TEXT,
    first_run INTEGER, last_run INTEGER, created_at TEXT,
    decided_at TEXT, decided_by TEXT, decision_note TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, at TEXT, proposal_id INTEGER, method TEXT, path TEXT,
    request TEXT, status_code INTEGER, response TEXT);
"""


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ---- runs ------------------------------------------------------------
    def start_run(self):
        cur = self.db.execute("INSERT INTO runs (started_at, status) VALUES (?, 'running')", (now(),))
        self.db.commit()
        return cur.lastrowid

    def finish_run(self, run_id, status, stats):
        self.db.execute("UPDATE runs SET finished_at=?, status=?, stats=? WHERE id=?",
                        (now(), status, json.dumps(stats), run_id))
        self.db.commit()

    def last_run(self, status=None):
        sql = "SELECT * FROM runs" + (" WHERE status=?" if status else "") + " ORDER BY id DESC LIMIT 1"
        row = self.db.execute(sql, (status,) if status else ()).fetchone()
        return self._run(row)

    @staticmethod
    def _run(row):
        if not row:
            return None
        run = dict(row)
        run["stats"] = json.loads(run["stats"]) if run["stats"] else {}
        return run

    # ---- proposals -------------------------------------------------------
    def save_proposals(self, run_id, proposals):
        """Insert new findings; never touch decided ones. Returns counts."""
        counts = {"new": 0, "still_pending": 0, "already_decided": 0, "reopened": 0, "superseded": 0}
        for p in proposals:
            row = self.db.execute("SELECT id, status FROM proposals WHERE fingerprint=?", (p["fingerprint"],)).fetchone()
            payload = json.dumps(p)
            if row is None:
                self.db.execute(
                    "INSERT INTO proposals (fingerprint, kind, title, confidence, location_slug, account_id, payload,"
                    " status, first_run, last_run, created_at) VALUES (?,?,?,?,?,?,?,'pending',?,?,?)",
                    (p["fingerprint"], p["kind"], p["title"], p["confidence"], p["location_slug"], p["account_id"],
                     payload, run_id, run_id, now()))
                counts["new"] += 1
            elif row["status"] in DECIDED:
                self.db.execute("UPDATE proposals SET last_run=? WHERE id=?", (run_id, row["id"]))
                counts["already_decided"] += 1
            elif row["status"] == "applying":
                pass  # a reviewer's write is in flight; leave it alone
            elif row["status"] in ("stale", "superseded"):
                # Not a human decision. The finding is back, so it goes back in the queue with fresh evidence.
                self.db.execute("UPDATE proposals SET status='pending', payload=?, last_run=?, result=NULL WHERE id=?",
                                (payload, run_id, row["id"]))
                counts["reopened"] += 1
            else:  # pending or failed: refresh the evidence, keep the status
                self.db.execute("UPDATE proposals SET payload=?, last_run=?, title=?, confidence=? WHERE id=?",
                                (payload, run_id, p["title"], p["confidence"], row["id"]))
                counts["still_pending"] += 1
        # Pending items this run did not produce are no longer true: withdraw them.
        cur = self.db.execute("UPDATE proposals SET status='superseded' WHERE status IN ('pending', 'stale', 'failed') AND last_run<?", (run_id,))
        counts["superseded"] = cur.rowcount
        self.db.commit()
        return counts

    def proposals(self, statuses):
        marks = ",".join("?" * len(statuses))
        rows = self.db.execute(
            f"SELECT * FROM proposals WHERE status IN ({marks}) ORDER BY COALESCE(location_slug, 'zzz'), id", tuple(statuses)).fetchall()
        return [self._proposal(r) for r in rows]

    def proposal(self, proposal_id):
        row = self.db.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        return self._proposal(row) if row else None

    @staticmethod
    def _proposal(row):
        p = dict(row)
        p["payload"] = json.loads(p["payload"])
        p["result"] = json.loads(p["result"]) if p["result"] else {}
        return p

    def set_status(self, proposal_id, status, by="", note="", result=None):
        self.db.execute(
            "UPDATE proposals SET status=?, decided_at=?, decided_by=?, decision_note=?, result=COALESCE(?, result) WHERE id=?",
            (status, now(), by, note, json.dumps(result) if result is not None else None, proposal_id))
        self.db.commit()

    def claim(self, proposal_id, open_statuses):
        """Atomically take a proposal for writing. False if someone already did."""
        marks = ",".join("?" * len(open_statuses))
        cur = self.db.execute(f"UPDATE proposals SET status='applying' WHERE id=? AND status IN ({marks})",
                              (proposal_id, *open_statuses))
        self.db.commit()
        return cur.rowcount == 1

    def recover_interrupted(self):
        """A write that never reported back (app closed mid-write) becomes retryable."""
        self.db.execute("UPDATE proposals SET status='failed', decision_note="
                        "'Interrupted before the write finished. Retry is safe: it checks the CRM first.'"
                        " WHERE status='applying'")
        self.db.commit()

    def reopen(self, proposal_id):
        cur = self.db.execute("UPDATE proposals SET status='pending', decided_at=NULL, decided_by=NULL,"
                              " decision_note=NULL, result=NULL WHERE id=? AND status IN ('rejected', 'applied')", (proposal_id,))
        self.db.commit()
        return cur.rowcount == 1

    def save_result(self, proposal_id, result):
        self.db.execute("UPDATE proposals SET result=? WHERE id=?", (json.dumps(result), proposal_id))
        self.db.commit()

    def counts(self):
        return {r["status"]: r["n"] for r in self.db.execute("SELECT status, COUNT(*) n FROM proposals GROUP BY status")}

    # ---- audit -----------------------------------------------------------
    def audit(self, proposal_id, method, path, request, status_code, response):
        self.db.execute("INSERT INTO audit (at, proposal_id, method, path, request, status_code, response) VALUES (?,?,?,?,?,?,?)",
                        (now(), proposal_id, method, path, json.dumps(request), status_code, json.dumps(response)))
        self.db.commit()

    def audit_log(self, limit=200):
        rows = self.db.execute(
            "SELECT audit.*, proposals.title FROM audit LEFT JOIN proposals ON proposals.id = audit.proposal_id"
            " ORDER BY audit.id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
