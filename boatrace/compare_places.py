"""朝・直前の3連単6点を時系列で比較する。公開用ファイルには書き込まない。"""
import argparse
import datetime as dt
import json

import numpy as np
import pandas as pd
from scipy.special import softmax

from .config import WORK
from .features import FEATURES, PLACE_FEATURES, raw_features, venue_course_table
from .places import COMBOS, PAIR_L2, fit_stage, probabilities
from .train import REFUND_CODES, fit_kind, load, with_waku_course


def complete(entries):
    """番組表と照合できた6艇と、一意に決まった上位3着があるレース。"""
    counts = pd.crosstab(entries.race_key, entries.waku).reindex(columns=range(1, 7), fill_value=0)
    valid = counts.eq(1).all(axis=1)
    top = entries[entries.finish.isin([1, 2, 3])]
    ranks = pd.crosstab(top.race_key, top.finish).reindex(columns=[1, 2, 3], fill_value=0)
    keys = counts.index[valid].intersection(ranks.index[ranks.eq(1).all(axis=1)])
    if not len(keys):
        raise ValueError("比較可能な6艇のレースがありません")
    rows = entries[entries.race_key.isin(keys)].sort_values(["race_key", "waku"])
    order = rows[rows.finish.isin([1, 2, 3])].sort_values(["race_key", "finish"])
    return rows, order.waku.to_numpy().reshape(-1, 3) - 1


def inputs(rows, model, kind="pre"):
    """着順や本番進入（朝用）を入力しない。補完・標準化には学習期間の値だけを使う。"""
    data = rows.fillna(model["fill"])
    if kind == "live":
        missing = [c for c in ("course", "exhibition", "wind", "wave") if c not in data.columns]
        if missing:
            data = data.assign(**{c: np.nan for c in missing})
    x = raw_features(data, kind, model["venue_course"], model["st_mean"],
                     features=model["features"], form_mean=model.get("form_mean"))
    z = (x[model["features"]] - np.asarray(model["mean"])) / np.asarray(model["sd"])
    if not np.isfinite(z.to_numpy()).all():
        raise ValueError("特徴量に欠損または無限大があります")
    return z.to_numpy().reshape(-1, 6, len(z.columns))


def first_place(rows, first):
    """1着モデル自身の前処理での入力・重み・1着確率（本番の model.json と同じ尺度）。"""
    z = inputs(rows, first, "pre")
    w = np.asarray(first["weights"])
    return z, w, softmax(z @ w, axis=1)


def fit_places(entries, kind="pre", *, features=None, pair_l2: float | None = PAIR_L2, live_course="waku"):
    """2着・3着の着順別モデルを学習する。"""
    data = with_waku_course(entries) if (kind == "live" and live_course == "waku" and "waku" in entries) else entries
    if kind == "live":
        missing = [c for c in ("course", "exhibition", "wind", "wave") if c not in data.columns]
        if missing:
            data = data.assign(**{c: np.nan for c in missing})
    st = float(data.avg_st.mean())
    fm = float(data.form.mean()) if "form" in data and data.form.notna().any() else None
    feats = list(features) if features is not None else PLACE_FEATURES[kind]
    active = data[~data["finish_code"].str.startswith("K")]
    course_col = "course" if kind == "live" else "waku"
    vc = venue_course_table(active, course_col)
    fill = {k: float(v) for k, v in data[["motor_2r", "boat_2r"]].mean().items()}
    raw_all = raw_features(active.fillna(fill), kind, vc, st, features=feats, form_mean=fm)
    mu = raw_all.mean()
    sd = raw_all.std()
    sd = sd.where(sd > 1e-8, 1.0)
    rows, order = complete(data)
    sub = dict(features=feats, mean=np.round(mu, 6).tolist(), sd=np.round(sd, 6).tolist(),
               venue_course=vc, st_mean=st, form_mean=fm, place_races=len(order), fill=fill)
    if kind == "live":
        sub["live_course"] = live_course
    x = inputs(rows, sub, kind=kind)
    sub["second"] = fit_stage(x, order, 1)
    sub["third"] = fit_stage(x, order, 2, pair_l2=pair_l2)
    return sub


def train(entries, live_course="waku"):
    st = float(entries.avg_st.mean())
    fm = float(entries.form.mean()) if "form" in entries and entries.form.notna().any() else None
    w, mu1, sd1, vc1, n = fit_kind(entries, "pre", st, 1.0, form_mean=fm)
    pre_sub = fit_places(entries, "pre", features=PLACE_FEATURES["pre"], pair_l2=PAIR_L2)
    # 1着確率は既存の1着モデルのまま比べる。着順別モデルとは欠損の補完と標準化の値が違うので、
    # 1着モデル自身の前処理（欠場を除いた艇の平均で補完、fit_kind の平均・標準偏差）を別に持つ
    active = entries[~entries["finish_code"].str.startswith("K")]
    first = dict(weights=np.asarray(w).tolist(), features=list(mu1.index), mean=mu1.tolist(),
                 sd=sd1.tolist(), venue_course=vc1, st_mean=st, form_mean=fm,
                 fill={k: float(v) for k, v in active[["motor_2r", "boat_2r"]].mean().items()})
    model = dict(first=first, first_races=n, **pre_sub)
    model["live"] = fit_places(entries, "live", features=PLACE_FEATURES["live"],
                               pair_l2=PAIR_L2, live_course=live_course)
    return model


def interval(days):
    """同じ日のレースをまとめて再抽出する、的中率差の参考区間。"""
    if len(days) < 2:
        return None
    rng = np.random.default_rng(42)
    n, delta = np.asarray(list(days.values())).T
    ids = rng.integers(len(n), size=(2000, len(n)))
    diff = 100 * delta[ids].sum(1) / n[ids].sum(1)
    return np.quantile(diff, [.025, .975]).tolist()


def evaluate_variants(races, rows, order, variants: dict[str, tuple], *, return_mask=False):
    """variants: {名前: (x, first_w, second, third, win_probs)} を同じレース集合で一括採点する。

    1着も比較するときは return_mask=True で、払戻と照合できたレースのマスクも返す。
    """
    keys = rows.race_key.to_numpy()[::6]
    pay = races.set_index("race_key").pay
    codes = rows.finish_code.str[0].isin(REFUND_CODES).to_numpy().reshape(-1, 6)
    names = tuple(variants)
    totals = {k: dict(hits=0, yen=0, loss=0.) for k in names}
    per_day_hits = {k: {} for k in names}
    race_hits = {k: [] for k in names}
    day_counts = {}
    matched = np.zeros(len(order), dtype=bool)
    combo_id = {s: i for i, s in enumerate(COMBOS)}
    for start in range(0, len(order), 512):
        end = start + 512
        probs = {}
        best = {}
        for k, (vx, fw, sec, thd, vw) in variants.items():
            w_slice = vw[start:end] if vw is not None else None
            if sec and "scenario" in sec:
                sec = dict(sec, scenario=sec["scenario"][start:end])
            p = probabilities(vx[start:end], fw, sec, thd, win=w_slice)
            probs[k] = p
            best[k] = np.argsort(-p, axis=1, kind="stable")[:, :6]
        for j in range(end - start if end <= len(order) else len(order) - start):
            i = start + j
            key = keys[i]
            actual = "-".join(str(b + 1) for b in order[i])
            payouts = json.loads(pay.at[key]).get("trifecta", [])
            if len(payouts) != 1 or payouts[0]["combo"] != actual:
                continue
            matched[i] = True
            target = combo_id[actual]
            refunds = set(np.flatnonzero(codes[i]) + 1)
            dkey = key.split("_")[0]
            day_counts[dkey] = day_counts.get(dkey, 0) + 1
            for k in names:
                p, picks = probs[k], best[k]
                hit = int(target in picks[j])
                race_hits[k].append(hit)
                per_day_hits[k][dkey] = per_day_hits[k].get(dkey, 0) + hit
                t = totals[k]
                t["hits"] += hit
                t["loss"] -= float(np.log(max(p[j, target], 1e-300)))
                t["yen"] += hit * int(payouts[0]["yen"])
                if refunds:
                    t["yen"] += 100 * sum(bool(refunds.intersection(map(int, COMBOS[c].split("-"))))
                                          for c in picks[j] if c != target)
    n = sum(day_counts.values())
    if not n:
        raise ValueError("着順と3連単払戻を照合できたレースがありません")
    metrics = {k: dict(hits=t["hits"], hit_pct=100 * t["hits"] / n,
                       roi_pct=100 * t["yen"] / (600 * n), log_loss=t["loss"] / n)
               for k, t in totals.items()}

    def diff_between(base_k: str, new_k: str):
        hb = np.asarray(race_hits[base_k])
        hn = np.asarray(race_hits[new_k])
        only = {
            base_k: int(((hb == 1) & (hn == 0)).sum()),
            new_k: int(((hn == 1) & (hb == 0)).sum()),
        }
        days = {d: [cnt, per_day_hits[new_k].get(d, 0) - per_day_hits[base_k].get(d, 0)]
                for d, cnt in day_counts.items()}
        return dict(unique_hits=only,
                    delta_points=100 * (only[new_k] - only[base_k]) / n,
                    delta_day_bootstrap_95=interval(days))

    result = n, len(day_counts), metrics, diff_between
    return (*result, matched) if return_mask else result


def compare(races, entries, model, extra_pre: dict | None = None, live_bundle: dict | None = None):
    rows, order = complete(entries)
    x = inputs(rows, model, "pre")
    z1, w1, win_pre = first_place(rows, model["first"])
    variants = {
        "harville": (z1, w1, None, None, None),
        "conditional": (x, None, model["second"], model["third"], win_pre),
    }
    if extra_pre:
        for k, sub in extra_pre.items():
            variants[k] = (inputs(rows, sub, "pre"), None, sub["second"], sub["third"], win_pre)
    n, n_days, metrics, diff_fn = evaluate_variants(races, rows, order, variants)
    vs_harville = diff_fn("harville", "conditional")
    out = dict(races=n, excluded=len(races) - n, days=n_days, metrics=metrics,
               unique_hits=vs_harville["unique_hits"],
               delta_points=vs_harville["delta_points"],
               delta_day_bootstrap_95=vs_harville["delta_day_bootstrap_95"])
    if extra_pre and "conditional_v1" in metrics:
        out["vs_v1"] = diff_fn("conditional_v1", "conditional")
    if live_bundle:
        rows_lv = with_waku_course(rows)
        w_lv, mu_lv, sd_lv, vc_lv = live_bundle["first_live"]
        st_lv, fm_lv = live_bundle["st_mean"], live_bundle["form_mean"]
        raw_lv = raw_features(rows_lv, "live", vc_lv, st_lv, features=FEATURES["live"], form_mean=fm_lv)
        z_lv = ((raw_lv[FEATURES["live"]] - mu_lv) / sd_lv).to_numpy().reshape(-1, 6, len(FEATURES["live"]))
        win_lv = softmax(z_lv @ w_lv, axis=1)
        lv_vars = {
            "harville": (z_lv, w_lv, None, None, None),
            "pre_places_v2": (x, None, model["second"], model["third"], win_lv),
        }
        for k, (sub, sub_kind) in live_bundle["models"].items():
            src = rows_lv if sub_kind == "live" else rows
            lv_vars[k] = (inputs(src, sub, sub_kind), None, sub["second"], sub["third"], win_lv)
        _, _, lv_metrics, lv_diff = evaluate_variants(races, rows_lv, order, lv_vars)
        base_lv = "pre_places_v1" if "pre_places_v1" in lv_metrics else "harville"
        out["live"] = dict(
            note="進入=枠番で代用（予想時点で分かる情報だけ）",
            metrics=lv_metrics,
            vs_base={k: lv_diff(base_lv, k) for k in lv_metrics if k != base_lv},
        )
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--valid-from", type=dt.date.fromisoformat, default="2025-12-05")
    args = parser.parse_args()
    for name in ("entries.parquet", "races.parquet"):
        if not (WORK / name).is_file():
            parser.error(f"{WORK / name} が必要です。取り込み済みのPCで実行してください。")
    races, entries, _ = load()
    split = args.valid_from.isoformat()
    tr, va = entries[entries.date < split], entries[entries.date >= split]
    if tr.empty or va.empty:
        parser.error("学習期間と検証期間の両方にデータが必要です")
    model = train(tr, live_course="waku")
    model["training"] = [tr.date.min(), tr.date.max()]
    v1_pre = fit_places(tr, "pre", features=FEATURES["pre"], pair_l2=None)
    pair_only = fit_places(tr, "pre", features=FEATURES["pre"], pair_l2=PAIR_L2)
    live_bundle = None
    if {"course", "exhibition"}.issubset(tr.columns):
        st = float(tr.avg_st.mean())
        fm = float(tr.form.mean()) if "form" in tr and tr.form.notna().any() else None
        w_lv, mu_lv, sd_lv, vc_lv, _ = fit_kind(tr, "live", st, 1.0, "actual", form_mean=fm)
        live_actual = fit_places(tr, "live", features=PLACE_FEATURES["live"], pair_l2=PAIR_L2, live_course="actual")
        live_bundle = dict(
            first_live=(w_lv, mu_lv, sd_lv, vc_lv),
            st_mean=st, form_mean=fm,
            models={
                "pre_places_v1": (v1_pre, "pre"),
                "live_places_waku": (model["live"], "live"),
                "live_places_actual": (live_actual, "live"),
            },
        )
    report = compare(
        races[races.date >= split], va, model,
        extra_pre={"conditional_v1": v1_pre, "conditional_pair": pair_only},
        live_bundle=live_bundle,
    )
    report.update(training=model["training"], validation=[va.date.min(), va.date.max()],
                  first_train_races=model["first_races"], place_train_races=model["place_races"])
    for name, data in (("places_model", model), ("places_report", report)):
        (WORK / f"{name}.json").write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf-8")
    print(f"朝の3連単各6点　比較 {report['races']:,} レース、除外 {report['excluded']:,} レース")
    for key, label in (("harville", "Harville"), ("conditional_v1", "旧着順別(v1)"),
                       ("conditional_pair", "v1+3艇展開"), ("conditional", "新着順別(v2)")):
        if key in report["metrics"]:
            m = report["metrics"][key]
            print(f"  [朝] {label:12s} 的中率 {m['hit_pct']:.2f}%  回収率 {m['roi_pct']:.2f}%  対数損失 {m['log_loss']:.4f}")
    if "vs_v1" in report:
        d = report["vs_v1"]
        ci = d["delta_day_bootstrap_95"]
        ci_s = f" [{ci[0]:+.3f}, {ci[1]:+.3f}]" if ci else ""
        print(f"  [朝] v2 - 旧v1: {d['delta_points']:+.3f}pt{ci_s}")
    if "live" in report:
        for key, label in (("harville", "Harville"), ("pre_places_v1", "旧本番(朝v1)"),
                           ("pre_places_v2", "朝v2流用"), ("live_places_waku", "直前v2(枠学習)"),
                           ("live_places_actual", "直前v2(進入学習)")):
            if key in report["live"]["metrics"]:
                m = report["live"]["metrics"][key]
                print(f"  [直前] {label:14s} 的中率 {m['hit_pct']:.2f}%  回収率 {m['roi_pct']:.2f}%  対数損失 {m['log_loss']:.4f}")
        for key in ("pre_places_v2", "live_places_waku", "live_places_actual"):
            d = report["live"]["vs_base"].get(key)
            if d:
                ci = d["delta_day_bootstrap_95"]
                ci_s = f" [{ci[0]:+.3f}, {ci[1]:+.3f}]" if ci else ""
                print(f"  [直前] {key} - 旧本番: {d['delta_points']:+.3f}pt{ci_s}")
    print("比較結果を work/places_report.json に保存しました。公開モデルは変更していません。")


if __name__ == "__main__":
    main()
