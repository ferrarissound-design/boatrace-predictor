import json
from pathlib import Path

from boatrace import adaptive, monitor, portfolios, review, return_validation
from boatrace.config import DATA
from conftest import at, DATE


def pick(bt, combo, ev, odds=5):
    return bt, dict(combo=combo, ev=ev, adjusted_p=ev/odds, adjusted_odds=odds)


def test_shared_outcomes_and_diversification():
    win = ("win", "1")
    exacta = ("exacta", "1-2")
    assert portfolios.correlation(win, win) == 1
    assert portfolios.correlation(win, ("win", "2")) < 0
    assert portfolios.correlation(win, exacta) > 0
    assert portfolios.correlation(("quinella", "2-1"), ("quinella", "1-2")) == 1
    assert len(portfolios.outcomes("place", "3")) == 40
    ranked = [pick(*win, 1.3), pick(*exacta, 1.29), pick("trifecta", "1-2-3", 1.28),
              pick("exacta", "4-2", 1.27)]
    versions = portfolios.variants({}, ranked)
    assert versions["head1"] == versions["top1"] == [win]
    assert versions["head2"] == versions["top2"] == [win, exacta]
    assert versions["adaptive"] == [win, exacta, ("trifecta", "1-2-3")]
    assert len(versions["diverse"]) == 3 and ("exacta", "4-2") in versions["diverse"]
    assert portfolios.restrict([win, ("place","1"), ("quinella","1-2")], 1) == [
        win, ("place","1"), ("quinella","1-2")]


def test_risk_penalty_and_cap_allow_skips_and_use_real_payout():
    long = pick("trifecta", "4-5-6", 1.5, 300)
    versions = portfolios.variants({}, [long])
    assert not versions["limited"] and not versions["variable"]
    versions = portfolios.variants({}, [long, pick("win", "3", 1.2), pick("exacta", "2-1", 1.18, 31)])
    assert versions["limited"] == versions["variable"] == [("win", "3"), ("exacta", "2-1")]
    results = portfolios.score_saved(versions, {"win":[["3",0,0,0,100,0]],
        "exacta":[["2-1",0,0,0,4500,1]], "trifecta":[["4-5-6",0,0,0,70,0]]})
    assert results["limited"][:3] == [2,4600,True]
    assert results["top1"][:3] == [1,70,False]
    assert all(not bets for bets in portfolios.variants({}, []).values())


def test_forecast_roundtrips_through_the_audit_log():
    sample = return_validation.Sample()
    for _ in range(10):
        sample.learn(dict(odds_min=5, vp={"win":[["1", .3, 5, 1.5, 500, 1]]}))
    sample.policy = adaptive.Policy(sample, adaptive.Feedback())
    value = {"win":[dict(combo="1", p=.3, odds=5, ev=1.5)]}
    trial = monitor.forecast(sample, value, 5)
    assert trial == json.loads(json.dumps(trial))
    assert trial["prices"] == [["win","1",5,5]]
    assert trial["portfolios_v1"]["adaptive"] == trial["choices"]["adaptive"] == [["win","1"]]
    sample.policy.avoid.add((True, True))
    guarded = monitor.forecast(sample, value, 5)
    assert guarded["portfolios_v1"]["base"] == [["win","1"]]
    assert all(not guarded["portfolios_v1"][key] for key in portfolios.METHODS if key != "base")


def test_common_rows_stress_drawdown_and_forward_window(tmp_path):
    def scores(n, yen):
        return dict.fromkeys(portfolios.METHODS, [n, yen, bool(yen), [yen] if n else []])

    def race(time, n, yen):
        return dict(deadline=time, portfolios_v1=scores(n, yen))

    days = {"2026-11-01":dict(list=[race("10:00",1,9000)]),
            "2026-12-01":dict(list=[race("11:00",1,0),race("10:00",1,800),race("12:00",0,0)]),
            "2026-12-02":dict(list=[race("11:00",1,500),race("12:00",1,600),race("13:00",1,700),
                                    dict(portfolios_v1={"base":[1,9000,True,[9000]]})]),
            "2026-12-03":dict(list=[race("10:00",1,9999)])}
    (tmp_path/"2026-12.json").write_text(json.dumps(dict(days=days)))
    _, report = return_validation.validate(tmp_path, "2026-12-03")
    result = report["portfolios"]["published"]
    assert result["races"] == 6 and result["dates"] == ["2026-12-01","2026-12-02"]
    m = result["methods"]["variable"]
    assert m["curve"] == [600,2100] and m["drawdown"] == 100
    assert m["roi"] == 520 and m["stress"] == 100 and m["ci"] is None
    assert m["counts"] == [1,5,0,0]
    assert report["verified"] == 0 and report["portfolios"]["replay"] is None


def test_price_errors_require_same_winner_all_four_times():
    t = review.Timing()
    r = dict(deadline="10:00",value_picks={"win":[dict(combo="1",odds=8)]},
             trial=dict(prices=[["win","1",6,5]]))
    for i in range(6):
        t.observe(i, DATE, at("09:55"), r)
    t.observe(0, DATE, at("09:59"), dict(r,trial=dict(prices=[["win","1",5,4.5]])))
    t.observe(1, DATE, at("09:57"), dict(r,hold=True))
    t.observe(2, DATE, at("09:58"), dict(r,trial={}))
    pay = {"win":[dict(combo="1",yen=500)]}
    payments = {i:(pay,set()) for i in range(3)}
    payments.update({3:(pay,{1}),4:({"win_note":"特払 70"},set()),5:({"win":[]},set())})
    result = t.results(payments)
    report = review.price_report({DATE:result})
    assert report["all"] == report["win"]
    assert report["win"]["5"] == report["win"]["3"] == [1,3,1,0]
    assert report["win"]["1"] == report["win"]["0"] == [1,3,0,.5]


def test_original_decisions_and_portfolio_replay():
    _, report = return_validation.validate(DATA/"history", "2026-12-15")
    def rounded(number):
        return round(float(number), 9)

    data = json.loads(json.dumps(report), parse_float=rounded)
    saved = json.loads(Path("docs/portfolios_20261215.json").read_text(), parse_float=rounded)
    assert data.pop("execution")["groups"]["final"]["races"] == 236
    assert data.pop("accuracy")["replay"]["30"]["days"] == 5
    assert data.pop("study")["replay"]["races"] == 797
    assert data.pop("portfolios") == saved["portfolios"]
    assert data["timing"].pop("errors") == saved["timing"]["errors"]
    assert data == json.loads(Path("docs/review_20261215.json").read_text(), parse_float=rounded)
