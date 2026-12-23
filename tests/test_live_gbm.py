import json

import pytest

from boatrace.compare_live_gbm import compare
from boatrace.features import form_ema
from test_compare_features import synth


def test_four_live_variants_on_same_races():
    races, entries = synth(days=28)
    entries["form"], _ = form_ema(entries)
    entries.loc[entries.index[-1], "finish_code"] = "K0"
    races.loc[races.index[-2], "pay"] = "{}"  # 欠場とは別の1件が照合不可
    report = compare(races, entries, "2025-01-23", rounds=3)
    assert report["first_races"] == report["races"] == 46
    assert set(report["metrics"]) == {"base", "places", "first", "both"}
    assert report["days"] == 6
    json.dumps(report, allow_nan=False)


def test_stage_corrections_keep_order_and_mask():
    from conftest import boat
    from boatrace.predict import Predictor
    import numpy as np

    class StubTree:
        def predict(self, x, pred_contrib=False, **kwargs):
            if pred_contrib:
                return np.column_stack((x[:, 0], np.zeros_like(x)))
            return x[:, 0]

    pred = Predictor(live_boost=False)
    boats = [dict(boat(i), course=i, exhibition=6.8, ex_st=.3 if i == 1 else None)
             for i in [6, 5, 4, 2, 1]]
    pre = pred.race(boats, 4, "pre")
    base = pred.race(boats, 4, "live")
    pred.live_trees = {"second": StubTree(), "third": StubTree()}
    stages = pred.race(boats, 4, "live")
    assert stages["p"] == base["p"]
    assert stages["markets"][0][2] != base["markets"][0][2]
    pred.live_trees["first"] = StubTree()
    both = pred.race(boats, 4, "live")
    assert both["p"][1] > base["p"][1]
    assert pred.race(boats, 4, "pre")["p"] == pre["p"]
    assert both["p"][2] == 0
    assert all(2 not in key for key in both["markets"][0][2])
    assert sum(both["markets"][0][2].values()) == pytest.approx(1)
    assert both["p"] == pred.race(boats[::-1], 4, "live")["p"]


def test_stale_trees_disabled(tmp_path):
    from boatrace.live_boost import load_boost

    for f in ("model.json", "places_model.json"):
        (tmp_path / f).write_text("{}")
    path = tmp_path / "gbm_live.json"
    path.write_text(json.dumps(dict(base=["old", "old"])))
    with pytest.warns(UserWarning, match="停止"):
        assert load_boost(tmp_path, path) is None


def test_install_gates_each_variant():
    from scripts.install_live_gbm import check_metrics

    report = dict(first=dict(base=dict(hits=20, loss=1.2), first=dict(hits=19, loss=1.1)),
                  metrics=dict(base=dict(hits=10, log_loss=3.8), both=dict(hits=12, log_loss=3.7),
                               places=dict(hits=11, log_loss=3.7)))
    check_metrics(report, "places")
    with pytest.raises(ValueError, match="1着"):
        check_metrics(report, "both")
    report["metrics"]["places"]["log_loss"] = 3.9
    with pytest.raises(ValueError, match="3連単"):
        check_metrics(report, "places")


def test_deployed_boost_preserves_morning_and_start_penalty():
    from conftest import boat
    from boatrace.predict import Predictor

    old, new = Predictor(live_boost=False), Predictor()
    if not new.live_trees:
        pytest.skip("基準モデルと対応する直前補正がない場合は旧方式を使用")
    assert set(new.live_trees) in ({"first"}, {"second", "third"}, {"first", "second", "third"})
    assert new.version != old.version
    boats = [dict(boat(i), course=i, exhibition=6.8) for i in (1, 2, 4, 5, 6)]
    assert old.race(boats, 4, "pre")["p"] == new.race(boats, 4, "pre")["p"]
    before = new.race(boats, 4, "live")
    if "first" in new.live_trees:
        assert before["p"] != old.race(boats, 4, "live")["p"]
    assert before["p"][2] == 0
    assert sum(before["markets"][0][2].values()) == pytest.approx(1)
    boats[0]["ex_st"] = .4
    assert new.race(boats, 4, "live")["p"][0] < before["p"][0]
