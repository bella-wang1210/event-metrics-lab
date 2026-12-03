import os
from datetime import datetime, timezone
from fastapi import FastAPI, HTTPException
from pydantic import AwareDatetime
from .core import Conflict, Event, Store, stamp


def create_app(db_path=None, clock=None):
    store = Store(db_path or os.getenv("EVENT_DB", "events.db"))
    now = clock or (lambda: datetime.now(timezone.utc))
    app = FastAPI(title="Event Metrics Lab", version="0.1.0")
    app.state.store = store

    @app.post("/events")
    def ingest(event: Event):
        try:
            return store.ingest(event, now())
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/metrics")
    def metrics(cutoff: AwareDatetime, known_at: AwareDatetime | None = None):
        observed = now()
        knowledge = known_at or observed
        if cutoff > observed or knowledge > observed:
            raise HTTPException(422, "cutoff and known_at cannot be in the future")
        return {"cutoff": stamp(cutoff), "known_at": stamp(knowledge),
                "rows": store.report(cutoff, knowledge)}

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app
