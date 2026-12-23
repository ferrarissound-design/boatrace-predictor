import math

import pytest

from boatrace import audit, daily, publication, win_blend
from conftest import DATE, at, before, boat

PRE = [.6, .2, .05, .05, .05, .05]
LIVE = [.35, .45, .05, .05, .05, .05]


def version():
    return dict(pre_p=PRE, live_p=LIVE, pre=dict(win=["1"]), live=dict(win=["2"]),
                win_blend_v1=win_blend.blend(PRE, LIVE))


def test_forecast_needs_six_matching_racers():
    boats = [boat(i) for i in range(1, 7)]
    info = before()["boats"]
    p = win_blend.forecast(PRE, LIVE, boats, info)
    assert p == pytest.approx([.4125, .3875, .05, .05, .05, .05])
    assert sum(win_blend.blend(PRE, [.3501, *LIVE[1:]])) == pytest.approx(1.)
    for broken in (None, [1], [0, .8, .05, .05, .05, .05], [.1]*6):
        assert not win_blend.blend(PRE, broken)
    for change in (dict(toban=5999), dict(toban=None), dict(exhibition=None)):
        assert not win_blend.forecast(PRE, LIVE, boats, {**info, 2: dict(info[2], **change)})
    for change in (dict(sub={"from_toban": 5000}), dict(scratched=True)):
        assert not win_blend.forecast(PRE, LIVE, [dict(boats[0], **change), *boats[1:]], info)


def test_score_compares_recorded_choices_and_only_regular_winners():
    out = {}
    pay = dict(win=[dict(combo="1", yen=240)])
    v = version()
    for bad in (dict(v, hold=True), dict(v, win_blend_v1=None), dict(v, live=None)):
        win_blend.score(out, bad, pay, set())
    win_blend.score(out, v, pay, {4})
    win_blend.score(out, v, dict(pay, win_note="特払 70"), set())
    win_blend.score(out, v, dict(win=pay["win"]*2), set())
    assert not out
    win_blend.score(out, v, pay, set())
    assert out["changed"] == out["n"] == out["blend_only"] == 1
    assert out["live_only"] == 0 and out["live"]["yen"] == 0
    assert out["blend"] == pytest.approx(dict(hits=1, yen=240, loss=-math.log(.4125)))
    # 保存した案が現在の計算結果と違っても作り直さない。
    win_blend.score(out, dict(v, win_blend_v1=LIVE), pay, set())
    assert out["n"] == 2 and out["blend"]["hits"] == 1 and out["changed"] == 1


def test_published_blend_is_audited_and_late_update_is_not_scored(env):
    daily.run(at("07:00"))
    assert "win_blend_v1" not in audit.projection(daily.compact(env.today())["races"][0])
    env.before[4, 1] = before()
    first = daily.run(at("09:45"))
    saved = first["venues"][0]["races"][0]["pred_live"]["win_blend_v1"]
    assert saved
    publication.record(env.data, "ok", at("09:45"), at("09:46"), True)
    saved = saved.copy()
    tampered = daily.compact(first)
    tampered["races"][0]["win_blend_v1"][0] = 0
    with pytest.raises(ValueError, match="締切前の保存内容"):
        audit.verify(env.data/"audit", tampered)
    env.before[4, 1] = before(scratched=(2,))
    later = daily.run(at("09:55"))
    assert not later["venues"][0]["races"][0]["pred_live"]["win_blend_v1"]
    publication.record(env.data, "late", at("09:55"), at("10:00"), True)
    env.k_text = "K"
    assert daily.settle_day(daily.compact(later))
    result = daily.jload(env.data/"history/2026-12.json")["days"][DATE]["win_blend_v1"]
    recorded = env.today()
    assert recorded["venues"][0]["races"][0]["live"]
    assert result["n"] == 1
    assert result["blend"]["loss"] == pytest.approx(-math.log(saved[0]/sum(saved)))


def test_failure_suppresses_previous_trial(env):
    env.before[4, 1] = before()
    daily.run(at("09:45"))
    env.before[4, 1] = RuntimeError("通信エラー")
    t = daily.run(at("09:52"))
    assert t["venues"][0]["races"][0]["live_update_failed"]
    assert not daily.compact(t)["races"][0]["win_blend_v1"]
