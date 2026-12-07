"""特徴量比較（compare_features）のテスト。合成データだけを使い、公式サイトにはアクセスしない。"""
import json

import numpy as np
import pandas as pd

from boatrace import compare_features as cf
from boatrace.features import racer_st_ema


def synth(days=40, venues=(2, 18), seed=0):
    """強さの違う選手が毎日2場×4レースを走る合成データ（R, E）を train.load() と同じ形で作る。"""
    rng = np.random.default_rng(seed)
    skill = {4000 + i: rng.normal(0, 0.8) for i in range(60)}
    races, ents = [], []
    dates = pd.date_range("2025-01-01", periods=days).strftime("%Y-%m-%d")
    for di, d in enumerate(dates):
        for j in venues:
            title = f"テスト杯{di // 5}"          # 5日ごとに節が変わる
            for rno in range(1, 5):
                tob = rng.choice(list(skill), 6, replace=False)
                s = np.array([skill[t] for t in tob]) + np.array([1.2, .4, .2, 0, -.3, -.6])
                order = np.argsort(-(s + rng.gumbel(size=6)))
                fin = np.empty(6, int)
                fin[order] = np.arange(1, 7)
                key = f"{d}_{j}_{rno}"
                a, b, c = (order[:3] + 1)
                pay = dict(win=[dict(combo=str(a), yen=200, pop=1)],
                           place=[dict(combo=str(a), yen=110, pop=1), dict(combo=str(b), yen=150, pop=2)],
                           exacta=[dict(combo=f"{a}-{b}", yen=600, pop=2)],
                           quinella=[dict(combo=f"{min(a, b)}-{max(a, b)}", yen=400, pop=1)],
                           trifecta=[dict(combo=f"{a}-{b}-{c}", yen=2000, pop=5)])
                wind = int(rng.integers(0, 7))
                races.append(dict(date=d, jcd=j, rno=rno, title=title, wind=wind, wave=wind,
                                  wind_dir=rng.choice(["北", "南"]), race_key=key,
                                  pay=json.dumps(pay)))
                for w in range(1, 7):
                    t = int(tob[w - 1])
                    ents.append(dict(date=d, jcd=j, rno=rno, waku=w, toban=t, course=float(w),
                                     finish=int(fin[w - 1]), finish_code=f"{fin[w - 1]:02d}",
                                     st=0.15 + rng.normal(0, .03), st_flag=None,
                                     nat_win=5.5 + skill[t], loc_win=5.0 + skill[t], loc_2r=30.0,
                                     cls="A1" if skill[t] > .8 else "B1", motor_2r=35.0, boat_2r=33.0,
                                     weight=52, age=30, exhibition=6.8 - .01 * skill[t],
                                     wind=wind, wave=wind, race_key=key))
    R, E = pd.DataFrame(races), pd.DataFrame(ents)
    E["avg_st"], _ = racer_st_ema(E)
    return R, E


def test_form_and_setsu_use_only_previous_days():
    R, E = synth(days=12)
    E = cf.prepare(R, E)
    t = int(E["toban"].iloc[0])
    me = E[E["toban"] == t].sort_values(["date", "rno"])
    first = me["date"].min()
    # 初日は何も分からない
    assert me[me["date"] == first]["form"].isna().all()
    assert me[me["date"] == first]["setsu_n"].eq(0).all()
    # 2日目以降の「今節」は、その節の前日までの出走だけを数える
    pts = cf.finish_points(me)
    for d, g in me.groupby("date"):
        prev = me[(me["date"] < d) & (me["jcd"] == g["jcd"].iloc[0]) & (me["title"] == g["title"].iloc[0])]
        assert (g["setsu_n"] == pts[prev.index].notna().sum()).all()
        if len(prev):
            assert np.allclose(g["setsu_pts"], pts[prev.index].mean())


def test_neighbor_compares_inner_course():
    R, E = synth(days=3)
    E = cf.prepare(R, E)
    ctx = dict(vc={}, st_mean=.15, form_mean=5.0, wdir={})
    X = cf.build(E, "pre", ("neighbor",), ctx)
    k = E["race_key"].iloc[0]
    rows = X[E["race_key"] == k]
    win = rows["nat_win"].to_numpy()
    assert rows["win_vs_inner"].iloc[0] == 0          # 1コースは比べる相手がいない
    assert np.allclose(rows["win_vs_inner"].to_numpy()[1:], win[1:] - win[:-1])


def test_run_reports_every_variant_without_touching_public_files(tmp_path):
    R, E = synth(days=40)
    variants = {"pre": [(), ("inter",), ("form", "setsu", "neighbor")], "live": [(), ("wdir",)]}
    rep = cf.run(R, E, "2025-01-31", variants=variants, log=lambda *_: None)
    assert set(rep["models"]) == {"pre:base", "pre:inter", "pre:form+setsu+neighbor",
                                  "live:base", "live:wdir"}
    base = rep["models"]["pre:base"]
    assert base["races"] == 10 * 2 * 4
    assert 0 < base["top1_acc"] <= 1 and base["logloss"] > 0
    assert sum(b["races"] for b in base["confidence_bands"]) == base["races"]
    v = rep["models"]["pre:inter"]["vs_base"]
    assert v["races"] == base["races"] and len(v["top1_points"]["ci95"]) == 2
    assert rep["market_reference"]["win"]["hit_rate"] == 1.0      # 合成データでは1着が常に1番人気
    assert rep["market_reference"]["trifecta"]["hit_rate"] == 1.0
    json.dumps(rep, allow_nan=False)
