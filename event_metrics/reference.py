"""Independent offline full recomputation; no SQL or production aggregation helpers."""
from datetime import datetime, timedelta, timezone


def recompute(events, cutoff, known_at):
    unique = {}
    for event in events:
        old = unique.get(event["event_id"])
        if old and any(old[k] != event[k] for k in ("user_id", "event_type", "occurred_at", "channel")):
            raise ValueError("conflicting event_id")
        if old is None or event["received_at"] < old["received_at"]:
            unique[event["event_id"]] = event
    visible = [e for e in unique.values() if datetime.fromisoformat(e["received_at"]) <= known_at
               and datetime.fromisoformat(e["occurred_at"]) < cutoff]
    users = {}
    for event in visible:
        users.setdefault(event["user_id"], []).append(event)
    groups = {}
    for history in users.values():
        registrations = [e for e in history if e["event_type"] == "signup"]
        if not registrations:
            continue
        signup = min(registrations, key=lambda e: (e["occurred_at"], e["event_id"]))
        start = datetime.fromisoformat(signup["occurred_at"]).astimezone(timezone.utc)
        key = (start.date().isoformat(), signup["channel"])
        row = groups.setdefault(key, dict(cohort_date=key[0], channel=key[1], signups=0,
            activation_eligible=0, activated=0, d7_eligible=0, retained=0))
        row["signups"] += 1
        if cutoff >= start + timedelta(days=1):
            row["activation_eligible"] += 1
            row["activated"] += int(any(e["event_type"] == "goal_created" and
                start <= datetime.fromisoformat(e["occurred_at"]) < start + timedelta(days=1) for e in history))
        if cutoff.astimezone(timezone.utc).date() >= start.date() + timedelta(days=8):
            row["d7_eligible"] += 1
            row["retained"] += int(any(e["event_type"] == "return" and
                datetime.fromisoformat(e["occurred_at"]).astimezone(timezone.utc).date() == start.date() + timedelta(days=7)
                for e in history))
    for row in groups.values():
        row["activation_rate"] = row["activated"] / row["activation_eligible"] if row["activation_eligible"] else None
        row["d7_retention"] = row["retained"] / row["d7_eligible"] if row["d7_eligible"] else None
    return [groups[key] for key in sorted(groups)]
