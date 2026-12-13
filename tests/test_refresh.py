import json

import pytest

from boatrace import motor, refresh
from boatrace.compare_features import prepare
from boatrace.config import DATA
from test_compare_features import synth


def test_split_counts_observed_new_days_only():
    days = ["01", "02", "04", "05", "06", "07", "08", "08"]
    assert refresh.split_day(days, "02") is None
    assert refresh.split_day(days, "01") == "06"


def test_gate_requires_unseen_races_and_no_regression():
    old = dict(first_hits=150, hits=100, roi_pct=82, log_loss=3.2)
    new = dict(old, log_loss=3.1)
    metrics = dict(current=old, candidate=new)
    assert refresh.accept(300, metrics)
    assert not refresh.accept(299, metrics)
    for change in (dict(first_hits=149), dict(hits=99), dict(roi_pct=81), dict(log_loss=3.2)):
        assert not refresh.accept(300, dict(metrics, candidate=dict(new, **change)))


@pytest.mark.parametrize("kind", ["pre", "live"])
def test_compare_identical_deployed_models(kind):
    def read(name):
        return json.loads((DATA / (name + ".json")).read_text())

    races, e = synth(days=10)
    e = prepare(races, e)
    e["motor_no"] = e.waku
    table, _ = motor.windows(motor.daily_stats(e))
    m = read("gbm_" + kind)
    history = refresh.course_history(e)
    if kind == "live":
        history["earlier_podium"] = refresh.earlier_podium(e)
    report = refresh.compare(kind, m, m, races, e, history,
                             refresh.deployed_first(read("model")), read("places_model"),
                             table, read("motor_model")[kind])
    assert report["races"] == 80
    assert report["metrics"]["current"] == report["metrics"]["candidate"]
    assert not report["accepted"]
    json.dumps(report, allow_nan=False)
