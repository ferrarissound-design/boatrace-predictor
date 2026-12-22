import copy

import pytest

from boatrace import audit, daily, publication, trifecta
from conftest import DATE, at, before, odds_table


def plan(probs=(.12, .10, .09, .07, .06, .05), price=8., spread=.02, first=.65):
    combos = ["1-2-3", "1-2-4", "1-2-5", "1-3-2", "1-3-4", "1-3-5"]
    items = [dict(combo=c, p=p, odds=price) for c, p in zip(combos, probs)]
    return trifecta.forecast(items, [first] + [(1-first)/5]*5, dict(spread=spread),
                              trifecta.strategies({}, DATE)[4])


def test_points_and_risk_boundaries():
    assert plan()["action"] == 6
    assert plan()["risk"] == "low"
    assert plan(price=5)["action"] == 3
    assert plan(price=2)["reason"] == "price"
    assert plan(probs=(.11,.10,.08,.04,.03,.02))["reason"] == "focus"
    assert plan(probs=(.07,.07,.06,.05,.05,.04))["reason"] == "thin"
    assert plan(probs=(.05,)*6)["flags"] == ["wide"]
    assert plan(first=.38, spread=.15)["flags"] == ["open", "split"]
    assert plan(spread=.15)["action"] == 0
    assert plan(price=None) is None


def test_score_separates_refunds_special_and_skips():
    candidate = plan(first=.39)
    pay = dict(trifecta=[dict(combo="1-3-5", yen=850)])
    saved = trifecta.score(candidate, pay, set())
    assert saved["scores"]["six"] == [6,850,1]
    assert saved["scores"]["auto"] == [0,0,0]
    assert saved["scores"]["selected"] == [3,0,0]
    special = trifecta.score(plan(), dict(trifecta_note="特払 70"), set())
    assert not special["regular"] and special["scores"]["auto"] == [6,420,0]
    refund = trifecta.score(plan(), pay, {4})
    assert not refund["regular"] and refund["scores"]["selected"] == [3,100,0]


def day(winner, j=4, n=12):
    scores = {m:[3,900 if m == winner else 0,int(m == winner)] for m in trifecta.METHODS}
    return dict(list=[dict(j=j, tri_v1=dict(scores=scores, regular=True)) for _ in range(n)])


def test_switch_global_local_and_expiry():
    days = {f"2026-12-0{i}": day("prob") for i in range(1,6)}
    local = trifecta.strategies(days, DATE)
    assert local[4]["scope"] == "venue" and local[4]["method"] == "prob"
    assert local[3]["method"] == "blend"
    for d in days.values():
        d["list"].extend(day("market",3,48)["list"])
    both = trifecta.strategies(days, DATE)
    assert both[4]["method"] == "prob"
    assert both[1]["scope"] == "global" and both[1]["method"] == "market"
    assert trifecta.strategies(days, "2027-04-01")[4]["method"] == "blend"
    for i in range(6,11):
        days[f"2026-12-{i:02}"] = day("blend",4,120)
    assert trifecta.strategies(days, "2026-12-11")[4]["method"] == "blend"


def test_no_future_or_irregular_training(tmp_path):
    days = {f"2026-12-0{i}": day("prob") for i in range(1,9)}
    days["2026-12-01"]["list"][0]["tri_v1"]["regular"] = False
    daily.jsave(tmp_path/"2026-12.json", dict(days=days))
    selection = trifecta.load(tmp_path, DATE)[4]
    assert selection["local_n"] == 59 and selection["method"] == "blend"
    # 的中が増えても払戻が悪化する候補は採用しない。
    for d in days.values():
        d["list"][1]["tri_v1"]["scores"]["blend"] = [3,20000,1]
    assert trifecta.strategies(days,"2026-12-09")[4]["method"] == "blend"


def test_public_version_only_and_old_format(env):
    assert "tri_v1" not in audit.projection({"tri_v1":None})
    daily.run(at("07:00"))
    env.before[4,1] = before()
    env.odds[4,1] = odds_table()
    t = daily.run(at("09:42"))
    assert not daily.errors
    saved = t["venues"][0]["races"][0]["pred_live"]["tri_v1"]
    publication.record(env.data, "first", at("09:42"), at("09:43"), True)
    tampered = copy.deepcopy(daily.compact(t))
    tampered["races"][0]["tri_v1"]["method"] = "prob"
    with pytest.raises(ValueError):
        audit.verify(env.data/"audit", tampered)
    env.odds.clear()
    later = daily.run(at("09:50"))
    assert later["venues"][0]["races"][0]["pred_live"]["tri_v1"] is None
    publication.record(env.data, "late", at("09:50"), at("10:00"), True)
    env.k_text = "K"
    assert daily.settle_day(daily.compact(later))
    rows = daily.jload(env.data/"history"/"2026-12.json")["days"][DATE]["list"]
    assert rows[0]["tri_v1"] == trifecta.score(saved, env.results[0][0]["pay"], set())
    assert "tri_v1" not in rows[1]


def test_risk_without_quotes_and_old_audit_projection(env):
    env.before[4,1] = before()
    t = daily.run(at("09:41"))
    r = t["venues"][0]["races"][0]
    assert r["pred_pre"]["tri_risk"] and r["pred_live"]["tri_risk"]
    assert not r["pred_live"]["tri_v1"] and not r["pred_live"]["shortlist"]
    assert "tri_v1" not in audit.projection(daily.compact(t)["races"][0])


def test_failed_live_refresh_drops_plan_from_next_release(env):
    env.before[4,1] = before()
    env.odds[4,1] = odds_table()
    first = daily.run(at("09:42"))
    assert daily.compact(first)["races"][0]["tri_v1"]
    env.before[4,1] = RuntimeError("no update")
    failed = daily.run(at("09:45"))
    pending = daily.compact(failed)
    assert pending["races"][0]["tri_v1"] is None
    audit.verify(env.data/"audit", pending)


def test_extra_history_is_prior_30_days_and_only_six_point_plans():
    scores = {"six":[6,1100,1], "selected":[3,1100,1], "auto":[6,1100,1]}
    rows = [(f"2026-12-0{i}", scores) for i in range(1,6) for _ in range(12)]
    rows += [("2026-11-05", scores), (DATE, scores), ("2026-12-07", scores),
             ("2026-12-01", dict(scores, auto=[3,1100,1]))]
    assert trifecta.expansion_history(rows, DATE) == dict(n=60, days=5, yen=0, limited=True)
    assert not trifecta.expansion_history(rows[1:], DATE)["limited"]
    assert not trifecta.expansion_history([("2026-12-01",scores)] * 65, DATE)["limited"]
    rows[0] = (rows[0][0], dict(scores, six=[6,18000,1], selected=[3,0,0]))
    assert not trifecta.expansion_history(rows, DATE)["limited"]


@pytest.mark.parametrize("ps,expected", [
    ([.12,.10,.09,.07,.06,.05],3), ([.08,.08,.07,.07,.06,.06],0)
])
def test_expansion_comparison_is_separate_and_scored(ps, expected):
    six = plan()["six"]
    items = [dict(combo=c, p=p, odds=12.) for c,p in zip(six,ps)]
    strategy = trifecta.strategies({}, DATE)[4]
    strategy["expansion"] = dict(limited=True, n=60, days=5, yen=12000)
    candidate = trifecta.forecast(items,[.5]+[.1]*5,{},strategy)
    assert candidate["action"] == 6 and candidate["reduced"] == expected
    pay = dict(trifecta=[dict(combo=six[-1], yen=840)])
    scores = trifecta.score(candidate, pay, set())["scores"]
    assert scores["extra"] == [3,840,1] and scores["auto"] == [6,840,1]
    assert scores["reduced"] == [expected,0,0]
    assert trifecta.score(candidate, {"trifecta_note":"特払 70"}, set())["scores"]["extra"] == [3,210,0]
    assert trifecta.score(candidate, {}, {4})["scores"]["extra"] == [3,100,0]
    del candidate["reduced"]
    assert "reduced" not in trifecta.score(candidate, pay, set())["scores"]


def test_backfill_morning_risk_only_for_open_races(env):
    t = daily.run(at("07:00"))
    races = t["venues"][0]["races"]
    for race in races:
        race["pred_pre"].pop("tri_risk")
    before_fill = daily.compact(t)
    daily.backfill_morning_risk(t, at("10:00"))
    assert "tri_risk" not in races[0]["pred_pre"]
    assert races[1]["pred_pre"]["tri_risk"]["risk"] in ("high","mid","low")
    assert daily.compact(t) == before_fill
    audit.verify(env.data/"audit", daily.compact(t))
