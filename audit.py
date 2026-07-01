"""
Structured audit log backed by SQLite.

Every attribution decision and every appeal is recorded as a structured row. The
`GET /log` endpoint reads these back as JSON. SQLite is used (over flat JSON) so
concurrent requests under rate-limit testing don't corrupt the file and so we can
query by content_id for appeals.
"""

import sqlite3
import json
import os
import threading

_DB_PATH = os.environ.get("AUDIT_DB_PATH", os.path.join(os.path.dirname(__file__), "audit_log.db"))
_lock = threading.Lock()


def _connect():
    conn = sqlite3.connect(_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _lock, _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,          -- 'classification' | 'appeal'
                content_id TEXT NOT NULL,
                creator_id TEXT,
                timestamp TEXT NOT NULL,
                attribution TEXT,                  -- verdict
                confidence REAL,
                llm_score REAL,
                stylo_score REAL,
                signals_used TEXT,                 -- JSON list
                status TEXT,                       -- classified | under_review
                label_variant TEXT,
                appeal_reasoning TEXT,
                detail TEXT                         -- JSON blob of everything else
            )
            """
        )
        conn.commit()


def record_classification(entry):
    """entry: dict already containing the scored result + metadata."""
    with _lock, _connect() as conn:
        conn.execute(
            """INSERT INTO audit
               (event_type, content_id, creator_id, timestamp, attribution,
                confidence, llm_score, stylo_score, signals_used, status,
                label_variant, appeal_reasoning, detail)
               VALUES ('classification', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)""",
            (
                entry["content_id"],
                entry.get("creator_id"),
                entry["timestamp"],
                entry["attribution"],
                entry["confidence"],
                entry["llm_score"],
                entry["stylo_score"],
                json.dumps(entry.get("signals_used", [])),
                entry.get("status", "classified"),
                entry.get("label_variant"),
                json.dumps(entry.get("detail", {})),
            ),
        )
        conn.commit()


def record_appeal(content_id, creator_reasoning, timestamp):
    """Log an appeal and flip the latest classification for this content to review.

    Returns the original classification row (as dict) or None if content not found.
    """
    with _lock, _connect() as conn:
        row = conn.execute(
            """SELECT * FROM audit WHERE content_id = ? AND event_type='classification'
               ORDER BY id DESC LIMIT 1""",
            (content_id,),
        ).fetchone()
        if row is None:
            return None

        # Update the original classification status to under_review.
        conn.execute(
            "UPDATE audit SET status='under_review' WHERE id = ?",
            (row["id"],),
        )
        # Insert a distinct appeal event that references the original decision.
        conn.execute(
            """INSERT INTO audit
               (event_type, content_id, creator_id, timestamp, attribution,
                confidence, llm_score, stylo_score, signals_used, status,
                label_variant, appeal_reasoning, detail)
               VALUES ('appeal', ?, ?, ?, ?, ?, ?, ?, ?, 'under_review', ?, ?, ?)""",
            (
                content_id,
                row["creator_id"],
                timestamp,
                row["attribution"],
                row["confidence"],
                row["llm_score"],
                row["stylo_score"],
                row["signals_used"],
                row["label_variant"],
                creator_reasoning,
                json.dumps({"references_classification_id": row["id"]}),
            ),
        )
        conn.commit()
        return _row_to_dict(row)


def _row_to_dict(row):
    d = dict(row)
    for k in ("signals_used", "detail"):
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except (json.JSONDecodeError, TypeError):
                pass
    return d


def get_log(limit=50):
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_status(content_id):
    with _lock, _connect() as conn:
        row = conn.execute(
            """SELECT status FROM audit WHERE content_id = ?
               ORDER BY id DESC LIMIT 1""",
            (content_id,),
        ).fetchone()
    return row["status"] if row else None


def get_appeal_queue():
    """Rows a human reviewer would see: content currently under review."""
    with _lock, _connect() as conn:
        rows = conn.execute(
            """SELECT * FROM audit WHERE event_type='appeal'
               ORDER BY id DESC"""
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def summary_stats():
    """For the analytics dashboard stretch feature."""
    with _lock, _connect() as conn:
        classifications = conn.execute(
            "SELECT attribution, confidence FROM audit WHERE event_type='classification'"
        ).fetchall()
        n_appeals = conn.execute(
            "SELECT COUNT(*) c FROM audit WHERE event_type='appeal'"
        ).fetchone()["c"]

    total = len(classifications)
    counts = {"likely_ai": 0, "likely_human": 0, "uncertain": 0}
    conf_sum = 0.0
    for r in classifications:
        counts[r["attribution"]] = counts.get(r["attribution"], 0) + 1
        conf_sum += r["confidence"] or 0
    return {
        "total_classifications": total,
        "verdict_breakdown": counts,
        "ai_vs_human_ratio": (
            round(counts["likely_ai"] / max(1, counts["likely_human"]), 3)
        ),
        "total_appeals": n_appeals,
        "appeal_rate": round(n_appeals / total, 3) if total else 0.0,
        "avg_confidence": round(conf_sum / total, 3) if total else 0.0,
    }
