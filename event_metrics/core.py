"""Immutable event log and SQL reports. All persisted timestamps are UTC."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, AwareDatetime, model_validator


def stamp(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("timezone required")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(min_length=1, max_length=128)
    user_id: str = Field(min_length=1, max_length=128)
    event_type: Literal["signup", "goal_created", "return"]
    occurred_at: AwareDatetime
    channel: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def channel_rule(self):
        if (self.event_type == "signup") != (self.channel is not None):
            raise ValueError("channel is required only on signup")
        return self


class Conflict(Exception):
    pass


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS events (
                event_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                event_type TEXT NOT NULL, occurred_at TEXT NOT NULL,
                channel TEXT, received_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS user_time ON events(user_id, occurred_at);
            CREATE INDEX IF NOT EXISTS reception ON events(received_at);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def ingest(self, event: Event, received_at: datetime):
        occurred, received = stamp(event.occurred_at), stamp(received_at)
        if occurred > received:
            raise ValueError("occurred_at cannot be after received_at")
        values = (event.event_id, event.user_id, event.event_type, occurred, event.channel)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM events WHERE event_id=?", (event.event_id,)).fetchone()
            if old:
                if tuple(old)[:5] != values:
                    raise Conflict("event_id already exists with different payload")
                return {"status": "duplicate", "event": dict(old)}
            db.execute("INSERT INTO events VALUES (?,?,?,?,?,?)", (*values, received))
            return {"status": "accepted", "event": dict(db.execute(
                "SELECT * FROM events WHERE event_id=?", (event.event_id,)).fetchone())}

    def events(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM events ORDER BY event_id")]

    def report(self, cutoff: datetime, known_at: datetime):
        # Recompute from the ledger: no stale counter or irreversible watermark.
        with self.connect() as db:
            rows = db.execute("""
            WITH visible AS (
              SELECT * FROM events WHERE received_at <= :known AND occurred_at < :cutoff
            ), ranked AS (
              SELECT *, ROW_NUMBER() OVER(PARTITION BY user_id ORDER BY occurred_at,event_id) AS n
              FROM visible WHERE event_type='signup'
            ), users AS (
              SELECT s.*, substr(s.occurred_at,1,10) AS cohort_date,
                EXISTS(SELECT 1 FROM visible g WHERE g.user_id=s.user_id
                  AND g.event_type='goal_created' AND g.occurred_at>=s.occurred_at
                  AND g.occurred_at < (date(substr(s.occurred_at,1,10),'+1 day') || substr(s.occurred_at,11))) AS activated,
                EXISTS(SELECT 1 FROM visible r WHERE r.user_id=s.user_id
                  AND r.event_type='return'
                  AND substr(r.occurred_at,1,10)=date(substr(s.occurred_at,1,10),'+7 days')) AS retained,
                (:cutoff >= (date(substr(s.occurred_at,1,10),'+1 day') || substr(s.occurred_at,11))) AS activation_eligible,
                (substr(:cutoff,1,10) >= date(substr(s.occurred_at,1,10),'+8 days')) AS d7_eligible
              FROM ranked s WHERE n=1
            )
            SELECT cohort_date, channel, COUNT(*) AS signups,
              SUM(activation_eligible) AS activation_eligible,
              SUM(activated * activation_eligible) AS activated,
              SUM(d7_eligible) AS d7_eligible,
              SUM(retained * d7_eligible) AS retained
            FROM users GROUP BY cohort_date,channel ORDER BY cohort_date,channel
            """, {"known": stamp(known_at), "cutoff": stamp(cutoff)}).fetchall()
        result = [dict(r) for r in rows]
        for row in result:
            row["activation_rate"] = row["activated"] / row["activation_eligible"] if row["activation_eligible"] else None
            row["d7_retention"] = row["retained"] / row["d7_eligible"] if row["d7_eligible"] else None
        return result
