from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from itertools import permutations
import pytest
from fastapi.testclient import TestClient
from event_metrics.api import create_app
from event_metrics.core import Event, Store, Conflict
from event_metrics.demo import BASE, CUTOFF, FINAL, generate, replay, schedules
from event_metrics.reference import recompute


def event(ident='signup', kind='signup', when=BASE, channel='organic'):
    return Event(event_id=ident, user_id='u', event_type=kind, occurred_at=when,
                 channel=channel if kind == 'signup' else None)


def test_generated_files_are_current():
    from event_metrics.demo import ROOT
    for name, text in generate().items():
        assert (ROOT/name).read_text() == text


def test_late_report_preserves_old_knowledge(tmp_path):
    result, store = replay(schedules()['late'], tmp_path/'late.db')
    original = store.report(CUTOFF, CUTOFF)
    assert original != result['rows']
    assert original == recompute(schedules()['late'], CUTOFF, CUTOFF)
    assert result['rows'] == recompute(schedules()['ordered'], CUTOFF, FINAL)


@pytest.mark.parametrize('offset,qualifies', [(-1,False),(0,True),(86400000000-1,True),(86400000000,False)])
def test_activation_microsecond_boundaries(tmp_path, offset, qualifies):
    store = Store(tmp_path/'a.db')
    signup = BASE + timedelta(microseconds=123456)
    store.ingest(event(when=signup), FINAL)
    store.ingest(event('g','goal_created',signup+timedelta(microseconds=offset)), FINAL)
    row = store.report(CUTOFF, FINAL)[0]
    assert row['activated'] == int(qualifies)
    assert store.report(CUTOFF, FINAL) == recompute(store.events(), CUTOFF, FINAL)


@pytest.mark.parametrize('offset,qualifies', [(-1,False),(0,True),(86400000000-1,True),(86400000000,False)])
def test_d7_calendar_boundaries(tmp_path, offset, qualifies):
    store = Store(tmp_path/'d.db')
    start = BASE.replace(hour=0)+timedelta(days=7)
    store.ingest(event(), FINAL)
    store.ingest(event('r','return',start+timedelta(microseconds=offset)), FINAL)
    row = store.report(CUTOFF+timedelta(days=1), FINAL)[0]
    assert row['retained'] == int(qualifies)
    assert store.report(CUTOFF, FINAL) == recompute(store.events(), CUTOFF, FINAL)


def test_maturity_and_zero_denominators(tmp_path):
    store = Store(tmp_path/'m.db')
    store.ingest(event(), BASE)
    store.ingest(event('g','goal_created',BASE), BASE)
    assert store.report(BASE, FINAL) == []
    row = store.report(BASE+timedelta(hours=23), FINAL)[0]
    assert row['activation_rate'] is None and row['d7_retention'] is None
    assert row['activated'] == row['retained'] == 0
    assert store.report(BASE+timedelta(days=1), FINAL)[0]['activation_rate'] == 1
    assert store.report(CUTOFF-timedelta(microseconds=1), FINAL)[0]['d7_eligible'] == 0
    assert store.report(CUTOFF, FINAL)[0]['d7_eligible'] == 1


def test_late_signup_moves_attribution_and_orphans(tmp_path):
    events = [event('later',when=BASE+timedelta(days=1),channel='paid'),
              event('earlier',when=BASE,channel='organic'),
              event('g','goal_created',BASE+timedelta(hours=1))]
    expected = None
    for i, ordering in enumerate(permutations(events)):
        store = Store(tmp_path/f'{i}.db')
        for j,e in enumerate(ordering):
            store.ingest(e, FINAL+timedelta(seconds=j))
        rows = store.report(CUTOFF, FINAL+timedelta(days=1))
        assert rows == recompute(store.events(), CUTOFF, FINAL+timedelta(days=1))
        expected = rows if expected is None else expected
        assert rows == expected
        assert rows[0]['channel'] == 'organic' and rows[0]['activated'] == 1
    orphan = Store(tmp_path/'orphan.db')
    orphan.ingest(events[2], FINAL)
    assert orphan.report(CUTOFF, FINAL) == []
    orphan.ingest(events[0], FINAL+timedelta(seconds=1))
    assert orphan.report(CUTOFF, FINAL+timedelta(seconds=1))[0]['channel'] == 'paid'
    orphan.ingest(events[1], FINAL+timedelta(seconds=2))
    assert orphan.report(CUTOFF, FINAL+timedelta(seconds=2))[0]['channel'] == 'organic'


def test_tied_signup_uses_id_not_arrival(tmp_path):
    for i, order in enumerate(permutations([event('b',channel='paid'),event('a')])):
        store = Store(tmp_path/f'tie{i}.db')
        for e in order:
            store.ingest(e, FINAL)
        assert store.report(CUTOFF,FINAL)[0]['channel'] == 'organic'


def test_concurrent_retries_and_conflict(tmp_path):
    store = Store(tmp_path/'race.db')
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(lambda _: store.ingest(event(), FINAL)['status'], range(20)))
    assert statuses.count('accepted') == 1
    assert len(store.events()) == 1
    with pytest.raises(Conflict):
        store.ingest(event(channel='paid'), FINAL)
    assert Store(tmp_path/'race.db').events() == store.events()


def test_http_validation_and_idempotency(tmp_path):
    client = TestClient(create_app(tmp_path/'api.db', clock=lambda: FINAL))
    payload = event().model_dump(mode='json')
    first = client.post('/events',json=payload)
    assert first.status_code == 200
    assert {'event_id','occurred_at','received_at'} <= first.json()['event'].keys()
    duplicate = client.post('/events',json=payload).json()
    assert duplicate['status'] == 'duplicate' and duplicate['event'] == first.json()['event']
    assert client.post('/events',json={**payload,'channel':'paid'}).status_code == 409
    for mutation in [dict(occurred_at='2026-01-01T10:00:00'), dict(received_at=FINAL.isoformat()),
                     dict(channel=None),dict(event_type='unknown'),dict(event_id=''),
                     dict(occurred_at=(FINAL+timedelta(days=1)).isoformat())]:
        assert client.post('/events',json={**payload,**mutation}).status_code == 422
    shifted = {**payload, 'occurred_at': '2026-01-01T02:00:00-08:00'}
    assert client.post('/events',json=shifted).json()['status'] == 'duplicate'
    assert client.get('/metrics',params={'cutoff':'2026-01-09'}).status_code == 422
    assert client.get('/metrics',params={'cutoff':(FINAL+timedelta(days=1)).isoformat()}).status_code == 422
    assert client.get('/metrics',params={'cutoff':CUTOFF.isoformat(),'known_at':(FINAL+timedelta(days=1)).isoformat()}).status_code == 422
    assert client.get('/health').json() == {'status':'ok'}


def test_repeated_behaviors_count_users_once(tmp_path):
    store = Store(tmp_path/'users.db')
    store.ingest(event(), FINAL)
    for i in range(5):
        store.ingest(event(f'g{i}','goal_created',BASE), FINAL)
        store.ingest(event(f'r{i}','return',BASE+timedelta(days=7)), FINAL)
    row = store.report(CUTOFF,FINAL)[0]
    assert row['activated'] == row['retained'] == row['signups'] == 1
