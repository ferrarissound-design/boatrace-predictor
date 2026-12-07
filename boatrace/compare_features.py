"""特徴量の追加候補を時系列で比較する（検証だけ。公開モデル・公開予想は変更しない）。

候補（どれも「そのレースより前」に分かる情報だけで作る）
  inter    : 選手の力×コース。全国勝率・平均ST・モーター2連率（直前は展示タイムも）の効き方をコースごとに変える
  form     : 直近の調子。前日までの着順点の指数平均（選手ごと、節をまたぐ）
  setsu    : 今節の調子。同じ場・同じ節タイトルの前日までの平均着順点と走った数
  neighbor : 内側の隣の艇との差。平均ST差（壁になるか）、全国勝率差
  wdir     : 風向（直前のみ）。場×風向ごとに「1コースの勝率がどちらに動くか」を学習期間から求めた係数×風速

比較の条件は train.py と同じ。
  - 学習: 検証開始日より前。検証: 検証開始日以降
  - 朝(pre)の進入は枠番。直前(live)は本番進入で学習し、検証は進入＝枠番（予想時点で分かる情報だけ）
  - 直前の展示タイム・気象は成績ファイルの値（train.py の全期間検証と同じ扱い）
買い目は確率の高い順（Harville）。着順別モデル（places）は使わない。差を見るための比較。

参考として、成績ファイルの「人気」から「人気順に買った場合」の的中率・回収率も出す。
人気は締切後の最終オッズによるもので、予想時点では分からない。モデルが届きうる目安としてだけ使う。

  python -m boatrace.compare_features --valid-from 2025-12-05
出力: work/features_report.json
"""
import argparse
import json
import time

import numpy as np
import pandas as pd

from .config import WORK
from .features import FEATURES, LABELS, raw_features, venue_course_table
from .model import fit, picks, settle, to_tensor, win_probs
from .train import REFUND_CODES, load, standardize, with_waku_course

POINTS = {1: 10.0, 2: 8.0, 3: 6.0, 4: 4.0, 5: 2.0, 6: 1.0}   # 一般戦の着順点
FORM_ALPHA = 0.2
WDIR_PRIOR = 300.0      # 風向係数の縮小（風速^2 の仮想合計）
BETS = ("win", "place", "exacta", "quinella", "trifecta")
NPOINTS = dict(win=1, place=1, exacta=3, quinella=3, trifecta=6)
BANDS = [0, .4, .5, .6, .7, .8, 1.0001]

EXTRA_LABELS = {
    "form": "直近の着順点（指数平均）", "form_missing": "直近の成績なし",
    "setsu_pts": "今節の平均着順点", "setsu_n": "今節の出走数", "setsu_missing": "今節の初出走",
    "st_vs_inner": "内側の艇より平均STが速い", "win_vs_inner": "内側の艇より全国勝率が高い",
    "wd_c1": "風向係数×風速×1コース", "wd_c2": "風向係数×風速×2コース",
    "wd_c3": "風向係数×風速×3コース", "wd_out": "風向係数×風速×外(4-6)",
}
for _f in ("nat_win", "avg_st", "motor_2r", "ex_diff"):
    for _k in range(2, 7):
        EXTRA_LABELS[f"{_f}_c{_k}"] = f"{LABELS[_f]}×{_k}コース"


# ------------------------------------------------------------ 先に作る列（未来を使わない）
def finish_points(E: pd.DataFrame) -> pd.Series:
    f = pd.to_numeric(E["finish"], errors="coerce")
    ok = E["finish_code"].str.fullmatch(r"0?[1-6]").fillna(False)
    return f.where(ok).map(POINTS)


def form_ema(E: pd.DataFrame) -> pd.Series:
    """各出走の「その日より前」の着順点の指数平均。"""
    E = E.assign(_pts=finish_points(E)).sort_values(["date", "jcd", "rno", "waku"])
    ema: dict[int, float] = {}
    out = pd.Series(np.nan, index=E.index)
    for _, g in E.groupby("date", sort=True):
        out.loc[g.index] = [ema.get(t, np.nan) for t in g["toban"]]
        ok = g[g["_pts"].notna()]
        for t, p in zip(ok["toban"], ok["_pts"]):
            ema[t] = p if t not in ema else (1 - FORM_ALPHA) * ema[t] + FORM_ALPHA * p
    return out


def setsu_form(E: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """同じ場・同じ節タイトルの「前日まで」の平均着順点と出走数。"""
    pts = finish_points(E)
    d = E.assign(_pts=pts.fillna(0.0), _n=pts.notna().astype(float))
    day = (d.groupby(["toban", "jcd", "title", "date"])[["_pts", "_n"]].sum().reset_index()
           .sort_values(["toban", "jcd", "title", "date"]))
    g = day.groupby(["toban", "jcd", "title"])
    day["prev_date"] = g["date"].shift(1)
    # 節の区切り: 前に走った日から7日を超えて空いたら別の節（同じタイトルの翌年の開催など）
    gap = (pd.to_datetime(day["date"]) - pd.to_datetime(day["prev_date"])).dt.days
    day["block"] = (gap.isna() | (gap > 7)).astype(int).groupby(
        [day["toban"], day["jcd"], day["title"]]).cumsum()
    gb = day.groupby(["toban", "jcd", "title", "block"])
    day["cum_pts"] = gb["_pts"].cumsum() - day["_pts"]
    day["cum_n"] = gb["_n"].cumsum() - day["_n"]
    m = E[["toban", "jcd", "title", "date"]].merge(
        day[["toban", "jcd", "title", "date", "cum_pts", "cum_n"]], how="left",
        on=["toban", "jcd", "title", "date"])
    n = pd.Series(m["cum_n"].to_numpy(), index=E.index).fillna(0.0)
    p = pd.Series(m["cum_pts"].to_numpy(), index=E.index)
    return (p / n.where(n > 0)), n


def wind_dir_table(tr: pd.DataFrame, vc: dict) -> dict:
    """場×風向ごとの係数 s: 1コースの勝率（実績−場の平均）を風速で回帰した傾き（縮小あり）。"""
    d = tr[(tr["course"] == 1) & ~tr["finish_code"].str.startswith("K")].copy()
    d = d[d["wind"].notna() & d["wind_dir"].notna()]
    base = d["jcd"].map(lambda j: vc.get(f"{j}-1", vc.get("0-1")))
    d["r"] = (d["finish"] == 1).astype(float) - base
    d["xw"] = d["wind"] * d["r"]
    d["w2"] = d["wind"] ** 2
    g = d.groupby(["jcd", "wind_dir"])[["xw", "w2"]].sum()
    return {f"{j}|{w}": float(r["xw"] / (r["w2"] + WDIR_PRIOR)) for (j, w), r in g.iterrows()}


# ------------------------------------------------------------ 特徴量
def build(E: pd.DataFrame, kind: str, extras: tuple, ctx: dict) -> pd.DataFrame:
    X = raw_features(E, kind, ctx["vc"], ctx["st_mean"])
    c = (E["course"] if kind == "live" else E["waku"]).fillna(E["waku"]).astype(int)
    if "inter" in extras:
        base = ["nat_win", "avg_st", "motor_2r"] + (["ex_diff"] if kind == "live" else [])
        for f in base:
            for k in range(2, 7):
                X[f"{f}_c{k}"] = X[f] * (c == k)
    if "form" in extras:
        X["form_missing"] = E["form"].isna().astype(float)
        X["form"] = E["form"].fillna(ctx["form_mean"])
    if "setsu" in extras:
        X["setsu_missing"] = E["setsu_pts"].isna().astype(float)
        X["setsu_pts"] = E["setsu_pts"].fillna(ctx["form_mean"])
        X["setsu_n"] = E["setsu_n"]
    if "neighbor" in extras:
        # 同じレースで「1つ内側のコース」の艇と比べる（1コースは0）
        t = pd.DataFrame(dict(rk=E["race_key"].to_numpy(), c=c.to_numpy(),
                              st=X["avg_st"].to_numpy(), win=X["nat_win"].to_numpy()), index=E.index)
        inner = t.assign(c=t["c"] + 1)[["rk", "c", "st", "win"]].drop_duplicates(["rk", "c"])
        m = t[["rk", "c"]].merge(inner, how="left", on=["rk", "c"])
        X["st_vs_inner"] = (t["st"].to_numpy() - m["st"].to_numpy())
        X["win_vs_inner"] = (t["win"].to_numpy() - m["win"].to_numpy())
        X[["st_vs_inner", "win_vs_inner"]] = X[["st_vs_inner", "win_vs_inner"]].fillna(0.0)
    if "wdir" in extras and kind == "live":
        s = np.array([ctx["wdir"].get(f"{j}|{w}", 0.0) for j, w in zip(E["jcd"], E["wind_dir"])])
        sw = s * E["wind"].fillna(0).to_numpy()
        X["wd_c1"] = sw * (c == 1)
        X["wd_c2"] = sw * (c == 2)
        X["wd_c3"] = sw * (c == 3)
        X["wd_out"] = sw * (c >= 4)
    return X


def tensor(E: pd.DataFrame, kind: str, extras: tuple, ctx: dict, mu=None, sd=None):
    E = E[~E["finish_code"].str.startswith("K")]
    X = build(E, kind, extras, ctx)
    Z, mu, sd = standardize(X, mu, sd)
    uniq, ridx = np.unique(E["race_key"].to_numpy(), return_inverse=True)
    slot = E["waku"].to_numpy() - 1
    win = (E["finish"] == 1).to_numpy()
    y = np.full(len(uniq), -1)
    y[ridx[win]] = slot[win]
    T, M = to_tensor(Z, ridx, slot, len(uniq))
    return T, M, y, uniq, list(X.columns), mu, sd


# ------------------------------------------------------------ 評価
def score(P, y, keys, pay, refund):
    """レースごとの結果（1着的中・対数損失・各券種の的中と払戻）と、自信度の帯ごとの集計。"""
    ok = y >= 0
    rows = []
    for i in np.flatnonzero(ok):
        key = keys[i]
        if key not in pay:
            continue
        pk = picks(P[i])
        r = dict(key=key, day=key.split("_")[0], top=float(P[i].max()),
                 hit1=int(P[i].argmax() == y[i]), ll=float(-np.log(P[i, y[i]] + 1e-15)))
        for bt in BETS:
            r[bt + "_hit"] = int(any(settle(bt, b["combo"], pay[key], set()) > 0 for b in pk[bt]))
            r[bt + "_ret"] = sum(settle(bt, b["combo"], pay[key], refund.get(key, set())) for b in pk[bt])
        rows.append(r)
    return pd.DataFrame(rows)


def summary(df: pd.DataFrame) -> dict:
    out = dict(races=int(len(df)), top1_acc=float(df["hit1"].mean()), logloss=float(df["ll"].mean()))
    for bt in BETS:
        out[bt] = dict(hit_rate=float(df[bt + "_hit"].mean()),
                       roi=float(df[bt + "_ret"].sum() / (100 * NPOINTS[bt] * len(df))))
    return out


def bands(df: pd.DataFrame) -> list:
    out = []
    cut = pd.cut(df["top"], BANDS, right=False)
    for b, g in df.groupby(cut, observed=True):
        out.append(dict(band=f"{b.left:.0%}-{min(b.right, 1):.0%}", races=int(len(g)),
                        share=float(len(g) / len(df)), mean_top=float(g["top"].mean()),
                        win_hit=float(g["win_hit"].mean()), win_roi=float(g["win_ret"].sum() / (100 * len(g))),
                        trifecta_hit=float(g["trifecta_hit"].mean()),
                        trifecta_roi=float(g["trifecta_ret"].sum() / (600 * len(g)))))
    return out


def paired(base: pd.DataFrame, new: pd.DataFrame, reps=2000) -> dict:
    """同じレースでの差（新−基準）。日単位で再抽出した95%参考区間つき。"""
    m = base.merge(new, on=["key", "day"], suffixes=("_b", "_n"))
    m["d1"] = m["hit1_n"] - m["hit1_b"]
    m["dll"] = m["ll_n"] - m["ll_b"]
    m["d3"] = m["trifecta_hit_n"] - m["trifecta_hit_b"]
    d = m.groupby("day")[["d1", "dll", "d3"]].agg(["sum", "count"])
    n = d[("d1", "count")].to_numpy()
    rng = np.random.default_rng(42)
    ids = rng.integers(len(n), size=(reps, len(n)))
    out = dict(races=int(len(m)))
    for col, scale in (("d1", 100), ("dll", 1), ("d3", 100)):
        s = d[(col, "sum")].to_numpy()
        boot = scale * s[ids].sum(1) / n[ids].sum(1)
        out[col] = dict(delta=float(scale * s.sum() / n.sum()),
                        ci95=[float(x) for x in np.quantile(boot, [.025, .975])])
    out["top1_points"] = out.pop("d1")
    out["logloss"] = out.pop("dll")
    out["trifecta6_points"] = out.pop("d3")
    return out


def market(R: pd.DataFrame) -> dict:
    """人気順に買った場合（人気1位から点数ぶん）。人気は締切後の最終オッズ。参考値。"""
    out = {}
    pays = R["pay"].map(json.loads)
    for bt in BETS:
        k = NPOINTS[bt]
        hits = ret = n = 0
        for p in pays:
            lst = p.get(bt) or []
            if not lst or any(x.get("pop") is None for x in lst):
                continue
            n += 1
            win = [x for x in lst if x["pop"] <= k]
            hits += int(bool(win))
            ret += sum(x["yen"] for x in win)
        if n:
            out[bt] = dict(races=n, points=k, hit_rate=hits / n, roi=ret / (100 * k * n))
    return out


# ------------------------------------------------------------ 本体
VARIANTS = {
    "pre": [(), ("inter",), ("form",), ("setsu",), ("neighbor",),
            ("inter", "form", "setsu", "neighbor")],
    "live": [(), ("inter",), ("wdir",), ("inter", "form", "setsu", "neighbor", "wdir")],
}


def name(extras: tuple) -> str:
    return "+".join(extras) if extras else "base"


def prepare(R, E):
    E = E.merge(R[["race_key", "title", "wind_dir"]], on="race_key", how="left")
    E["form"] = form_ema(E)
    E["setsu_pts"], E["setsu_n"] = setsu_form(E)
    return E


def run(R, E, valid_from: str, l2=1.0, variants=VARIANTS, log=print):
    E = prepare(R, E)
    tr, va = E[E["date"] < valid_from], E[E["date"] >= valid_from]
    Rva = R[R["date"] >= valid_from]
    pay = Rva.set_index("race_key")["pay"].map(json.loads).to_dict()
    refund = (va[va["finish_code"].str[0].isin(REFUND_CODES)]
              .groupby("race_key")["waku"].apply(set).to_dict())
    report = dict(training=[tr["date"].min(), tr["date"].max()],
                  validation=[va["date"].min(), va["date"].max()],
                  market_reference=market(Rva), models={})
    st_mean = float(tr["avg_st"].mean())
    form_mean = float(tr["form"].mean())
    for kind, vs in variants.items():
        vc = venue_course_table(tr, "course" if kind == "live" else "waku")
        ctx = dict(vc=vc, st_mean=st_mean, form_mean=form_mean,
                   wdir=wind_dir_table(tr, vc) if kind == "live" else {})
        va_k = with_waku_course(va) if kind == "live" else va
        base_df = None
        for extras in vs:
            t0 = time.time()
            T, M, y, _, cols, mu, sd = tensor(tr, kind, extras, ctx)
            ok = y >= 0
            w = fit(T[ok], M[ok], y[ok], l2=l2)
            Tv, Mv, yv, keys, _, _, _ = tensor(va_k, kind, extras, ctx, mu, sd)
            df = score(win_probs(Tv, Mv, w), yv, keys, pay, refund)
            res = summary(df)
            res["train_races"] = int(ok.sum())
            res["confidence_bands"] = bands(df)
            res["weights"] = {c: dict(label=LABELS.get(c) or EXTRA_LABELS.get(c, c), w=round(float(x), 4))
                              for c, x in sorted(zip(cols, w), key=lambda kv: -abs(kv[1]))}
            if extras:
                res["vs_base"] = paired(base_df, df)
            else:
                base_df = df
            if "wdir" in extras:
                res["wind_dir_table_size"] = len(ctx["wdir"])
            report["models"][f"{kind}:{name(extras)}"] = res
            log(f"{kind}:{name(extras):<30} 1着 {res['top1_acc']:.4f}  logloss {res['logloss']:.4f}  "
                f"3連単6点 {res['trifecta']['hit_rate']:.4f}  ({time.time() - t0:.0f}s)"
                + (f"  差 {res['vs_base']['top1_points']['delta']:+.2f}pt "
                   f"{res['vs_base']['top1_points']['ci95']}" if extras else ""))
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--valid-from", default="2025-12-05")
    ap.add_argument("--l2", type=float, default=1.0)
    ap.add_argument("--out", default=str(WORK / "features_report.json"))
    a = ap.parse_args()
    R, E, _ = load()
    rep = run(R, E, a.valid_from, a.l2)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1, allow_nan=False)
    print("保存:", a.out, "（公開モデルは変更していない）")


if __name__ == "__main__":
    main()
