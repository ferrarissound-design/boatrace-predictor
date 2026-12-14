import json

from boatrace import review, return_validation, publication, daily
from boatrace.config import DATA
from conftest import at, DATE


def choice(c):
    return dict(deadline="10:00", value_picks={"win":[dict(combo=c)]})


def test_same_races_only_and_deadline_exclusive():
    t = review.Timing()
    pay = {"win":[dict(combo="1", yen=300)]}
    t.observe(1, DATE, at("09:55"), choice("1"))
    t.observe(1, DATE, at("09:57"), choice("2"))
    t.observe(1, DATE, at("09:59"), choice("1"))
    t.observe(1, DATE, at("10:00"), choice("2"))
    t.observe(2, DATE, at("09:58"), choice("2"))
    t.observe(3, DATE, at("09:54"), choice("1"))
    t.observe(3, DATE, at("09:58"), dict(choice("1"),hold=True))
    report = t.results({1:(pay,set()), 2:(pay,{2}), 3:(pay,set())})
    assert report["final"]["value"] == [2,2,400]
    assert report["paired"]["value"] == {"5":[1,1,300], "3":[1,1,0], "1":[1,1,300], "0":[1,1,300]}
    assert review.timing_report({DATE:report})["value"]["roi"] == 200


def test_replay_does_not_change_with_future_records():
    _, report = return_validation.validate(DATA/"history","2026-12-15")
    diag = report["diagnostics"]
    a = diag["methods"]["adaptive"]["days"]["2026-12-14"]
    assert (a["n"],a["races"],a["hit"],a["yen"]) == (89,41,1,310)
    assert diag["removed"]["2026-12-14"]["adjustment"] == dict(n=285, yen=48910)
    for name, x in diag["methods"].items():
        assert x["totals"]["n"] == report["adaptive"][name]["points"]
        assert x["totals"]["yen"] == report["adaptive"][name]["yen"]
    assert report["timing"]["modes"]["value"]["covered"] == 825
    assert report["timing"]["modes"]["value"]["paired"]["3"]["races"] == 620
    assert report["verified"] == 0


def test_day_intervals_and_sparse_results():
    assert review.interval({}) is None
    assert review.interval({i:(1,100) for i in range(4)}) is None
    assert review.interval({i:(2,220) for i in range(5)}) == [110,110]
    assert review.interval({i:(int(i>0),0) for i in range(5)}) is None


def test_same_head_is_not_a_duplicate_and_streak_chronology():
    d = review.Diagnostics()
    choices = {"win":[dict(combo="1")],"exacta":[dict(combo="1-2")]}
    methods = dict.fromkeys(("base","calibrated","adaptive"),choices)
    for i, paid in ((2, 0), (1, 350), (3, 0)):
        d.observe(DATE, dict(j=4,r=i,deadline=f"10:0{i}"),methods,
                  {("win","1"):paid, ("exacta","1-2"):0},set(),[],None,None)
    record = d.report()["methods"]["adaptive"]
    assert record["totals"]["linked"] == 3 and record["totals"]["duplicates"] == 0
    assert record["misses"] == 2 and record["span"]["net"] == -400


def test_new_days_use_only_successful_releases(env):
    today = daily.run(at("07:00"))
    publication.record(env.data, "good", at("07:00"),at("07:01"), True)
    env.k_text = "K"
    assert daily.settle_day(daily.compact(today))
    day = json.loads((env.data/"history/2026-12.json").read_text())["days"][DATE]
    assert day["timing"]["paired"]["hit"]["5"][0] == 3
    assert day["timing"]["final"]["hit"][1] == 42
