"""Generate fixtures, replay through HTTP, and render all README numbers."""
import argparse
import json
import random
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi.testclient import TestClient
from .api import create_app
from .reference import recompute

BASE = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
CUTOFF = datetime(2026, 1, 9, tzinfo=timezone.utc)
FINAL = datetime(2026, 1, 12, tzinfo=timezone.utc)
SEED = 73
PERMUTATIONS = 32
ROOT = Path(__file__).resolve().parents[1]


def synthetic():
    events = []
    for i in range(12):
        user = f"user-{i:02d}"
        def add(kind, when, suffix=""):
            events.append(dict(event_id=f"{user}-{kind}{suffix}", user_id=user,
                event_type=kind, occurred_at=when.isoformat(),
                channel=("organic" if i < 6 else "paid") if kind == "signup" else None))
        add("signup", BASE)
        if (i < 6 and i % 3 != 2) or (i >= 6 and i % 2 == 0):
            add("goal_created", BASE + timedelta(hours=2))
        if (i < 6 and i % 2 == 0) or (i >= 6 and i % 3 == 0):
            add("return", BASE + timedelta(days=7))
        add("return", BASE + timedelta(days=6), "-d6")
    return events


def schedules():
    ordered = sorted(synthetic(), key=lambda e: (e["occurred_at"], e["event_id"]))
    def delivery(event, received):
        return {**event, "received_at": received.isoformat()}
    normal = [delivery(e, datetime.fromisoformat(e["occurred_at"]) + timedelta(minutes=1)) for e in ordered]
    shuffled = ordered[:]
    random.Random(SEED).shuffle(shuffled)
    out_of_order = [delivery(e, CUTOFF + timedelta(seconds=i)) for i, e in enumerate(shuffled)]
    duplicates = []
    for e in normal:
        duplicates.extend([e, {**e, "received_at": (datetime.fromisoformat(e["received_at"]) + timedelta(seconds=1)).isoformat()}])
    late_ids = {"user-00-goal_created", "user-00-return"}
    late = [e for e in normal if e["event_id"] not in late_ids]
    late += [delivery(next(e for e in ordered if e["event_id"] == ident), CUTOFF + timedelta(days=j+1))
             for j, ident in enumerate(sorted(late_ids))]
    return {"ordered": normal, "duplicates": duplicates, "out_of_order": out_of_order, "late": late}


def replay(deliveries, path):
    clock = [BASE]
    app = create_app(path, clock=lambda: clock[0])
    snapshots = []
    statuses = []
    with TestClient(app) as client:
        for row in deliveries:
            clock[0] = datetime.fromisoformat(row["received_at"])
            response = client.post("/events", json={k:v for k,v in row.items() if k != "received_at"})
            assert response.status_code == 200, response.text
            statuses.append(response.json()["status"])
            if clock[0] >= CUTOFF:
                snapshots.append({"received_at": row["received_at"], "event_id": row["event_id"],
                                  "rows": app.state.store.report(CUTOFF, clock[0])})
        clock[0] = FINAL
        result = client.get("/metrics", params={"cutoff": CUTOFF.isoformat()}).json()["rows"]
    expected = recompute(deliveries, CUTOFF, FINAL)
    assert result == expected
    return dict(rows=result, accepted=statuses.count("accepted"), duplicates=statuses.count("duplicate"),
                snapshots=snapshots), app.state.store


def generate():
    datasets = schedules()
    results = {}
    with tempfile.TemporaryDirectory() as temp:
        for name, rows in datasets.items():
            results[name], store = replay(rows, Path(temp)/f"{name}.db")
            assert results[name]["rows"] == results["ordered"]["rows"]
            if name == "late":
                before = store.report(CUTOFF, CUTOFF)
                assert before == recompute(rows, CUTOFF, CUTOFF)
                timeline = [{"received_at": CUTOFF.isoformat(), "event_id": "initial report", "rows": before}] + results[name]["snapshots"]
        for seed in range(PERMUTATIONS):
            events = synthetic()
            random.Random(seed).shuffle(events)
            deliveries = [{**e, "received_at": (CUTOFF + timedelta(seconds=i)).isoformat()} for i,e in enumerate(events)]
            result, _ = replay(deliveries, Path(temp)/f"random-{seed}.db")
            assert result["rows"] == results["ordered"]["rows"]
    rendered = {}
    for name, rows in datasets.items():
        rendered[f"data/{name}.jsonl"] = "".join(json.dumps(e, sort_keys=True)+"\n" for e in rows)
    rendered["docs/results.json"] = json.dumps(dict(cutoff=CUTOFF.isoformat(), permutations=PERMUTATIONS,
        scenarios=results, timeline=timeline), indent=2, sort_keys=True)+"\n"
    table = "| Scenario | Deliveries | Accepted | Duplicates | Matches offline |\n|---|---:|---:|---:|---|\n"
    for name,result in results.items():
        table += f"| {name} | {len(datasets[name])} | {result['accepted']} | {result['duplicates']} | yes |\n"
    metrics = "| Channel | Signups | Activated / eligible | Activation | D7 retained / eligible | D7 retention |\n|---|---:|---:|---:|---:|---:|\n"
    for r in results["ordered"]["rows"]:
        metrics += f"| {r['channel']} | {r['signups']} | {r['activated']} / {r['activation_eligible']} | {r['activation_rate']:.2%} | {r['retained']} / {r['d7_eligible']} | {r['d7_retention']:.2%} |\n"
    history = "| Received / report time (UTC) | New information | Organic activation | Organic D7 |\n|---|---|---:|---:|\n"
    for item in timeline:
        r = next(r for r in item["rows"] if r["channel"] == "organic")
        history += f"| {item['received_at']} | {item['event_id']} | {r['activated']}/{r['activation_eligible']} ({r['activation_rate']:.2%}) | {r['retained']}/{r['d7_eligible']} ({r['d7_retention']:.2%}) |\n"
    rendered['README.md'] = (ROOT/'docs/README.template.md').read_text().replace('{{SCENARIOS}}',table).replace('{{METRICS}}',metrics).replace('{{TIMELINE}}',history).replace('{{PERMUTATIONS}}',str(PERMUTATIONS)).replace('{{BASE}}',BASE.isoformat()).replace('{{CUTOFF}}',CUTOFF.isoformat()).replace('{{GOAL}}',(BASE+timedelta(hours=2)).isoformat()).replace('{{RETURN}}',(BASE+timedelta(days=7)).isoformat())
    return rendered


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true', help='Fail if committed artifacts differ from recomputation')
    args = parser.parse_args()
    for name, content in generate().items():
        path = ROOT/name
        if args.check:
            assert path.read_text() == content, f"stale generated artifact: {name}"
        else:
            path.write_text(content)
    print('All scenarios and arrival permutations match the independent offline reference.')

if __name__ == '__main__':
    main()
