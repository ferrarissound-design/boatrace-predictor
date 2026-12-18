import datetime as dt
import json
from types import SimpleNamespace

import pytest

from boatrace import accuracy, calibration, daily, model, publication, return_validation
from boatrace.config import DATA
from conftest import DATE, at, before, odds_table


def test_calibration_only_uses_eligible_prior_samples_and_requires_held_out_improvement():
    fit = calibration.Training()
    for _ in range(99):
        fit.learn("win", .2, 10., 0, 0)
        fit.learn("win", .2, 10., 100, 0)
        fit.learn("win", .2, 10., 70, 0)
        fit.learn("place", .2, 10., 0, 0)
    assert fit.fit() == {}
    more = calibration.Training()
    more.learn("win", .2, 10., 0, 0)
    fit.merge(more)
    coef = fit.fit()
    assert list(coef) == ["win"] and coef["win"] < 0
    assert calibration.adjust(coef["win"], .2, 5) == .2
    assert 0 < calibration.adjust(coef["win"], .2, 10) < .2
    for _ in range(99):
        fit.evaluate("win", .2, 10., 0, coef)
    assert not fit.enabled()
    fit.evaluate("win", .2, 10., 0, coef)
    assert fit.enabled() == ["win"]
    for _ in range(50):
        fit.evaluate("win", .2, 10., 1, coef)
    assert not fit.enabled()


def test_four_arms_keep_the_same_threshold_and_candidate_pool():
    items = {"win":[dict(combo=str(i), p=.2, odds=10) for i in range(1,6)]}
    audit = {("win",str(i)):(.2,.2,.18,7,5,5 if i<3 else 7) for i in range(1,6)}
    policy = SimpleNamespace(correction={"win":-1.},enabled=["win"])
    trial = calibration.forecast(items,audit,policy)
    assert trial["picks"]["raw"] == trial["picks"]["probability"] == [["win",str(i)] for i in (1,2,3)]
    assert trial["picks"]["price"] == [["win",str(i)] for i in (3,4,5)]
    assert trial["picks"]["both"] == []
    vp = {"win":[[str(i),.2,10,2,y,h] for i,(y,h) in enumerate([(100,0),(70,0),(500,1),(0,0),(0,0)],1)]}
    day = {}
    accuracy.measure(day,trial,vp)
    r = accuracy.summary([day])
    assert r["scores"]["all"]["n"] == 3
    assert r["scores"]["win"]["mae"] == 5 and r["scores"]["win"]["adjusted"] == 2
    assert r["methods"]["raw"]["net"] == 370 and r["methods"]["both"]["roi"] is None
    assert r["breakeven"]["large"][0] == 3 and r["market"] == {}


def test_complete_markets_keep_first_distribution_and_change_only_requested_stages():
    odds = odds_table()
    odds["exacta"]["1-3"] = 1.1
    odds["trifecta"]["1-2-5"] = 1.1
    market = calibration.market(odds)
    assert "place" not in market
    assert all(sum(v.values()) == pytest.approx(1.) for v in market.values())
    probs = model.market_probs([1/6]*6)
    variants = calibration.trifecta(probs,market)
    def pair(mx, key):
        return sum(v for k,v in mx.items() if k.startswith(key))
    for mx in variants.values():
        for c in "123456":
            assert pair(mx,c) == pytest.approx(1/6)
    assert pair(variants["second"],"1-3") > pair(variants["current"],"1-3")
    assert pair(variants["third"],"1-2") == pytest.approx(pair(variants["current"],"1-2"))
    assert variants["third"]["1-2-5"] > variants["third"]["1-2-4"]
    assert variants["second"]["1-2-5"] == variants["second"]["1-2-4"]
    odds["trifecta"].pop("6-5-4")
    odds["win"]["1"] = 0
    incomplete = calibration.market(odds)
    assert "trifecta" not in incomplete and "win" not in incomplete
    assert calibration.trifecta(probs,incomplete) is None


def test_first_incorrect_stage_and_ambiguous_outcomes():
    combos = ["1-2-3", "1-4-5"]
    assert [accuracy.stage(combos, o) for o in ("2-1-3","1-3-2","1-4-6","1-2-3")] == [0,1,2,3]
    day = {}
    trial = dict(orders={"both":combos},candidates=[])
    winner = dict(combo="1-2-3",yen=600)
    for pay, ref in [({"trifecta":[winner,winner]},set()),({"trifecta":[winner]},{5}),({"trifecta_note":"特払"},set())]:
        accuracy.published(day,trial,{},pay,ref)
    assert not day
    accuracy.published(day,trial,{},{"trifecta":[winner]},set())
    assert day["orders"]["both"] == [0,0,0,1,2,600]


def test_windows_and_wilson_intervals_split_morning_and_live():
    end = dt.date(2026,12,18)
    days = {end-dt.timedelta(days=i):dict(races=1,methods={"price":[1,i*100,1,[i*100]]})
            for i in (0,1,3,4,7,30,31)}
    out = accuracy.windows(days,end)
    assert [out[k]["days"] for k in ("3","7","30")] == [2,4,5]
    assert out["3"]["methods"]["price"]["without_day"] == 100
    assert out["30"]["methods"]["price"]["stress"] == 80
    row = dict(confidence="S",confidence_pre="B",l=1,o="1-3-4",
               pre=dict(win=[1,0,0],trifecta=[6,0,0]),live=dict(win=[1,200,1],trifecta=[6,0,0]))
    result = accuracy.confidence({end:[row],end-dt.timedelta(days=1):[row,dict(row,h=1)]},end)
    assert result["pre"]["B"]["n"] == 1
    assert result["pre"]["B"]["win"][0] == 0
    assert result["live"]["S"]["win"][0] == 1
    assert result["live"]["S"]["win"][1] < .3
    assert result["live"]["S"]["tri"][0] == 0


def test_only_successful_publication_is_scored_and_frozen(env):
    env.before[4,1] = before()
    env.odds[4,1] = odds_table()
    t = daily.run(at("09:45"))
    assert not daily.errors
    saved = t["venues"][0]["races"][0]["trial"]["accuracy_v1"]
    assert all(len(v)==6 for v in saved["orders"].values())
    publication.record(env.data,"ok",at("09:45"),at("09:46"),True)
    env.odds[4,1] = odds_table(.55,"09:49")
    env.odds[4,1]["trifecta"].pop("6-5-4")
    last = daily.run(at("09:50"))
    publication.record(env.data,"failed",at("09:50"),at("09:51"),False)
    assert last["venues"][0]["races"][0]["trial"]["accuracy_v1"]["orders"] is None
    env.k_text = "K"
    assert daily.settle_day(daily.compact(last))
    day = json.loads((env.data/"history/2026-12.json").read_text())["days"][DATE]
    for key, combos in saved["orders"].items():
        row = day["accuracy_v1"]["orders"][key]
        assert sum(row[:4]) == 1 and row[accuracy.stage(combos,"1-2-3")] == 1
    _, report = return_validation.validate(env.data/"history","2026-12-07")
    assert report["accuracy"]["published"]["3"]["orders"] == day["accuracy_v1"]["orders"]


def test_replay_counts_and_cutoff_are_stable():
    _, report = return_validation.validate(DATA/"history","2026-12-18")
    r = report["accuracy"]["replay"]["30"]
    assert r["races"] == 1111 and r["days"] == 8
    assert r["scores"]["all"]["n"] == report["adaptive"]["brier"]["n"] == 10173
    assert r["scores"]["all"]["raw"] == pytest.approx(report["adaptive"]["brier"]["old"])
    assert r["scores"]["all"]["new"] == pytest.approx(.0720539194)
    assert r["methods"]["price"]["net"] == 41670
    assert r["orders"]["value"][:4] == [302,381,243,173]
    assert r["market"] == {}


def test_forecast_survives_json_and_uses_only_available_market_prices():
    policy = SimpleNamespace(correction={"win":-.15}, enabled=["win"])
    items = {"win":[dict(combo="1", p=.4, odds=4.5)]}
    audit = {("win","1"):(.4,.38,.39,3.8,3.6,3.7)}
    trial = calibration.forecast(items, audit, policy, odds=odds_table())
    assert trial == json.loads(json.dumps(trial, allow_nan=False))
    day = {}
    accuracy.published(day, trial, {"win":[["1",.4,4.5,1.8,300,1]]}, {}, set())
    result = accuracy.summary([day])
    assert result["market"]["large"][4] == pytest.approx(1/6)
    assert result["breakeven"]["middle"][4] == pytest.approx(1/4.5)
    assert result["scores"]["win"]["changed"] == 1
    assert not result["orders"] and result["delta_interval"] is None


def test_confidence_and_learning_do_not_use_same_day_or_late_candidates(tmp_path):
    day = dict(odds_min=5, vp={"win":[["1",.4,4.5,1.8,0,0]]})
    path = tmp_path/"2026-12.json"
    days = {"2026-12-01":dict(list=[day]*99+[dict(day,odds_min=-1),dict(day,odds_min=None)]),
            "2026-12-02":dict(list=[day]*100)}
    path.write_text(json.dumps(dict(days=days)))
    assert return_validation.validate(tmp_path,"2026-12-02")[1]["accuracy"]["coef"] == {}
    _, report = return_validation.validate(tmp_path,"2026-12-03")
    assert report["accuracy"]["coef"]["win"] < 0
    assert not report["accuracy"]["enabled"]
