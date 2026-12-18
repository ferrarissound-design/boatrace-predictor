import datetime as dt
import json
from pathlib import Path

import pytest

from boatrace import chain, daily, http, publication, return_validation, review, timing_study as study
from boatrace.config import DATA
from conftest import at, before, odds_table, program, DATE
from scripts.backfill_timing import build


def test_only_shift_an_existing_rush_slot_without_repeating():
    race = dict(deadline="10:18")
    today = dict(status="ok", date=DATE, venues=[dict(races=[race])])
    # 10:12の追加回を、5分前までの公開と3分の所要時間を見込んで10:10に動かす。
    assert chain.dispatch(at("10:08"),today,180) == (120,False,True)
    race["odds_at"] = at("10:05").isoformat()
    assert chain.dispatch(at("10:08"),today,180) == (240,False,True)
    today["attempted_at"] = at("10:10").isoformat()
    assert chain.dispatch(at("10:10"),today,180)[2] is False
    race.clear()
    race["deadline"] = "10:18"
    today.pop("attempted_at")
    today["update_failed"] = True
    assert chain.dispatch(at("10:08"),today,180)[2] is False


def test_missing_quote_recovers_in_rush_without_refreshing_recent_success(env,monkeypatch):
    env.program = program(deadlines=("10:00","10:00"))
    env.before[4,1] = env.before[4,2] = before()
    env.odds[4,1] = odds_table()
    t = daily.run(at("09:49"))
    first = t["venues"][0]["races"][0]
    assert first["trial"]["timing_v1"] == "0"
    env.odds[4,2] = odds_table()
    env.calls.clear()
    monkeypatch.setenv("BOATRACE_RUSH","true")
    t = daily.run(at("09:52"))
    assert [r for name, _, r in env.calls if name=="odds"] == [2]
    assert all(r["odds_at"] for r in t["venues"][0]["races"])
    publication.record(env.data,"ok",at("09:52"),at("09:53"),True)
    env.k_text = "K"
    assert daily.settle_day(daily.compact(t))
    day = daily.jload(env.data/"history/2026-12.json")["days"][DATE]
    assert day["timing_study_v1"]["first"]["early"][0] == 2
    assert "holdout" not in day["timing_study_v1"]


def test_http_budget_shared_across_requests_preserves_backoff(monkeypatch):
    clock = [100.]
    monkeypatch.setattr(http.time, "monotonic",lambda:clock[0])
    monkeypatch.setattr(http.time, "sleep",lambda n:clock.__setitem__(0,clock[0]+n))
    monkeypatch.setattr(http,"_last",0.)
    monkeypatch.setattr(http,"_retry_at",0.)
    monkeypatch.delenv("BOATRACE_OFFLINE",raising=False)
    calls = []
    def curl(url):
        calls.append(clock[0])
        return (429,b"") if len(calls)==2 else (200,b"ok")
    monkeypatch.setattr(http,"_curl",curl)
    with http.time_budget(3):
        assert http.get("test") == b"ok"
        with pytest.raises(TimeoutError):
            http.get("test")
        with pytest.raises(TimeoutError):
            http.get("test")
    assert calls == [100.,101.5]
    assert http.get("test") == b"ok"
    assert calls[-1] >= 111.5
    with http.time_budget(0), pytest.raises(TimeoutError):
        http.get("test")


def trial(time, combo, price, lock="3"):
    bets = {"win":[dict(combo=combo,odds=price)]}
    return dict(deadline="10:00", odds_at=at(time,"2026-12-19").isoformat(),
                return_picks=bets,value_picks=bets,trial=dict(timing_v1=lock))


def test_precommitted_comparison_tracks_removed_ticket_and_ignores_late_release():
    date = "2026-12-19"
    t = review.Timing()
    k = 4,1
    before = trial("09:52","1",10)
    final = trial("09:58","2",3)
    for tm,r in [("09:59",final),("09:55",before),("10:00",before)]:
        t.observe(k,date,at(tm,date),r)
    rec = dict(j=4,r=1,published={"return":{"win":[1,0,0]}})
    pay = dict(win=[dict(combo="1",yen=600)])
    history = [dict(at=final["odds_at"],quotes={"win":{"1":8}})]
    out = {}
    study.observe(out,date,t,rec,history,pay,set())
    assert out["holdout"] == dict(choice=[1,1,600],five=[1,1,600],final=[1,1,0])
    assert out["drop"] == [1,600,1,1000,800]
    assert out["updates"] == dict(changed=[1,1,0])
    assert out["first"]["early"] == [1,1,0]
    final["trial"]["timing_v1"]="0"
    out = {}
    study.observe(out,date,t,rec,[],pay,set())
    assert "holdout" not in out and "drop" not in out and out["unknown"]==1
    t.observe(k,date,at("09:57",date),dict(before,hold=True))
    out = {}
    study.observe(out,date,t,rec,history,pay,set())
    assert set(out) == {"first"}


def test_same_quote_is_not_a_fresh_observation_and_refunds_are_excluded():
    r = trial("09:53","1",10)
    data = {}
    study.early_prices(data,r,r,[],lambda *args:(0,False))
    study.early_prices(data,r,trial("09:58","1",8),[],lambda *args:(100,False))
    assert not data


def test_cutoff_and_leave_one_day_selection():
    timing = {}
    for i in range(5):
        rows = {"5":[1,20,2200],"3":[1,20,2100],"1":[1,20,1800],"0":[1,20,9000 if i==0 else 1900]}
        timing[f"2026-12-{10+i}"] = dict(paired={"return":rows},final={"return":rows["0"]})
    assert study.selection(timing)[:2] == ("5",True)
    timing["2026-12-15"] = dict(paired={"return":{}},final={})
    res = study.report(timing,{}, {},dt.date(2026,12,15))
    assert res["selected"]=="5" and res["scores"]["0"]["worst"]==95
    assert study.report(timing,{}, {},dt.date(2026,12,14))["ready"] is False


def test_verified_archive_reproduces_and_matches_coverage_totals():
    assert build() == study.archive()
    _, result = return_validation.validate(DATA/"history","2026-12-18")
    x = result["execution"]
    assert x == json.loads(Path("docs/timing_20261218.json").read_text())["execution"]
    g = x["groups"]
    for k in ("races","points","net"):
        assert g["full"][k] + g["other"][k] == g["final"][k]
    assert g["skipped"]["net"]==-9920 and g["skipped"]["races"]==20
    assert x["drops"]["drop"] == [63,3280,4,5710,3630]
    assert "holdout_choice" not in g
