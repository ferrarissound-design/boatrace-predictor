import json

import numpy as np
import pytest

from boatrace import daily, scenario
from boatrace.compare_features import prepare
from boatrace.places import ORDERS, probabilities
from boatrace.predict import Predictor
from conftest import at, boat
from test_compare_features import synth


def test_matrix_never_uses_actual_course_or_result():
    races, e = synth(days=2)
    rows = prepare(races, e)
    x = scenario.matrix(rows)
    hidden = rows.assign(st=0, course=6, exhibition=7, finish=1, kimarite="逃げ", wind=10)
    np.testing.assert_equal(x, scenario.matrix(hidden))
    rows.loc[0, "avg_st"] = .11
    assert not np.array_equal(x, scenario.matrix(rows))
    with pytest.raises(ValueError):
        scenario.matrix(rows.iloc[::-1])


def test_conditional_second_depends_on_winner_and_preserves_marginal():
    base = np.full((2, 6), 1/6)
    joint = np.zeros((2, 6, 5))
    joint[0, :, 0] = joint[1, :, 2] = 1/6
    normal = (1 - np.eye(6)) / 5
    table = np.repeat(normal[:, None, :], 5, axis=1)
    table[2, 2, 3] += .1
    table[2, 2, 1] -= .1
    win, bonus = scenario.ensemble(base, joint, dict(normal=normal, second=table))
    second = dict(weights=[0.], bias=np.zeros((1, 6, 6)), scenario=bonus)
    third = dict(weights=[0.], bias=np.zeros((2, 6, 6)))
    p = probabilities(np.zeros((2, 6, 1)), None, second, third, win=win)
    np.testing.assert_allclose(p.sum(axis=1), 1)
    for i in range(6):
        np.testing.assert_allclose(p[:, ORDERS[:, 0] == i].sum(axis=1), win[:, i])
    pair = p[:, (ORDERS[:, 0] == 2) & (ORDERS[:, 1] == 3)].sum(axis=1)
    assert pair[1] > pair[0]


def test_scenario_does_not_change_existing_picks():
    p = Predictor()
    boats = [boat(i) for i in range(1, 7)]
    pre = p.race(boats, 4, "pre")
    trial = pre["scenario"]
    assert trial and sum(m["p"] for m in trial["methods"]) == pytest.approx(1, abs=.0001)
    assert len(trial["picks"]["trifecta"]) == 6
    assert p.race(boats[::-1], 4, "pre")["scenario"] == trial
    assert p.race(boats[:-1], 4, "pre")["scenario"] is None
    assert p.race(boats, 4, "live")["scenario"] is None
    p.scenario = None
    assert p.race(boats, 4, "pre")["picks"] == pre["picks"]


def test_score_only_pre_deadline_forecasts(env, monkeypatch):
    # 照合待ちを手で組み替えるため、監査記録のない旧データで確認する。
    monkeypatch.setattr(daily.audit, "append", lambda *_: (None, []))
    today = daily.run(at("07:00"))
    for r in today["venues"][0]["races"]:
        pre = r["pred_pre"]
        pre["scenario"] = dict(model="test", through="2026-12-04", methods=[dict(name="逃げ", p=.6)],
                               picks=daily._combos(pre["picks"]))
    pending = daily.compact(today)
    pending["races"][1]["pre_at"] = at("10:30").isoformat()
    pending["races"][2]["scenario"]["through"] = today["date"]
    env.k_text = "K"
    env.results[0][0]["kimarite"] = "逃 げ"
    assert daily.settle_day(pending)
    day = json.loads((env.data / "history/2026-12.json").read_text())["days"][today["date"]]
    trial = day["scenario"]
    assert trial["base"] == trial["mixed"]
    assert trial["base"]["races"] == trial["hits"] == trial["known"] == 1


def test_weekly_refresh_separates_last_seven_days(monkeypatch):
    from boatrace import compare_scenario as compare

    races, e = synth(days=15)
    entries = prepare(races, e)
    races["kimarite"] = "逃げ"
    old = dict(training=["2024-01-01", "2025-01-01"])
    assert compare.refresh(races, entries[entries.date < "2025-01-15"], old)[0] is None

    def fit(races, training):
        assert training.date.max() == "2025-01-08"
        return dict(training=["2024-01-01", training.date.max()]), None

    def forecast(model, rows):
        assert rows.date.min() == "2025-01-09"
        return np.full((len(rows) // 6, 6, 5), 1/30)

    monkeypatch.setattr(compare, "fit", fit)
    monkeypatch.setattr(scenario, "forecast", forecast)
    candidate, report = compare.refresh(races, entries, old)
    assert candidate is None and not report["accepted"]
    assert report["races"] == 56
    assert report["validation"] == ["2025-01-09", "2025-01-15"]


def test_recognize_official_other_methods_and_reject_missing_labels():
    from boatrace.compare_scenario import labels
    races, rows = synth(days=1)
    grouped = labels(races.assign(kimarite="抜き"), rows)
    assert (grouped == 4).all()
    with pytest.raises(ValueError, match="決まり手"):
        labels(races.assign(kimarite=None), rows)


def test_scenario_comparison_uses_matched_payouts_for_all_metrics(monkeypatch):
    from boatrace import compare_scenario as compare
    from boatrace.compare_places import complete

    races, entries = synth(days=1)
    entries["motor_no"] = entries.waku
    rows, order = complete(entries)
    races["kimarite"] = "逃げ"
    races.loc[races.index[1:], "pay"] = "{}"
    win = .7 * np.eye(6)[order[:, 0]] + .05
    second = dict(weights=[0.], bias=np.zeros((1, 6, 6)))
    third = dict(weights=[0.], bias=np.zeros((2, 6, 6)))
    variant = (np.zeros((len(order), 6, 1)), None, second, third, win)
    monkeypatch.setattr(compare, "fit", lambda *args: (dict(training=[]), np.ones(5)))
    monkeypatch.setattr(compare, "fit_variants", lambda *args: (rows, order, {"both":variant}, None, None))
    monkeypatch.setattr(scenario, "forecast", lambda *args: np.full((len(order), 6, 5), 1/30))
    monkeypatch.setattr(scenario, "ensemble", lambda *args: (win, np.zeros((len(order), 6, 6))))
    result = compare.compare(races, entries, "2025-01-01")
    assert result["races"] == result["first_races"] == 1
    assert result["method"]["counts"] == [1, 0, 0, 0, 0]
    assert all(row["first_hits"] == 1 for row in result["metrics"].values())
