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
    pytest.importorskip("lightgbm")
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
