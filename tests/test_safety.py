import datetime as dt
import json
from pathlib import Path

from boatrace import adaptive, monitor, portfolios, return_validation, safety
from boatrace.config import DATA, VENUES


def test_filter_requires_support_and_profit_after_removing_largest_payout():
    sample = return_validation.Sample()
    sample.ev_hits["quinella", 0] = 12
    sample.quoted["quinella", 0] = sample.paid["quinella", 0] = 1200
    feedback = adaptive.Feedback()
    feedback.cuts["quinella", 1.1].add([100]*29 + [9000])
    feedback.cuts["quinella", 1.25].add([200]*29)
    assert adaptive.Policy(sample, feedback).quinella_cut is None
    feedback.cuts["quinella", 1.25].add([200])
    policy = adaptive.Policy(sample, feedback)
    assert policy.quinella_cut == 1.25
    items = [("quinella", dict(combo=c,ev=ev)) for c, ev in
             [("1-2",1.25), ("2-3",1.24), ("3-4",1.15), ("4-5",1.11)]]
    assert safety.screen(items, policy.quinella_cut) == [
        ["1-2",1.25,True], ["2-3",1.24,False], ["3-4",1.15,False]]


def test_equal_budget_uses_only_common_races_and_caps_each_race_separately():
    equal = safety.EqualBudget(("a","b"))
    equal.add("a", {"a":[0,0], "b":[1,5000]})
    assert not equal.report()["methods"]
    equal.add("b", {"a":[2,200], "b":[3,300]})
    equal.add("b", {"a":[7,14000], "b":[1,2000]})
    r = equal.report()
    assert r["days"] == 1 and r["races"] == 2
    assert r["methods"]["a"] == r["methods"]["b"] == dict(roi=1050, capped=550, stress=50, net=11400)


def test_swaps_and_skips_account_for_cost_and_refunds_and_legacy_records():
    q, w, lose = ("quinella","1-2"), ("win","2"), ("win","3")
    choices = dict(adaptive=[q,w], diverse=[w,lose], variable=[q])
    amounts = {q:400, w:100, lose:0}
    detail = safety.differences(json.loads(json.dumps(choices)), [["1-2",1.25,False]], amounts)
    study = safety.Study(tuple(choices))
    scores = portfolios.score(choices, amounts, {w})
    study.add("2026-12-15", {}, scores, None)
    study.add("2026-12-16", dict(j=2,r=3), scores, detail)
    result = study.report()
    assert result["detailed"] == 1 and result["equal"]["races"] == 2
    assert result["before"] == [2,500] and result["after"] == [1,100]
    assert result["changes"]["variable"]["flat"] == 1
    assert result["changes"]["diverse"]["worst"]["delta"] == -400
    assert result["changes"]["screen"]["delta"] == -300


def test_drift_is_paired_by_period_and_requires_enough_races_and_candidates():
    end = dt.date(2026,12,17)
    def sample(days, loss, time, count=10):
        return (end-dt.timedelta(days=days), dict(j=4,deadline=time,
                published_trial={"adaptive":[1,0,loss,count,False]}))
    old = [sample(4, .2, "9:30")]*10
    recent = [sample(3, .4, "11:59")]*10
    assert safety.drift(old+recent[:-1], end, "adaptive")["checked"] == 0
    assert safety.drift(old+[sample(1,.3,"10:00",9)]*10, end, "adaptive")["checked"] == 0
    report = safety.drift(old+recent, end, "adaptive")
    assert {x["label"] for x in report["alerts"]} == {VENUES[4],"12時前"}
    assert safety.drift(old+[sample(1,.21,"12:00")]*10, end, "adaptive") == dict(checked=1,alerts=[])


def test_guard_can_recover_and_ignores_future_or_unpublished_results():
    end = dt.date(2026,12,17)
    days = {end-dt.timedelta(days=i):[
        dict(j=j,published_trial={name:[15,3000,2,30,True] for name in monitor.METHODS})
        for j in (1,2)] for i in range(1,11)}
    days[end] = [dict(published_trial={"unexpected":[]})]
    days[end-dt.timedelta(days=1)].append(dict(trial_v1={"adaptive":[]}))
    def decide():
        report = dict(active=True,adaptive=dict(active=True))
        monitor.guard(days,end,report)
        return report
    assert decide()["method"] == "adaptive"
    for d, races in days.items():
        if 0 < (end-d).days <= 3:
            for r in races[:2]:
                r["published_trial"]["adaptive"][1] = 1100
    report = decide()
    assert report["method"] == "calibrated"
    assert report["adaptive"]["forward"]["reasons"] == ["直近3日の回収率が80%未満"]
    for d, races in days.items():
        if d < end:
            for r in races[:2]:
                r["published_trial"]["calibrated"][1] = 1550
    report = decide()
    assert report["method"] == "base"
    assert report["forward"]["robust"] < 100 < report["forward"]["roi"]
    for d, races in days.items():
        if 0 < (end-d).days <= 3:
            for r in races[:2]:
                r["published_trial"]["adaptive"][1] = 1200
    assert decide()["method"] == "adaptive"


def test_study_matches_frozen_dates_and_existing_method_net_changes():
    _, report = return_validation.validate(DATA/"history","2026-12-17")
    study = report["study"]
    assert study == json.loads(Path("docs/study_20261217.json").read_text())["study"]
    assert report["base_drift"] == dict(checked=0, alerts=[])
    assert study["published"]["detailed"] == 0
    assert study["published"]["equal"]["races"] == 8
    methods = report["portfolios"]["replay"]["methods"]
    for name in ("variable","diverse"):
        assert study["replay"]["changes"][name]["delta"] == methods[name]["net"] - methods["adaptive"]["net"]
