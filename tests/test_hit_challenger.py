import math

import numpy as np
import pytest

from boatrace import audit, daily, hit_challenger as hc, publication
from boatrace.model import harville, picks
from conftest import DATE, at, before, odds_table


def sample():
    p = [.55, .2, .1, .06, .05, .04]
    markets = harville(p)
    res = dict(markets=(markets, p), picks=picks(p, markets))
    odds = odds_table()
    # 市場の人気上位がモデルと異なるケースでも現行案は変えない。
    odds["trifecta"]["2-1-3"] = 1.5
    return res, odds


def version():
    res, odds = sample()
    live = {k: [x["combo"] for x in v] for k, v in res["picks"].items()}
    return dict(live=live, live_at=at("09:35").isoformat(), odds_at=at("09:40").isoformat(),
                hit_challenger_v1=hc.forecast(res, odds, at("09:40").isoformat()))


def test_complete_market_and_probabilities():
    res, odds = sample()
    old = res["picks"].copy()
    out = hc.forecast(res, odds, "t")
    assert sum(out["model"]) == pytest.approx(1)
    assert sum(out["market"]) == pytest.approx(1)
    assert len(out["market"]) == 120
    assert res["picks"] == old
    for corrupt in (None, 0, float("inf"), float("nan"), True):
        bad = dict(odds, trifecta=dict(odds["trifecta"], **{"1-2-3": corrupt}))
        assert hc.forecast(res, bad, "t") is None
    missing = odds["trifecta"].copy()
    del missing["1-2-3"]
    assert hc.forecast(res, dict(odds, trifecta=missing), "t") is None
    short = dict(res, markets=(harville([.55,.2,.1,.06,.09,0]), None))
    assert hc.forecast(short, odds, "t") is None


def test_score_requires_matching_regular_result_and_same_odds_version():
    v = version()
    pay = dict(win=[dict(combo="2", yen=320)], trifecta=[dict(combo="2-1-3", yen=1900)])
    out = {}
    for variant, payment, refunds, order in (
        (dict(v, hold=True), pay, set(), "2-1-3"),
        (dict(v, odds_at=at("09:41").isoformat()), pay, set(), "2-1-3"),
        (dict(v, live_at=at("09:41").isoformat()), pay, set(), "2-1-3"),
        (v, pay, {6}, "2-1-3"),
        (v, dict(pay, trifecta_note="特払"), set(), "2-1-3"),
        (v, dict(pay, win=pay["win"]*2), set(), "2-1-3"),
        (v, pay, set(), "1-2-3"),
    ):
        hc.score(out, variant, payment, refunds, order)
    assert not out
    hc.score(out, v, pay, set(), "2-1-3")
    assert out["races"] == 1
    p = (np.array(v["hit_challenger_v1"]["model"])+np.array(v["hit_challenger_v1"]["market"]))/2
    assert out["blend"]["tri_loss"] == pytest.approx(-math.log(p[hc.COMBOS.index("2-1-3")]))
    assert out["current"]["first_hits"] == 0
    assert out["market"]["tri_hits"] == 1


def test_gate_requires_future_volume_and_paired_improvement():
    # 1回だけの改善は採用不可。14日、1000R以上の対応差でのみ候補にする。
    day = dict(races=100, current=dict(first_hits=60, tri_hits=40, first_loss=120, tri_loss=400),
               blend=dict(first_hits=62, tri_hits=41, first_loss=110, tri_loss=390),
               market=dict(first_hits=61, tri_hits=41, first_loss=115, tri_loss=395))
    assert not hc.summarize({"1":day})["eligible"]
    days = {str(i):day for i in range(14)}
    assert hc.summarize(days)["eligible"]
    worse = dict(day, blend=dict(day["blend"], tri_hits=39))
    assert not hc.summarize({str(i):worse for i in range(14)})["eligible"]
    assert not hc.summarize({})["eligible"]


def test_audit_and_published_score(env):
    env.before[4, 1] = before()
    env.odds[4, 1] = odds_table()
    daily.run(at("07:00"))
    t = daily.run(at("09:45"))
    saved = t["venues"][0]["races"][0]["pred_live"]["hit_challenger_v1"]
    assert saved and saved["odds_at"]
    batch = daily.compact(t)
    assert audit.projection(batch["races"][0])["hit_challenger_v1"] == saved
    publication.record(env.data, "ok", at("09:45"), at("09:46"), True)
    env.k_text = "K"
    assert daily.settle_day(batch)
    day = daily.jload(env.data/"history/2026-12.json")["days"][DATE]
    assert day["hit_challenger_v1"]["races"] == 1
