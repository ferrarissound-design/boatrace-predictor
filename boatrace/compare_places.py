"""朝の3連単6点を時系列で比較する。公開用ファイルには書き込まない。"""
import argparse
import datetime as dt
import json

import numpy as np
import pandas as pd

from .config import WORK
from .features import raw_features
from .places import COMBOS, fit_stage, probabilities
from .train import REFUND_CODES, fit_kind, load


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


def inputs(rows, model):
    """着順や本番進入を入力しない。補完・標準化には学習期間の値だけを使う。"""
    data = rows.fillna(model["fill"])
    x = raw_features(data, "pre", model["venue_course"], model["st_mean"],
                     features=model["features"], form_mean=model.get("form_mean"))
    z = (x[model["features"]] - np.asarray(model["mean"])) / np.asarray(model["sd"])
    if not np.isfinite(z.to_numpy()).all():
        raise ValueError("特徴量に欠損または無限大があります")
    return z.to_numpy().reshape(-1, 6, len(z.columns))


def train(entries):
    st = float(entries.avg_st.mean())
    fm = float(entries.form.mean()) if "form" in entries and entries.form.notna().any() else None
    w, mu, sd, vc, n = fit_kind(entries, "pre", st, 1.0, form_mean=fm)
    rows, order = complete(entries)
    model = dict(first=w.tolist(), features=list(mu.index), mean=mu.tolist(), sd=sd.tolist(),
                 venue_course=vc, st_mean=st, form_mean=fm, first_races=n, place_races=len(order),
                 fill=entries[["motor_2r", "boat_2r"]].mean().to_dict())
    x = inputs(rows, model)
    model["second"] = fit_stage(x, order, 1)
    model["third"] = fit_stage(x, order, 2)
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


def compare(races, entries, model):
    rows, order = complete(entries)
    keys = rows.race_key.to_numpy()[::6]
    pay = races.set_index("race_key").pay
    codes = rows.finish_code.str[0].isin(REFUND_CODES).to_numpy().reshape(-1, 6)
    x = inputs(rows, model)
    names = ("harville", "conditional")
    totals = {k: dict(hits=0, yen=0, loss=0.) for k in names}
    days = {}
    only = dict.fromkeys(names, 0)
    combo_id = {s: i for i, s in enumerate(COMBOS)}
    for start in range(0, len(x), 512):
        batch = x[start:start + 512]
        # 予測は全順列で計算。実着順はこの後の採点でだけ参照する。
        probs = [probabilities(batch, model["first"]),
                 probabilities(batch, model["first"], model["second"], model["third"])]
        best = [np.argsort(-p, axis=1, kind="stable")[:, :6] for p in probs]
        for j in range(len(batch)):
            i = start + j
            key = keys[i]
            actual = "-".join(str(b + 1) for b in order[i])
            payouts = json.loads(pay.at[key]).get("trifecta", [])
            if len(payouts) != 1 or payouts[0]["combo"] != actual:
                continue
            target = combo_id[actual]
            refunds = set(np.flatnonzero(codes[i]) + 1)
            hits = []
            for k, p, picks in zip(names, probs, best):
                hit = int(target in picks[j])
                hits.append(hit)
                t = totals[k]
                t["hits"] += hit
                t["loss"] -= float(np.log(max(p[j, target], 1e-300)))
                t["yen"] += hit * int(payouts[0]["yen"])
                if refunds:
                    t["yen"] += 100 * sum(bool(refunds.intersection(map(int, COMBOS[c].split("-"))))
                                          for c in picks[j] if c != target)
            day = days.setdefault(key.split("_")[0], [0, 0])
            day[0] += 1
            day[1] += hits[1] - hits[0]
            if hits[0] != hits[1]:
                only["conditional" if hits[1] else "harville"] += 1
    n = sum(d[0] for d in days.values())
    if not n:
        raise ValueError("着順と3連単払戻を照合できたレースがありません")
    metrics = {k: dict(hits=t["hits"], hit_pct=100*t["hits"]/n,
                       roi_pct=100*t["yen"]/(600*n), log_loss=t["loss"]/n)
               for k, t in totals.items()}
    return dict(races=n, excluded=len(races)-n, days=len(days), metrics=metrics,
                unique_hits=only, delta_points=100*(only["conditional"]-only["harville"])/n,
                delta_day_bootstrap_95=interval(days))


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
    model = train(tr)
    model["training"] = [tr.date.min(), tr.date.max()]
    report = compare(races[races.date >= split], va, model)
    report.update(training=model["training"], validation=[va.date.min(), va.date.max()],
                  first_train_races=model["first_races"], place_train_races=model["place_races"])
    for name, data in (("places_model", model), ("places_report", report)):
        (WORK / f"{name}.json").write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf-8")
    print(f"朝の3連単各6点　比較 {report['races']:,} レース、除外 {report['excluded']:,} レース")
    for key, label in (("harville", "現行方式"), ("conditional", "着順別モデル")):
        m = report["metrics"][key]
        print(f"{label}　的中率 {m['hit_pct']:.2f}%　回収率 {m['roi_pct']:.2f}%　"
              f"対数損失 {m['log_loss']:.4f}　この方式だけ的中 {report['unique_hits'][key]:,} 件")
    print(f"的中率の差 {report['delta_points']:+.3f} ポイント")
    if report["delta_day_bootstrap_95"]:
        low, high = report["delta_day_bootstrap_95"]
        print(f"差の95%参考区間 {low:+.3f} ～ {high:+.3f} ポイント")
        if low <= 0 <= high:
            print("区間に0を含むため、的中率の優劣はまだ明確ではありません。")
    print("比較結果を work/places_report.json に保存しました。公開モデルは変更していません。")


if __name__ == "__main__":
    main()
