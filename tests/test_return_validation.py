import json

import pytest

from boatrace import daily, return_validation as rv, returns
from conftest import at, before, odds_table


def ticket(p=.2, odds=8, pay=600, hit=1, minutes=3):
    return {"vp": {"win": [["1", p, odds, p * odds, pay, hit]]}, "odds_min": minutes}


def test_market_uses_minutes_and_odds_without_inflating_probability():
    s = rv.Sample()
    for i in range(100):
        s.learn(ticket(hit=i < 10, pay=600 if i < 10 else 0))
    for i in range(10):
        s.learn(ticket(minutes=12, pay=300))
    p, near = s.adjust("win", dict(p=.2, odds=8), .6, 3)
    _, early = s.adjust("win", dict(p=.2, odds=8), .6, 12)
    assert early < near < 8
    assert p == pytest.approx(.2 * 30/32)
    assert s.adjust("win", dict(p=.2, odds=80), .6, 3)[1] == 48
    s.learn(ticket(hit=0, pay=100))
    s.learn(ticket(hit=0, pay=70))
    assert s.expected[rv.probability_band("win", .2)] == pytest.approx(22)


def test_skip_low_evidence_and_limit_three_across_markets():
    items = {bt: [dict(combo=str(i), p=.2, odds=o, ev=.2*o) for i, o in enumerate((5, 8, 9))]
             for bt in ("win", "place")}
    rates = {returns.bucket(bt, x["ev"]): 1 for bt in items for x in items[bt]}
    s = rv.Sample()
    assert not any(s.select(items, rates, 4).values())
    for bt in items:
        key = rv.probability_band(bt, .2)
        s.expected[key] = s.hits[key] = 20
    picks = s.select(items, rates, 4)
    assert sorted(x["odds"] for group in picks.values() for x in group) == [8, 9, 9]
    assert "adjusted_p" not in items["win"][1]
    assert not any(s.select(items, {}, 4).values())


def test_replay_uses_prior_calendar_window_only(tmp_path):
    (tmp_path / "2026-11.json").write_text(json.dumps({"days": {
        "2026-11-01": {"list": [ticket(pay=10)]},
        "2026-11-30": {"list": [ticket()]*30}}}))
    f = tmp_path / "2026-12.json"
    days = {"2026-12-01": {"list": [ticket(), ticket(minutes=-1), ticket(minutes=None)]}}
    f.write_text(json.dumps({"days": days}))
    s, report = rv.validate(tmp_path, "2026-12-02")
    assert s.rates() == returns.factors(tmp_path, "2026-12-02")
    assert report["days"] == report["races"] == 1
    assert report["candidate"]["points"] == report["current"]["points"] == 1
    assert report["candidate"]["stress_roi"] == 0
    assert not report["active"]
    days["2026-12-02"] = {"list": [ticket(pay=1)] * 100}
    f.write_text(json.dumps({"days": days}))
    assert rv.validate(tmp_path, "2026-12-02")[1] == report


def test_adoption_needs_stable_roi_and_both_errors_improved():
    errors = dict(wins=40, old_brier=2, new_brier=1, old_mae=2, new_mae=1)
    old = dict(points=1200, profit=0, roi=100, stress_roi=97)
    new = dict(points=1000, profit=8000, roi=108, stress_roi=101)
    assert rv.approved(14, old, new, errors)
    assert not rv.approved(13, old, new, errors)
    for field, v in (("points", 999), ("stress_roi", 100), ("profit", -100), ("roi", 98)):
        assert not rv.approved(14, old, dict(new, **{field:v}), errors)
    for field, v in (("wins", 29), ("new_brier", 3), ("new_mae", 3)):
        assert not rv.approved(14, old, new, dict(errors, **{field:v}))


def test_live_activation_and_snapshot_when_odds_missing(env, monkeypatch):
    env.before[4, 1] = before()
    env.odds[4, 1] = odds_table()
    report = dict(active=True)
    s = rv.Sample()
    for i in range(6):
        s.expected["win", i] = s.hits["win", i] = 10
    monkeypatch.setattr(rv, "validate", lambda *_: (s, report))
    monkeypatch.setattr(returns, "factors", lambda *_: {("win", i): 1 for i in range(4)})
    t = daily.run(at("09:50"))
    r = t["venues"][0]["races"][0]
    assert not daily.errors
    assert r["return_method"] == r["pred_live"]["return_method"] == "calibrated-v1"
    assert "adjusted_p" in r["return_picks"]["win"][0]
    assert "adjusted_p" not in r["value_picks"]["win"][0]
    assert json.loads((env.data/"history/index.json").read_text())["return_validation"] == report
    env.odds.clear()
    report["active"] = False
    retained = daily.run(at("09:55"))["venues"][0]["races"][0]
    assert retained["return_method"] == r["return_method"]
    assert retained["return_picks"] == r["return_picks"]


def test_after_deadline_history_never_contributes_to_rates(tmp_path):
    days = {"2026-12-12": {"list": [ticket()]*9 + [ticket(minutes=-1)]}}
    (tmp_path / "2026-12.json").write_text(json.dumps(dict(days=days)))
    s, report = rv.validate(tmp_path, "2026-12-13")
    assert s.rates() == returns.factors(tmp_path, "2026-12-13") == {}
    assert s.expected[rv.probability_band("win", .2)] == pytest.approx(1.8)
    assert not report["active"]
