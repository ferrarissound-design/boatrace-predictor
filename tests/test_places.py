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


def test_triple_pair_bias_learns_non_additive_order_effect():
    """(1着, 2着) の組み合わせ固有の3着（加法形では50:50に潰れるXOR関係）を学べる。"""
    # 1着∈{0,5} × 2着∈{1,4} → 3着∈{2,3} のXOR。単独の1着・2着ごとの周辺分布はすべて 2と3 が同数
    order = np.array([[0, 1, 2], [0, 4, 3], [5, 1, 3], [5, 4, 2]] * 80)
    x = np.zeros((len(order), 6, 1))
    s2 = fit_stage(x, order, 1)
    s3_add = fit_stage(x, order, 2, pair_l2=None)
    s3_pair = fit_stage(x, order, 2, pair_l2=0.5)
    assert np.shape(s3_pair["pair_bias"]) == (6, 6, 6)
    p_add = probabilities(x[:1], [0], s2, s3_add)[0]
    p_pair = probabilities(x[:1], [0], s2, s3_pair)[0]
    for i, j, expected in ((0, 1, 2), (0, 4, 3), (5, 1, 3), (5, 4, 2)):
        mask = (ORDERS[:, 0] == i) & (ORDERS[:, 1] == j)
        assert ORDERS[mask][p_pair[mask].argmax(), 2] == expected
        # 加法バイアスでは 2 と 3 に差をつけられないが、pair_bias は明確に差をつける
        k2 = p_pair[mask & (ORDERS[:, 2] == 2)][0]
        k3 = p_pair[mask & (ORDERS[:, 2] == 3)][0]
        a2 = p_add[mask & (ORDERS[:, 2] == 2)][0]
        a3 = p_add[mask & (ORDERS[:, 2] == 3)][0]
        assert abs(a2 - a3) < 1e-6 and max(k2, k3) / min(k2, k3) > 20


def test_live_places_uses_exhibition_in_second_and_third(env, monkeypatch):
    """直前予想では、展示タイムの違いが2・3着の条件付き分布にも直接反映される。"""
    from boatrace import predict, train_places
    _, boats = program()
    rows = []
    for r_i in range(20):
        fast = 5 if r_i % 2 == 0 else 6
        slow = 6 if fast == 5 else 5
        _, es = results(order=(1, fast, 2))
        for b, e in zip(boats[:6], es[:6]):
            ex = 6.60 if b["waku"] == fast else (6.95 if b["waku"] == slow else 6.80)
            rows.append({**b, **e, "race_key": f"r{r_i}", "rno": r_i + 1, "avg_st": 0.15,
                         "exhibition": ex, "course": b["waku"], "wind": 2.0, "wave": 2.0})
    frame = pd.DataFrame(rows)
    monkeypatch.setattr(train_places, "load", lambda: (None, frame, None))
    monkeypatch.setattr(train_places, "DATA", env.data)
    monkeypatch.setattr(train_places, "WORK", env.data)
    train_places.main()
    pred = predict.Predictor()
    b_fast5 = [dict(b, course=b["waku"], exhibition=(6.60 if b["waku"] == 5 else 6.90)) for b in boats[:6]]
    b_fast6 = [dict(b, course=b["waku"], exhibition=(6.60 if b["waku"] == 6 else 6.90)) for b in boats[:6]]
    r5 = pred.race(b_fast5, 4, "live", weather={"wind": 2.0, "wave": 2.0})
    r6 = pred.race(b_fast6, 4, "live", weather={"wind": 2.0, "wave": 2.0})
    ex5 = r5["markets"][0][0]
    ex6 = r6["markets"][0][0]
    assert (ex5[(0, 4)] / ex5[(0, 5)]) > (ex6[(0, 4)] / ex6[(0, 5)])


def test_first_place_keeps_its_own_scaling(tmp_path, monkeypatch):
    """1着確率は1着モデル（fit_kind）の補完・標準化のまま。着順別モデルの尺度に載せ替えない。"""
    rows = []
    for date in ("2025-12-03", "2025-12-04", "2025-12-05", "2025-12-06"):
        _, boats = program(date)
        _, es = results(date)
        rows.extend(dict(b, **e) for b, e in zip(boats, es))
    e = pd.DataFrame(rows)
    e["race_key"] = e["date"] + "_" + e["jcd"].astype(str) + "_" + e["rno"].astype(str)
    e["avg_st"] = .15 + .01 * e["waku"]
    e["form"] = np.nan
    e["motor_2r"] = e["motor_2r"].astype(float)
    # 欠場艇だけ極端なモーター2連率、出走艇には欠損 → 補完値と標準化が2つの前処理で食い違う
    e.loc[e.index[::7], "motor_2r"] = np.nan
    k = e.index[(e.waku == 6) & (e.rno == 1)]
    e.loc[k, ["finish_code", "finish", "motor_2r"]] = ["K0", np.nan, 99.0]
    model = cp.train(e)
    st = float(e.avg_st.mean())
    w, mu, sd, vc, _ = train.fit_kind(e, "pre", st, 1.0, form_mean=None)
    first = model["first"]
    np.testing.assert_allclose(first["weights"], w)
    np.testing.assert_allclose(first["mean"], mu)
    np.testing.assert_allclose(first["sd"], sd)
    assert first["features"] == list(mu.index)
    # 着順別モデルの尺度とは実際に違う（この食い違いを1着側に持ち込まない）
    i = model["features"].index("motor_2r")
    assert not np.isclose(model["mean"][i], first["mean"][first["features"].index("motor_2r")])
    rows_c, _ = cp.complete(e)
    z, w1, win = cp.first_place(rows_c, first)
    active = rows_c[~rows_c.finish_code.str.startswith("K")]
    fill = active[["motor_2r", "boat_2r"]].mean()  # 学習＝この期間なので学習期間の値と一致
    raw = train.raw_features(rows_c.fillna(fill), "pre", vc, st, form_mean=None)
    expect = softmax((((raw - mu) / sd).to_numpy().reshape(-1, 6, len(mu))) @ w, axis=1)
    np.testing.assert_allclose(win, expect)
