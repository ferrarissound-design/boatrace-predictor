"""学習と検証。

時系列で分ける: 検証開始日より前で学習し、検証開始日以降で評価する。
  - 場×コース1着率は学習期間だけから作る
  - 平均STは「その日より前」の成績だけから作る（features.racer_st_ema）
  - 勝率・2連率は番組表に載っている（そのレースより前の時点の）値
  - 直近の調子（form）は「その日より前」の着順点の指数平均（features.form_ema）
  - 今節の調子（setsu）は番組表の「今節成績」欄（前日まで）。当日予想と同じ計算
出力:
  site/data/model.json     重み（人間が読める形）・標準化の値・場×コース1着率
  site/data/racer_st.json  選手ごとの平均ST（毎日の自動処理で更新していく）
  site/data/racer_form.json 選手ごとの直近の着順点の指数平均（同上）
  docs/VALIDATION.md       検証結果
"""
import argparse
import datetime as dt
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .config import DATA, ROOT, VENUES, WORK
from .features import (FEATURES, LABELS, form_ema, raw_features, racer_st_ema, setsu_form,
                       venue_course_table)
from .model import fit, picks, settle, winning_payout, to_tensor, win_probs

REFUND_CODES = ("F", "L", "K")
NO_WINNER = -1
MULTIPLE_WINNERS = -2


def load():
    """戻り値: (レース表, 出走表, {"st": 平均ST, "form": 直近の調子})。後ろ2つは最終日までを反映した選手ごとの値"""
    R = pd.read_parquet(WORK / "races.parquet")
    E = pd.read_parquet(WORK / "entries.parquet")
    E["avg_st"], ema = racer_st_ema(E)
    E["form"], fema = form_ema(E)
    if "setsu_pts" not in E:
        # 今節成績の列が無い古い取り込み: 同じ場・同じ節タイトルの前日までの成績から作る（同じ定義）
        if "title" in R:
            t = E[["date", "jcd", "rno"]].merge(R[["date", "jcd", "rno", "title"]], how="left",
                                                on=["date", "jcd", "rno"])["title"]
            E["setsu_pts"], E["setsu_n"] = setsu_form(E.assign(title=t.fillna("").to_numpy()))
        else:
            E["setsu_pts"], E["setsu_n"] = np.nan, 0.0
    E = E.merge(R[["date", "jcd", "rno", "wind", "wave"]], on=["date", "jcd", "rno"], how="left")
    E["race_key"] = E["date"] + "_" + E["jcd"].astype(str) + "_" + E["rno"].astype(str)
    R["race_key"] = R["date"] + "_" + R["jcd"].astype(str) + "_" + R["rno"].astype(str)
    return R, E, dict(st=ema, form=fema)


def race_labels(entries: pd.DataFrame):
    """欠場を除いた出走表から1着の枠スロット(0〜5)を作る。1着なし・同着は負の値で区別する。"""
    keys, idx = np.unique(entries["race_key"].to_numpy(), return_inverse=True)
    slot = entries["waku"].to_numpy() - 1
    win = entries["finish"].eq(1).to_numpy(dtype=bool, na_value=False)
    counts = np.bincount(idx[win], minlength=len(keys))
    # 同じレースに複数の1着があると、単純な代入では入力順で正解が変わる。
    unique = win & (counts[idx] == 1)
    y = np.full(len(keys), NO_WINNER)
    y[counts > 1] = MULTIPLE_WINNERS
    y[idx[unique]] = slot[unique]
    return keys, idx, slot, y


def winner_mask(y):
    ok = y >= 0
    if not ok.any():
        raise ValueError("1着が一意に決まったレースがありません")
    return ok


def excluded_labels(y):
    return dict(no_winner=int((y == NO_WINNER).sum()), multiple_winners=int((y == MULTIPLE_WINNERS).sum()))


def design(E: pd.DataFrame, kind: str, vc: dict, st_mean: float, form_mean: float | None = None):
    """欠場(K)を除いた艇の特徴量とレースごとの1着ラベルを作る。"""
    E = E[~E["finish_code"].str.startswith("K")]
    X = raw_features(E, kind, vc, st_mean, form_mean=form_mean)
    return X, *race_labels(E)


def standardize(X: pd.DataFrame, mu=None, sd=None):
    if mu is None:
        mu, sd = X.mean(), X.std().replace(0, 1)
    return ((X - mu) / sd).values, mu, sd


def evaluate(R, E, kind, w, mu, sd, vc, st_mean, form_mean=None):
    X, uniq, ridx, slot, y = design(E, kind, vc, st_mean, form_mean)
    ok = winner_mask(y)
    Z, _, _ = standardize(X, mu, sd)
    T, M = to_tensor(Z, ridx, slot, len(uniq))
    P = win_probs(T, M, w)
    n = ok.sum()
    acc = float((P[ok].argmax(1) == y[ok]).mean())
    ll = float(-np.log(P[ok, y[ok]] + 1e-15).mean())
    base_acc = float((y[ok] == 0).mean())
    # 1号艇必勝のlog loss 比較用に、学習期間の1コース勝率を全レース一律に当てた場合
    # キャリブレーション
    bins = np.array([0, .05, .1, .2, .3, .4, .5, .6, .7, .8, 1.0001])
    pv, hv = P[ok][M[ok]], (np.arange(6)[None, :] == y[ok][:, None])[M[ok]]
    cal = []
    for a, b in zip(bins[:-1], bins[1:]):
        m = (pv >= a) & (pv < b)
        if m.sum():
            cal.append(dict(bin=f"{a:.0%}-{min(b,1):.0%}", n=int(m.sum()),
                            pred=float(pv[m].mean()), actual=float(hv[m].mean())))
    # 回収率（確率の高い順に買った場合）
    pay = R.set_index("race_key")["pay"].map(json.loads).to_dict()
    refund = (E[E["finish_code"].str[0].isin(REFUND_CODES)]
              .groupby("race_key")["waku"].apply(set).to_dict())
    roi = {k: dict(points=0, races=0, hits=0, ret=0) for k in
           ("win", "place", "exacta", "quinella", "trifecta")}
    per_venue = {}
    for i, key in enumerate(uniq):
        if not ok[i] or key not in pay:
            continue
        pk = picks(P[i])
        jcd = int(key.split("_")[1])
        pv_ = per_venue.setdefault(jcd, [0, 0])
        pv_[0] += 1
        pv_[1] += int(y[i] == 0)
        for bt, lst in pk.items():
            r = roi[bt]
            r["races"] += 1
            for b in lst:
                r["points"] += 1
                r["ret"] += settle(bt, b["combo"], pay[key], refund.get(key, set()))
            hit = any(winning_payout(bt, b["combo"], pay[key]) > 0 for b in lst)
            r["hits"] += int(hit)
    for r in roi.values():
        r["hit_rate"] = r["hits"] / max(r["races"], 1)
        r["roi"] = r["ret"] / max(r["points"] * 100, 1)
    return dict(races=int(n), excluded_labels=excluded_labels(y),
                top1_acc=acc, logloss=ll, logloss_uniform=float(np.log(6)),
                waku1_acc=base_acc, calibration=cal, roi=roi,
                course1_win_by_venue={VENUES[j]: v[1] / v[0] for j, v in sorted(per_venue.items())})


def with_waku_course(E: pd.DataFrame) -> pd.DataFrame:
    """進入コースを枠番に置き換える（予想時点で本番の進入は分からないため）"""
    E = E.copy()
    E["course"] = E["waku"].astype(float)
    return E


def with_exhibition_info(E: pd.DataFrame, R: pd.DataFrame, sample: dict):
    """標本レースについて、進入・展示タイム・気象を「直前情報ページ（展示時点）」の値に置き換える。
    実運用の直前予想と同じ情報だけで予想した場合を再現する。"""
    keys = [k for k, v in sample.items() if v["ready"]]
    E = E[E["race_key"].isin(keys)].copy()
    R = R[R["race_key"].isin(keys)].copy()
    course, ex, wind, wave = [], [], [], []
    for k, w in zip(E["race_key"], E["waku"]):
        s = sample[k]
        b = s["boats"].get(str(int(w)), {})
        course.append(b.get("course"))
        ex.append(b.get("exhibition"))
        wind.append(s["weather"].get("wind"))
        wave.append(s["weather"].get("wave"))
    E["course"] = pd.array(course, dtype="Float64").astype(float)
    E["exhibition"] = pd.array(ex, dtype="Float64").astype(float)
    E["wind"] = pd.array(wind, dtype="Float64").astype(float)
    E["wave"] = pd.array(wave, dtype="Float64").astype(float)
    return E, R


def fit_kind(tr, kind, st_mean, l2, live_course="actual", form_mean=None):
    """戻り値: (重み, 平均, 標準偏差, 場×コース表, 学習レース数)"""
    if kind == "live" and live_course == "waku":
        tr = with_waku_course(tr)
    course_col = "course" if kind == "live" else "waku"
    vc = venue_course_table(tr, course_col)
    X, uniq, ridx, slot, y = design(tr, kind, vc, st_mean, form_mean)
    ok = winner_mask(y)
    Z, mu, sd = standardize(X)
    T, M = to_tensor(Z, ridx, slot, len(uniq))
    w = fit(T[ok], M[ok], y[ok], l2=l2)
    return w, mu, sd, vc, int(ok.sum())


def model_entry(kind, w, mu, sd, vc):
    return dict(
        features=FEATURES[kind],
        weights={f: dict(label=LABELS[f], w=float(wi), mean=float(mu[f]), sd=float(sd[f]),
                         w_raw=float(wi / sd[f]))
                 for f, wi in zip(FEATURES[kind], w)},
        venue_course=vc,
    )


def brief(r):
    return dict(races=r["races"], top1_acc=round(r["top1_acc"], 4), logloss=round(r["logloss"], 4),
                waku1_acc=round(r["waku1_acc"], 4),
                roi={bt: dict(hit_rate=round(x["hit_rate"], 4), roi=round(x["roi"], 4))
                     for bt, x in r["roi"].items()})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--valid-from", required=True, help="検証開始日 YYYY-MM-DD")
    ap.add_argument("--l2", type=float, default=1.0)
    ap.add_argument("--live-course", choices=("actual", "waku"), default="actual",
                    help="直前モデルの学習で使う進入コース。actual=成績ファイルの本番進入、waku=枠番")
    ap.add_argument("--save-model", action="store_true",
                    help="全期間で学習し直して site/data/model.json と racer_st.json を書き換える"
                         "（指定しなければ検証だけで、学習済みモデルは触らない）")
    ap.add_argument("--report", default=str(WORK / "validation.json"))
    a = ap.parse_args()
    R, E, emas = load()
    tr = E[E["date"] < a.valid_from]
    va = E[E["date"] >= a.valid_from]
    Rva = R[R["date"] >= a.valid_from]
    st_mean = float(tr["avg_st"].mean())
    fm = float(tr["form"].mean())
    out_model = dict(created=dt.datetime.now().isoformat(timespec="seconds"),
                     train=[tr["date"].min(), tr["date"].max()],
                     valid=[va["date"].min(), va["date"].max()], st_mean=st_mean, form_mean=fm,
                     live_course=a.live_course, models={})
    report = {}
    fitted = {}
    for kind in ("pre", "live"):
        w, mu, sd, vc, n = fit_kind(tr, kind, st_mean, a.l2, a.live_course, fm)
        fitted[kind] = (w, mu, sd, vc)
        # live の基本の検証は「予想時点で分かる情報だけ」: 進入は枠番で代用する
        va_k = with_waku_course(va) if kind == "live" else va
        report[kind] = evaluate(Rva, va_k, kind, w, mu, sd, vc, st_mean, fm)
        report[kind]["train_races"] = n
        report[kind]["note"] = ("進入=枠番で代用（予想時点で分かる情報だけ）" if kind == "live" else "番組表だけ")
        print(kind, json.dumps(brief(report[kind]), ensure_ascii=False))
    # 参考: 本番の進入コース（成績ファイル）を使った検証。予想時点では分からないので実力より高く出る
    w, mu, sd, vc = fitted["live"]
    report["live_actual_course_reference"] = evaluate(Rva, va, "live", w, mu, sd, vc, st_mean, fm)
    report["live_actual_course_reference"]["note"] = "参考値。本番の進入コースを使っており、実運用の精度ではない"
    print("live(参考: 本番進入)", json.dumps(brief(report["live_actual_course_reference"]), ensure_ascii=False))
    # 標本: 直前情報ページ（展示時点）の進入・展示タイム・気象で予想した場合（実運用と同じ条件）
    sp = WORK / "exhibition_sample.json"
    if sp.exists():
        sample = json.loads(sp.read_text())
        Es, Rs = with_exhibition_info(va, Rva, sample)
        keys = set(Es["race_key"])
        va_s = va[va["race_key"].isin(keys)]
        Rva_s = Rva[Rva["race_key"].isin(keys)]
        res = {}
        wp, mup, sdp, vcp = fitted["pre"]
        res["pre"] = evaluate(Rva_s, va_s, "pre", wp, mup, sdp, vcp, st_mean, fm)
        res["live_exhibition"] = evaluate(Rs, Es, "live", w, mu, sd, vc, st_mean, fm)
        res["live_actual_course_reference"] = evaluate(Rva_s, va_s, "live", w, mu, sd, vc, st_mean, fm)
        res["live_waku_course"] = evaluate(Rva_s, with_waku_course(va_s), "live", w, mu, sd, vc, st_mean, fm)
        # 展示時点の進入と本番の進入がどれだけ違うか
        m = Es[["race_key", "waku", "course"]].merge(
            va_s[["race_key", "waku", "course"]], on=["race_key", "waku"], suffixes=("_ex", "_actual"))
        m = m.dropna()
        res["course_match"] = dict(boats=int(len(m)), same=float((m["course_ex"] == m["course_actual"]).mean()),
                                   races_all_same=float(m.assign(s=m["course_ex"] == m["course_actual"])
                                                        .groupby("race_key")["s"].all().mean()))
        mx = Es[["race_key", "waku", "exhibition"]].merge(
            va_s[["race_key", "waku", "exhibition"]], on=["race_key", "waku"], suffixes=("_page", "_k")).dropna()
        res["exhibition_match"] = dict(boats=int(len(mx)),
                                       same=float((mx["exhibition_page"] - mx["exhibition_k"]).abs().lt(0.005).mean()))
        res["sample_races"] = len(keys)
        report["exhibition_sample"] = res
        for k in ("pre", "live_exhibition", "live_actual_course_reference", "live_waku_course"):
            print("標本", k, json.dumps(brief(res[k]), ensure_ascii=False))
        print("標本 進入一致", res["course_match"])
    Path(a.report).write_text(json.dumps(report, ensure_ascii=False, indent=1))
    if not a.save_model:
        print("検証のみ（--save-model なし）。site/data/model.json は変更していない")
        return
    # 本番用: 全期間で学習し直す（検証で決めた設定のまま）
    st_mean_all = float(E["avg_st"].mean())
    fm_all = float(E["form"].mean())
    for kind in ("pre", "live"):
        w, mu, sd, vc, _ = fit_kind(E, kind, st_mean_all, a.l2, a.live_course, fm_all)
        out_model["models"][kind] = model_entry(kind, w, mu, sd, vc)
    out_model["st_mean"] = st_mean_all
    out_model["form_mean"] = fm_all
    out_model["final_fit"] = [E["date"].min(), E["date"].max()]
    out_model["version"] = out_model["created"]
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "model.json").write_text(json.dumps(out_model, ensure_ascii=False, indent=1))
    for name, key in (("racer_st.json", "st"), ("racer_form.json", "form")):
        (DATA / name).write_text(json.dumps(
            dict(as_of=E["date"].max(), ema={str(k): round(v, 4) for k, v in emas[key].items()}),
            ensure_ascii=False))


if __name__ == "__main__":
    main()
