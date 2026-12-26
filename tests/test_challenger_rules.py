import numpy as np
import pytest

from boatrace import hit_challenger as hc, review


def sample_day(tri_delta=1, **changes):
    current = dict(first_hits=60, tri_hits=40, first_loss=120., tri_loss=400.)
    blend = dict(first_hits=61, tri_hits=40 + tri_delta, first_loss=118., tri_loss=398.)
    blend.update(changes)
    return dict(races=100, current=current, market=current, blend=blend)


def test_adoption_is_independent_of_day_order():
    # 変更前は日付逆順で3連単の下限が -1/1400 から 0 に変わり、採用候補になっていた。
    differences = [5, 0, 0, 6, 5, -4, -1, 4, 1, -2, 1, 5, -2, 4]
    days = {f"2026-12-{i:02d}": sample_day(d) for i, d in enumerate(differences, 1)}
    pairs = {day: (100, delta) for day, delta in zip(days, differences)}
    bounds = review.interval(pairs, decimals=None)
    assert bounds == review.interval(dict(reversed(pairs.items())), decimals=None)
    assert bounds[0] == pytest.approx(-1 / 1400)
    result = hc.summarize(days)
    assert result == hc.summarize(dict(reversed(days.items())))
    assert not result["eligible"]


@pytest.mark.parametrize("metric", ["first_loss", "tri_loss"])
def test_adoption_rejects_loss_increase_hidden_by_rounding(metric):
    current = sample_day()["current"][metric]
    days = {str(i): sample_day(**{metric: current + .00004}) for i in range(14)}
    result = hc.summarize(days)
    assert result["paired95"][metric] == pytest.approx([4e-7, 4e-7])
    assert not result["eligible"]
    # 既存の表示用の既定値は小数1桁。
    assert review.interval({d: (100, .00004) for d in days}) == [0., 0.]


def distribution(*first):
    return np.repeat(np.array(first) / 20, 20)


def test_conditional_picks_change_only_sixth_at_threshold():
    base = list(reversed(hc.COMBOS[5:11]))
    model = distribution(.5, .1, .1, .1, .1, .1)
    market = distribution(.3, .4, .1, .1, .05, .05)
    # 組別の1番人気は1号艇頭だが、1着の周辺確率では2号艇が10ポイント上回る。
    market[:20] = [.11] + [.01] * 19
    market[20:24] = [.01, .03, .03, .01]
    before = market.copy()
    result = hc.conditional_picks(base, model, market)
    assert result == base[:5] + ["2-1-4"]  # 同率の2-1-5より先
    assert base == list(reversed(hc.COMBOS[5:11]))
    np.testing.assert_array_equal(market, before)


def test_conditional_picks_require_consensus_and_market_lead():
    base = list(hc.COMBOS[40:46])  # 3号艇頭
    model = distribution(.1, .1, .5, .1, .1, .1)
    market = distribution(.1, .1, .1, .3, .3, .1)
    # 市場の1着支持率が同じなら小さい枠を先にする。
    assert hc.conditional_picks(base, model, market) == base[:5] + ["4-1-2"]
    close = distribution(.1, .1, .25000001, .34999999, .1, .1)
    assert hc.conditional_picks(base, model, close) == base
    assert hc.conditional_picks(base, model, model) == base
    other = distribution(.5, .1, .1, .1, .1, .1)
    assert hc.conditional_picks(base, other, market) == base
    mixed = base[:5] + ["1-2-3"]
    assert hc.conditional_picks(mixed, model, market) == mixed


def test_rare_substitutions_do_not_promote_a_handful_of_winners():
    days = {str(d):sample_day() for d in range(14)}
    for i, day in enumerate(days.values()):
        day["conditional"] = dict(races=100, changed=int(i<4), current_hits=40, trial_hits=40+int(i<4),
                                  current_yen=40000, trial_yen=40000+1000*int(i<4))
    result = hc.summarize(days)["conditional"]
    assert result["races"] == 1400 and result["changed"] == result["days_won"] == 4
    assert result["sign_p"] == pytest.approx(.125)
    assert not result["eligible"]
    for day in days.values():
        day["conditional"].update(changed=1, trial_hits=41, trial_yen=41000)
    assert hc.summarize(days)["conditional"]["eligible"]
    del days["0"]["conditional"]
    assert not hc.summarize(days)["conditional"]["eligible"]


def test_missing_legacy_payouts_do_not_count_as_zero():
    old, new = sample_day(), sample_day()
    assert "tri_roi" not in hc.summarize({"old":old})["current"]
    for key in ("current","blend","market"):
        new[key].update(first_yen=7900, tri_yen=48000)
    report = hc.summarize({"old":old,"new":new})
    assert report["races"] == 200 and report["paid_races"] == 100
    assert report["current"]["tri_roi"] == pytest.approx(.8)
    assert report["market"]["first_roi"] == pytest.approx(.79)
