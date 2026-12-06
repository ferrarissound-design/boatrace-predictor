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


def test_production_activation(env, monkeypatch, tmp_path):
    from boatrace import daily, predict, train_places
    from conftest import at, before

    # 保存済みの朝予想を保ち、係数導入後の直前予想と翌朝から切り替える。
    old = daily.run(at("07:00"))["venues"][0]["races"][0]["pred_pre"]
    assert old["places_model"] is None
    _, boats = program()
    _, finishes = results()
    frame = pd.DataFrame([dict(b, **e, race_key=str(b["rno"]), avg_st=.15)
                          for b, e in zip(boats, finishes)])
    monkeypatch.setattr(train_places, "load", lambda: (None, frame, None))
    monkeypatch.setattr(train_places, "DATA", env.data)
    train_places.main()
    pred = predict.Predictor()
    # 入力順に依存せず、従来の1着分布を維持する。
    pre = pred.race(boats[:6][::-1], 4, "pre")
    assert pre["p"] == old["p"]
    assert pre["places_model"] and pre["picks"]["trifecta"] != old["picks"]["trifecta"]
    env.before[(4, 1)] = before(scratched=(2,))
    today = daily.run(at("09:40"))
    race = today["venues"][0]["races"][0]
    assert race["pred_pre"] == old
    assert race["pred_live"]["places_model"] == pred.places_id
    assert daily.compact(today)["races"][0]["places_live"] == pred.places_id
    for tickets in race["picks"].values():
        assert all("2" not in t["combo"] for t in tickets)


def test_masked_joint_markets():
    from boatrace.places import joint_markets
    active = np.array([True, False, True, True, False, True])
    p = np.array([[.4, 0, .3, .2, 0, .1]])
    joint = probabilities(np.zeros((1, 6, 1)), [0], win=p, active=active)[0]
    ex, qu, tri, top = joint_markets(joint, active)
    assert (len(ex), len(qu), len(tri)) == (12, 6, 24)
    np.testing.assert_allclose([sum(ex.values()), sum(qu.values()), sum(tri.values()), sum(top)],
                               [1, 1, 1, 2])
    np.testing.assert_allclose([sum(v for k, v in tri.items() if k[0] == i) for i in range(6)], p[0])
