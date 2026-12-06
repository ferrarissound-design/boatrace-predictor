import json
import sys

import numpy as np
import pandas as pd
from scipy.special import softmax

from conftest import program, results
from boatrace import compare_places as cp, train
from boatrace.model import harville
from boatrace.places import ORDERS, fit_stage, probabilities


def test_baseline_and_first_marginal():
    rng = np.random.default_rng(1)
    x = rng.normal(size=(80, 6, 2))
    order = np.array([rng.permutation(6)[:3] for _ in x])
    first = np.array([.4, -.2])
    p = softmax(x @ first, axis=1)
    baseline = probabilities(x, first)
    np.testing.assert_allclose(baseline[0], list(harville(p[0])[2].values()))
    new = probabilities(x, first, fit_stage(x, order, 1), fit_stage(x, order, 2))
    assert new.shape == (80, 120)
    np.testing.assert_allclose(new.sum(axis=1), 1)
    for i in range(6):
        np.testing.assert_allclose(new[:, ORDERS[:, 0] == i].sum(axis=1), p[:, i])


def test_learns_dependence_on_previous_slots():
    # 全艇が同じ能力でも先着枠によって2・3着候補が変わる例。
    order = np.array([[0, 2, 4], [1, 3, 4], [0, 3, 5]] * 60)
    x = np.zeros((len(order), 6, 1))
    p = probabilities(x[:1], [0], fit_stage(x, order, 1), fit_stage(x, order, 2))[0]
    for i, j, k in order[:3]:
        mask = (ORDERS[:, 0] == i) & (ORDERS[:, 1] == j)
        assert ORDERS[mask][p[mask].argmax(), 2] == k
    assert p[(ORDERS[:, 0] == 1) & (ORDERS[:, 1] == 3)].sum() > .1


def test_parquet_to_report(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "WORK", tmp_path)
    monkeypatch.setattr(train, "WORK", tmp_path)
    races, entries = [], []
    for date in ("2025-12-03", "2025-12-04", "2025-12-05", "2025-12-06"):
        _, boats = program(date)
        rs, es = results(date)
        races.extend(dict(r, pay=json.dumps(r["pay"]), wind=0, wave=0) for r in rs)
        entries.extend(dict(b, **e) for b, e in zip(boats, es))
    pd.DataFrame(races).to_parquet(tmp_path / "races.parquet")
    pd.DataFrame(entries).to_parquet(tmp_path / "entries.parquet")
    monkeypatch.setattr(sys, "argv", ["compare_places"])
    cp.main()
    report = json.loads((tmp_path / "places_report.json").read_text())
    assert report["races"] == report["place_train_races"] == 6
    assert report["metrics"]["conditional"]["hit_pct"] == 100
    assert report["metrics"]["conditional"]["roi_pct"] == 250
    model = json.loads((tmp_path / "places_model.json").read_text())
    assert model["training"][-1] < report["validation"][0]
    r, e, _ = train.load()
    rows, _ = cp.complete(e)
    altered = rows.assign(finish=7-rows.finish, finish_code="K0", course=6, wind=99)
    np.testing.assert_allclose(cp.inputs(rows, model), cp.inputs(altered, model))
    # 払戻と実着順の不一致を除外し、返還は的中と区別して集計する。
    r.loc[0, "pay"] = "{}"
    e.loc[e.waku == 4, "finish_code"] = "K0"
    e.loc[e.waku == 4, "finish"] = np.nan
    earlier = cp.compare(r, e, model)
    assert earlier["excluded"] == 1
    assert earlier["metrics"]["conditional"]["hits"] == 11
    assert earlier["metrics"]["conditional"]["roi_pct"] > 250
    # 同着と不完全なレースは対象外
    e.loc[1, "finish"] = 1
    _, order = cp.complete(e.iloc[:-1])
    assert len(order) == 10
