import json

from boatrace.compare_live_gbm import compare
from boatrace.features import form_ema
from test_compare_features import synth


def test_four_live_variants_on_same_races():
    races, entries = synth(days=28)
    entries["form"], _ = form_ema(entries)
    entries.loc[entries.index[-1], "finish_code"] = "K0"
    report = compare(races, entries, "2025-01-23", rounds=3)
    assert report["first_races"] == report["races"] == 47
    assert set(report["metrics"]) == {"base", "places", "first", "both"}
    assert report["days"] == 6
    json.dumps(report, allow_nan=False)
