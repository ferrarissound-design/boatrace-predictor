import datetime as dt
import json

import pytest

from boatrace import audit, daily, monitor
from conftest import at, before, odds_table, DATE


def test_uncertainty():
    assert audit.uncertainty([1., 0], [])["spread"] is None
    assert audit.uncertainty([.5, .5, 0], [[.2, .8, 0]]) == dict(
        entropy=1., boat=1, models=2, spread=.3)


def test_timed_risk_and_concentration():
    rows = [(DATE, time, 4, i, n, paid, hit) for i, (time, n, paid, hit) in enumerate([
        ("10:45", 2, 0, False), ("10:00", 1, 300, True), ("10:10", 0, 0, False),
        ("10:15", 2, 120, True), ("10:30", 1, 0, False)])]
    rows.append(("2026-12-07", "", 1, 1, 1, 1000, True))
    s = monitor.summary(rows)
    assert s["timed"] == 4 and s["streak"] == 3 and s["misses"] == 2
    assert s["drawdown"] == 380 and s["deficit"] == 180
    assert s["groups"]["weekday"]["日"] == [6, 420]
    assert s["without_day"] == s["without_venue"] == 70


def test_fallback_for_degradation_and_outlier():
    end = dt.date(2026, 12, 14)
    days = {}
    for offset in range(1, 8):
        days[end-dt.timedelta(days=offset)] = [
            dict(j=j, verified=True, published_trial={name: [15, 1800, 2., 30, True] for name in monitor.METHODS})
            for j in [1, 2]]

    def decide():
        report = dict(active=True, adaptive=dict(active=True))
        monitor.guard(days, end, report)
        return report["method"]

    assert decide() == "adaptive"
    latest = days[end-dt.timedelta(days=1)][0]
    latest["published_trial"]["adaptive"][2] = 5
    assert decide() == "calibrated"
    latest["published_trial"]["calibrated"][2] = 6
    assert decide() == "base"
    for day, races in days.items():
        for r in races:
            for model in monitor.METHODS:
                r["published_trial"][model][:3] = [15, 10000 if r["j"] == 1 else 900, 2.]
    assert decide() == "base"


def test_archive_chain_and_forward_score(env):
    first = daily.run(at("07:00"))
    path = env.data / "audit" / (DATE + ".jsonl")
    original = path.read_bytes()
    assert len(original.splitlines()) == 3
    assert daily.run(at("07:30"))["audit_head"] == first["audit_head"]
    env.before[4, 1] = before()
    env.odds[4, 1] = odds_table()
    today = daily.run(at("09:45"))
    assert not daily.errors
    assert path.read_bytes().startswith(original)
    assert today["audit_head"] != first["audit_head"]
    pending = daily.compact(today)
    env.k_text = "K"
    assert daily.settle_day(pending)
    day = daily.jload(env.data / "history" / (DATE[:7]+".json"))["days"][DATE]
    assert day["audit_head"] == today["audit_head"]
    assert day["list"][0]["verified"]
    assert set(day["list"][0]["trial_v1"]) == set(monitor.METHODS)
    pending["races"][0]["pre"]["win"] = ["9"]
    assert not daily.settle_day(pending)
    path.write_bytes(original)
    with pytest.raises(ValueError):
        audit.read(path.parent, today)


def test_archive_tampering_and_late_update(env):
    today = daily.run(at("07:00"))
    pending = daily.compact(today)
    folder = env.data / "audit"
    pending["races"][0]["live_at"] = at("09:59").isoformat()
    head, late = audit.append(folder, pending, at("10:00"))
    assert late == [[4, 1]] and head == today["audit_head"]
    pending["audit_late"] = late
    assert (4, 1) not in audit.verify(folder, pending)
    path = folder / (DATE + ".jsonl")
    lines = path.read_text().splitlines()
    item = json.loads(lines[0])
    item["prediction"]["pre"]["win"] = ["9"]
    lines[0] = audit.encode(item)
    path.write_text("\n".join(lines))
    with pytest.raises(ValueError):
        audit.verify(folder, pending)
