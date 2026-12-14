import datetime as dt
import json

import numpy as np
import pytest

from boatrace import chain, daily, signals, tides, venue
from boatrace.config import DATA
from boatrace.train_venue import history
from conftest import DATE, at, before, odds_table, program
from test_compare_features import synth


def test_rush_slots_skip_errors_and_completed():
    t = dict(status="ok", date=DATE, venues=[dict(races=[dict(deadline="10:22")])])
    assert chain.plan(at("10:08"), t) == (240, False)
    assert chain.plan(at("10:08"), dict(t, update_failed=True)) == (720, False)
    t["venues"][0]["races"][0]["result"] = {}
    assert at("10:12") not in chain.schedule_slots(at("10:08").date(), t)


def test_rush_limits_calls_and_skips_recent(env, monkeypatch):
    env.program = program(deadlines=("09:55", "09:56", "09:57", "09:58", "09:59", "10:12"))
    env.before[4,1] = before()
    daily.run(at("09:48"))
    env.calls.clear()
    monkeypatch.setenv("BOATRACE_RUSH", "true")
    daily.run(at("09:50"))
    assert [c[2] for c in env.calls if c[0] == "before"] == [2,3,4,5]
    assert not any(c[0] == "pay" for c in env.calls)


def test_tide_phase_and_station():
    assert tides.phase(4, "2026-01-01", "04:00") == 2
    assert tides.phase(1, DATE, "10:00") == -1
    assert tides.phase(4, "1999-12-01", "12:00") == -1
    assert len(tides.archive()["2024-TK"]) == 366*24
    with pytest.raises(ValueError):
        tides.convert(b"bad", 2026, "TK")


def test_style_history_and_online_state_agree():
    races, e = synth(days=4)
    races["kimarite"] = "差し"
    past, counts = history(races, e)
    state = dict(through="2024-12-31", days=[], counts={})
    for day in sorted(races.date.unique()):
        rows = e[e.date == day]
        for i, r in rows.iterrows():
            assert past.loc[i].tolist() == state["counts"].get(f"{r.toban}-{venue.zone(r.waku)}", [0]*5)
        for _ in range(2):
            venue.update(state, day, races[races.date == day].to_dict("records"), rows.to_dict("records"))
    assert state["counts"] == counts


def test_ranks_and_disagreement():
    for p, expected in [(.75, "S"), (.60, "A"), (.45, "B"), (.4, "C")]:
        assert signals.rank([p,.3], [[.6,.4]]) == expected
    assert signals.rank([.8,.2], [[.4,.6]]) == "A"
    assert signals.rank([.8,.2], []) == "A"


def test_wind_and_drop_learning_ignores_late_prices():
    weather = dict(wind_dir_code=3, wind=2.)
    state = signals.empty()
    p = [.5,.2,.1,.1,.1,0.]
    history = [dict(at=at(t).isoformat(), quotes={"win":{"1":o}})
               for t,o in [("09:48", 10), ("09:56", 7), ("10:00", 12)]]
    for _ in range(30):
        signals.learn(state, 4, weather, p, 2, history, at("10:00"))
    assert signals.risk(history, at("10:00"), state)["win"]["1"] == [30,30]
    w = signals.wind_prediction(state, 4, weather, p)
    assert w["n"] == 30 and w["p"][1] > .2 and sum(w["p"]) == pytest.approx(1, abs=.0001)
    assert w["p"][-1] == 0
    assert "p" not in signals.wind_prediction(state, 3, weather, p)
    assert signals.wind_prediction(state, 4, dict(weather, wind=0), p) is None


def test_odds_time_series_and_grade_settlement(env):
    # 日次更新で増える決まり手集計を過去日のテストに持ち込まない。
    model = daily.jload(DATA / "venue_model.json")
    model.update(counts={}, days=[])
    daily.jsave(env.data / "venue_model.json", model)
    env.before[4,1] = before()
    env.before[4,1]["weather"].update(wind_dir_code=3)
    for t, rate in (("09:35", 1.), ("09:50", .6)):
        env.odds[4,1] = odds_table(rate, t)
        today = daily.run(at(t))
        assert not daily.errors
    race = today["venues"][0]["races"][0]
    assert len(race["odds_history"]) == 2
    assert race["pred_pre"]["local"]["tide"]["port"] == "東京"
    assert sum(race["pred_pre"]["local"]["p"]) == pytest.approx(1., abs=.0001)
    pending = daily.compact(today)
    env.k_text = "K"
    assert daily.settle_day(pending)
    status = env.data / "signals.json"
    first = status.read_bytes()
    assert daily.settle_day(pending) and status.read_bytes() == first
    day = json.loads((env.data / "history/2026-12.json").read_text())["days"][DATE]
    assert sum(x["races"] for x in day["confidence"].values()) == 3
    assert day["compare_win"]["venue"][0] == 3
    assert len(json.loads((env.data / "odds" / (DATE + ".json")).read_text())["4-1"]) == 2


def test_odds_not_kept_after_scratch(env):
    env.before[4,1] = before()
    env.odds[4,1] = odds_table()
    daily.run(at("09:40"))
    env.before[4,1] = before(scratched=(2,))
    env.odds.clear()
    r = daily.run(at("09:50"))["venues"][0]["races"][0]
    assert not r.get("odds_history") and not r.get("drop_risk")
