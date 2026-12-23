import json

import pytest

from boatrace import motor, refresh
from boatrace.compare_features import prepare
from boatrace.config import DATA
from test_compare_features import synth


def test_split_counts_observed_new_days_only():
    days = ["01", "02", "04", "05", "06", "07", "08", "08"]
    assert refresh.split_day(days, "02") is None
    assert refresh.split_day(days, "01") == "06"


def test_gate_requires_unseen_races_and_no_regression():
    old = dict(first_hits=150, hits=100, roi_pct=82, log_loss=3.2)
    new = dict(old, log_loss=3.1)
    metrics = dict(current=old, candidate=new)
    assert refresh.accept(300, metrics)
    assert not refresh.accept(299, metrics)
    for change in (dict(first_hits=149), dict(hits=99), dict(roi_pct=81), dict(log_loss=3.2)):
        assert not refresh.accept(300, dict(metrics, candidate=dict(new, **change)))


@pytest.mark.parametrize("kind", ["pre", "live"])
def test_compare_identical_deployed_models(kind):
    def read(name):
        return json.loads((DATA / (name + ".json")).read_text())

    races, e = synth(days=10)
    e = prepare(races, e)
    e["motor_no"] = e.waku
    table, _ = motor.windows(motor.daily_stats(e))
    m = read("gbm_" + kind)
    history = refresh.course_history(e)
    if kind == "live":
        history["earlier_podium"] = refresh.earlier_podium(e)
    report = refresh.compare(kind, m, m, races, e, history,
                             refresh.deployed_first(read("model")), read("places_model"),
                             table, read("motor_model")[kind])
    assert report["races"] == 80
    assert report["metrics"]["current"] == report["metrics"]["candidate"]
    assert not report["accepted"]
    json.dumps(report, allow_nan=False)


def test_same_day_feature_uses_only_previous_race_at_same_venue():
    import pandas as pd
    from boatrace.daily import earlier_podium

    e = pd.DataFrame([
        ("01", 1, 8, 2, 1), ("01", 1, 1, 2, 3), ("02", 1, 1, 2, 2),
        ("01", 2, 1, 2, 3), ("01", 1, 8, 3, 2), ("01", 1, 1, 3, 4),
    ], columns=["date", "jcd", "rno", "toban", "finish"])
    assert refresh.earlier_podium(e).tolist() == [3, 0, 0, 0, 0, 0]

    boats = [dict(waku=1, toban=2), dict(waku=2, toban=3), dict(waku=3, toban=4, scratched=True)]
    venue = dict(races=[
        dict(rno=8, boats=boats, result=dict(order="1-2-3")),
        dict(rno=1, boats=boats, result=dict(order="4-5-1")),
        dict(rno=2, boats=boats, result=None),
        dict(rno=3, boats=boats, result=dict(order="2-1-4"), hold=True),
    ])
    assert earlier_podium(venue, 1) == {}
    assert earlier_podium(venue, 8) == {2: 3, 3: 0}


def test_cached_build_skips_missing_day_and_continues(tmp_path, monkeypatch):
    import datetime as dt
    from boatrace import dataset

    start = dt.date(2026, 12, 5)
    end = start + dt.timedelta(days=1)
    monkeypatch.setattr(dataset, "WORK", tmp_path)
    monkeypatch.setattr(dataset, "lzh_path", lambda k, d: tmp_path / (k + str(d)))
    for k in ("K", "B"):
        dataset.lzh_path(k, end).touch()
    seen = []

    def read(k, d):
        seen.append((k, d))
        return "data"

    key = dict(date=str(end), jcd=1, rno=1)
    boat = dict(key, waku=1, toban=2, motor_no=3, boat_no=4)
    monkeypatch.setattr(dataset, "read_text", read)
    monkeypatch.setattr(dataset, "parse_k", lambda *_: ([dict(key, pay={})], [boat]))
    monkeypatch.setattr(dataset, "parse_b", lambda *_: ([dict(key, deadline="10:00", fixed_course=False)], [boat]))
    _, e, missing = dataset.build(start, end, cached_only=True)
    assert seen == [("K", end), ("B", end)]
    assert missing == [dict(date=str(start), K=False, B=False)]
    assert e.date.tolist() == [str(end)]


def test_live_adds_previous_podium_only_for_compatible_trees():
    import numpy as np
    from boatrace.predict import Predictor
    from conftest import boat

    class Tree:
        def predict(self, x, **kwargs):
            return np.column_stack((np.zeros_like(x[:, :-1]), x[:, -1], np.zeros(len(x))))

    p = Predictor(live_boost=False)
    p.live_trees = {"first": Tree()}
    boats = [dict(boat(i), course=i, exhibition=6.8) for i in range(1, 7)]
    old = p.race(boats, 4, "live")
    boats[0]["earlier_podium"] = 1
    assert old["p"] == p.race(boats, 4, "live")["p"]
    p.earlier_podium = True
    new = p.race(boats, 4, "live")
    assert new["learning"]["podium"]
    assert not p.race(boats, 4, "pre")["learning"]["podium"]
    assert new["p"][0] > old["p"][0]


@pytest.mark.parametrize("kind", ["pre", "live"])
def test_refresh_scores_first_only_on_the_same_races_as_trifecta(kind):
    def read(name):
        return json.loads((DATA / (name + ".json")).read_text())

    races, entries = synth(days=10)
    e = prepare(races, entries)
    e["motor_no"] = e.waku
    table, _ = motor.windows(motor.daily_stats(e))
    model = read("gbm_" + kind)
    history = refresh.course_history(e)
    if kind == "live":
        history["earlier_podium"] = refresh.earlier_podium(e)
    first = refresh.deployed_first(read("model"))
    places, motors = read("places_model"), read("motor_model")[kind]
    # 1件を残し、ほかは払戻なし・着順不一致・複数払戻にする。
    keep = races.index[-1]
    races.loc[races.index[:-3], "pay"] = "{}"
    for i in races.index[-3:-1]:
        pay = json.loads(races.at[i, "pay"])
        if i == races.index[-3]:
            pay["trifecta"][0]["combo"] = pay["trifecta"][0]["combo"][::-1]
        else:
            pay["trifecta"] *= 2
        races.at[i, "pay"] = json.dumps(pay)
    full = refresh.compare(kind, model, model, races, e, history, first, places, table, motors)
    one = e[e.race_key == races.at[keep, "race_key"]]
    valid = refresh.compare(kind, model, model, races, one, history, first, places, table, motors)
    assert full["races"] == full["days"] == 1
    for name in ("current", "candidate"):
        assert full["metrics"][name] == pytest.approx(valid["metrics"][name])
        assert full["metrics"][name]["first_hits"] <= 1
    assert not full["accepted"]
