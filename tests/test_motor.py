import pandas as pd
import pytest

from boatrace import motor
from boatrace.compare_motor import compare
from boatrace.compare_gbm import course_history
from boatrace.features import form_ema
from test_compare_features import synth


def test_windows_and_reset():
    d = pd.DataFrame([dict(date=str(date.date()), jcd=1, motor_no=1, motor_2r=rate,
                           n=1, top2=1, residual=1., ex=.1, ex_n=1)
                      for date, rate in zip(pd.to_datetime(["2025-01-01", "2025-01-08", "2025-01-09",
                                                            "2025-01-31", "2025-02-01", "2025-02-02"]),
                                            [30, 31, 32, 33, 34, 0])])
    table, _ = motor.windows(d)
    assert table.motor_adj7.tolist() == pytest.approx([0, 1/6, 1/6, 0, 1/6, 0])
    assert table.motor_adj30.tolist() == pytest.approx([0, 1/6, 2/7, 3/8, 3/8, 0])


@pytest.mark.parametrize("kind", ["pre", "live"])
def test_compare(kind):
    r, e = synth(days=23)
    e["form"], _ = form_ema(e)
    e["motor_no"] = e.toban % 20 + 1
    table, _ = motor.windows(motor.daily_stats(e))
    result = compare(r, e, "2025-01-20", kind, course_history(e), table)
    assert result["races"] == 32
    assert len(result["weights"][0]) == (8 if kind == "live" else 7)
