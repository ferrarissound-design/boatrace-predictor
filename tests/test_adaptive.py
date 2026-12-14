import json


from boatrace import adaptive, daily, return_validation as rv
from conftest import at, before, odds_table


def ticket(yen, minutes=3):
    return dict(odds_min=minutes, vp={"win": [["1", .2, 8, 1.6, yen, int(yen > 100)]]})


def test_regression_needs_wins_and_observes_time():
    model = adaptive.Closing()
    for _ in range(29):
        model.learn("win", .2, 8, 3, 800)
    assert not model.fit()
    for _ in range(30):
        model.learn("win", .2, 8, 15, 250)
    coef = model.fit()["win"]
    assert coef[2] < 0


def test_feedback_learns_cutoff_and_blends_by_market():
    f = adaptive.Feedback()
    f.cuts["win", 1.1].add([0]*100)
    f.cuts["win", 1.5].add([160]*30)
    f.loss["win"].update(cross=.3, square=.4, base=8, market=1)
    w = f.settings("win")
    assert w["threshold"] == 1.5
    assert .5 < w["p_weight"] <= 1
    assert .5 < w["odds_weight"] < 1
    assert f.settings("place") == dict(p_weight=.5, odds_weight=.5, threshold=1.1, support=0)


def test_replay_delays_learning_and_rejects_late_and_future(tmp_path):
    path = tmp_path/"2026-12.json"
    days = {"2026-12-06": {"list": [ticket(800)]*30},
            "2026-12-07": {"list": [ticket(0)]*35},
            "2026-12-08": {"list": [ticket(800)]*10}}
    path.write_text(json.dumps(dict(days=days)))
    s, report = rv.validate(tmp_path, "2026-12-09")
    trial = report["adaptive"]
    assert trial["regression"] == ["win"]
    assert trial["races"] == 45 and trial["days"] == 2
    assert trial["adaptive"]["points"] == 35 and trial["blocked"] == 10
    assert not trial["active"]
    assert trial["base"] == report["current"] and trial["calibrated"] == report["candidate"]
    days["2026-12-09"] = {"list": [ticket(10000)]*200}
    days["2026-12-06"]["list"] += [ticket(5000, -1)]*50
    path.write_text(json.dumps(dict(days=days)))
    assert rv.validate(tmp_path, "2026-12-09")[1] == report
    assert not s.policy.avoid  # 見送った10件の払戻も追跡。翌日は再び対象になる。


def test_top_three_condition_blocks_lucky_wins():
    replay = adaptive.Replay()
    replay.days = 15
    replay.errors.update(wins=100, tickets=1000, old_brier=10, new_brier=9, old_mae=5, new_mae=4)
    for key in ("base", "calibrated"):
        replay.results[key].add([90]*1000)
    replay.results["adaptive"].add([90]*997 + [8000]*3)
    policy = adaptive.Policy(rv.Sample(), adaptive.Feedback())
    r = replay.report(policy, rv.approved)
    assert r["adaptive"]["stress_roi"] > 100 > r["adaptive"]["top3_roi"]
    assert not r["active"]
    replay.results["adaptive"].add([200]*200)
    assert replay.report(policy, rv.approved)["active"]


def test_active_policy_live_retains_snapshot(env, monkeypatch):
    env.before[4, 1] = before()
    env.odds[4, 1] = odds_table()
    s = rv.Sample()
    for i in range(4):
        s.ev_hits["win", i] = 15
        s.quoted["win", i] = s.paid["win", i] = 100
    s.policy = adaptive.Policy(s, adaptive.Feedback())
    monkeypatch.setattr(rv, "validate", lambda *_: (s, dict(active=True, adaptive=dict(active=True))))
    r = daily.run(at("09:50"))["venues"][0]["races"][0]
    assert r["return_method"] == "adaptive-v2"
    assert 0 < sum(map(len, r["return_picks"].values())) <= 3
    env.odds.clear()
    kept = daily.run(at("09:55"))["venues"][0]["races"][0]
    assert kept["return_picks"] == r["return_picks"]
    assert kept["pred_live"]["return_method"] == "adaptive-v2"


def test_refunds_count_in_replay_only():
    sample = rv.Sample()
    for _ in range(12):
        sample.learn(ticket(800))
    replay = adaptive.Replay()
    policy = replay.policy(sample, 0)
    replay.evaluate(1, [ticket(100), ticket(70)], policy, True)
    assert replay.errors["tickets"] == 0
    assert replay.results["adaptive"].paid == 170
    assert not replay.past[1].groups
    assert replay.past[1].cuts["win", 1.1].points == 0
    assert not replay.past[1].closing.xx
