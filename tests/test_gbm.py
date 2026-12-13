import pandas as pd
import pytest

from boatrace.compare_gbm import course_history, run
from boatrace.features import form_ema
from test_compare_features import synth


def test_course_history_uses_previous_days_and_today_waku():
    data = pd.DataFrame([
        (2, 1, 1, 1, 2, "02"), (1, 1, 3, 1, 1, "01"),
        (2, 1, 1, 2, 1, "01"), (1, 1, 1, 1, None, "K"),
        (2, 2, 1, 1, 1, "01"), (3, 1, 1, 3, 1, "01"),
    ], columns=["date", "toban", "waku", "course", "finish", "finish_code"])
    x = course_history(data)
    assert x.course_win.tolist() == pytest.approx([(1+20/6)/21, 1/6, (1+20/6)/21,
                                                  1/6, 1/6, (1+20/6)/22])
    assert x.course_top2.iloc[-1] == pytest.approx((2+20/3)/22)


def test_compare_on_identical_races():
    r, e = synth(days=24)
    e["form"], _ = form_ema(e)
    e.loc[0, "finish_code"] = "K"
    report = run(r, e, "2025-01-20", rounds=3)
    assert len(report["models"]) == 4
    assert report["places"]["races"] == 40
    assert set(report["places"]["metrics"]) == set(report["models"])
    for m in report["models"].values():
        assert m["races"] == 40
        assert m["logloss"] > 0


def test_candidate_requires_both_metrics_and_no_trifecta_decline():
    from boatrace.compare_gbm import candidate
    diff = {"top1_points": {"ci95": [.01, .3]}, "logloss": {"ci95": [-.02, -.01]}}
    report = dict(models={k: dict(vs_logit=diff, logloss=1.2) for k in ("gbm", "gbm_course")},
                  places=dict(metrics={k: dict(hits=30, log_loss=3.) for k in ("logit", "gbm", "gbm_course")}))
    report["places"]["metrics"]["gbm"]["hits"] -= 1
    assert candidate(report) == "gbm_course"
    diff["top1_points"]["ci95"][0] = -.01
    assert candidate(report) is None


def test_course_updates_once_even_when_late(tmp_path, monkeypatch):
    from boatrace import daily
    from boatrace.morning import add_results
    state = dict(through="2026-12-04", days=[], totals={})
    row = dict(toban=3456, course=2, finish=2, finish_code="02")
    for date in ["2026-12-04", "2026-12-06", "2026-12-06"]:
        add_results(state, date, [row, dict(row, finish_code="K0")])
    assert state["totals"] == {"3456-2": [1, 0, 1]}
    monkeypatch.setattr(daily, "DATA", tmp_path)
    monkeypatch.setattr(daily, "lzh_path", lambda _, d: tmp_path / str(d))
    (tmp_path / "2026-12-05").touch()
    monkeypatch.setattr(daily, "read_text", lambda *_: "K")
    monkeypatch.setattr(daily, "parse_k", lambda *_: ([], [row]))
    daily.catch_up_courses(state, "2026-12-07")
    assert state["totals"] == {"3456-2": [2, 0, 2]}
    with pytest.raises(ValueError):
        daily.catch_up_courses(state, "2026-12-06")


def test_morning_matches_tree_on_pre_race_features(tmp_path):
    import json
    import numpy as np
    import lightgbm as lgb
    from boatrace.compare_gbm import export_candidate
    from boatrace.morning import Morning
    from boatrace.train import design

    _, e = synth(days=32)
    e["form"], _ = form_ema(e)
    tr = e[e.date < "2025-02-01"]
    va = e[e.date == "2025-02-01"].iloc[:6]
    m = export_candidate(tr, "gbm_course", 5)
    state = dict(through=tr.date.max(), totals=m.pop("totals"), days=[])
    path = tmp_path / "tree.json"
    path.write_text(json.dumps(m))
    assert lgb.Booster(model_str=m["tree"]).num_trees() > 1
    morning = Morning(path, state)
    raw, *_ = design(va, "pre", m["venue_course"], m["st_mean"], m["form_mean"])
    raw = raw.join(course_history(e))
    z = (raw - pd.Series(m["mean"])) / pd.Series(m["sd"])
    score = morning.tree.predict(z[m["features"]].to_numpy(), num_threads=1, raw_score=True)
    contrib = morning.contributions(va.assign(course=6, finish=1)).sum(axis=1)
    np.testing.assert_allclose(score - score.mean(), contrib - contrib.mean(), atol=1e-8)


def test_production_pre_and_live_are_separate(env):
    import shutil
    from boatrace import daily
    from boatrace.config import ROOT
    from boatrace.predict import Predictor
    from conftest import at, boat

    boats = [dict(boat(i), course=i, exhibition=6.8) for i in (1, 3, 4, 5, 6)]
    old = Predictor().race(boats, 4, "live")
    for name in ("gbm_pre.json", "racer_course.json"):
        shutil.copy(ROOT / "site/data" / name, env.data / name)
    pred = Predictor()
    assert pred.race(boats, 4, "live")["p"] == old["p"]
    pre = pred.race(boats, 4, "pre")
    assert pre["p"][1] == 0 and abs(sum(pre["p"]) - 1) < .001
    assert pre["reasons"][1]
    last = max([pred.morning.state["through"], *pred.morning.state["days"]])
    tomorrow = (pd.Timestamp(last) + pd.Timedelta(days=1)).date().isoformat()
    today = daily.run(at("07:00", tomorrow))
    assert not daily.errors
    assert today["venues"][0]["races"][0]["pred_pre"]["model"] == pred.morning.version
