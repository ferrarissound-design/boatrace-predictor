"""朝・直前の木を独立に更新。採用するのは未学習日で比較した重みそのもの。"""
import datetime as dt
import gc
import hashlib
import json

import lightgbm as lgb
import numpy as np
import pandas as pd
from scipy.special import softmax

from . import dataset, motor
from .compare_gbm import course_history, export_candidate
from .compare_live_gbm import STAGES, deployed_first, matrices, train_stages
from .compare_places import evaluate_variants, inputs
from .config import DATA, JST, ROOT
from .features import FEATURES, raw_features
from .train import load


def split_day(dates, cutoff):
    new = sorted(set(d for d in dates if d > cutoff))
    if len(new) < 6:
        return None
    return new[-min(14, max(3, len(new) // 3))]


def accept(n, metrics):
    a, b = metrics["current"], metrics["candidate"]
    return (n >= 300 and b["log_loss"] < a["log_loss"]
            and b["first_hits"] >= a["first_hits"]
            and b["hits"] >= a["hits"] and b["roi_pct"] >= a["roi_pct"])


def predict(tree, x):
    model = lgb.Booster(model_str=tree)
    return model.predict(x, raw_score=True, num_threads=2).reshape(-1, 6)


def morning_scores(m, rows, history):
    fill = {k: m["mean"][k] for k in ("motor_2r", "boat_2r")}
    raw = raw_features(rows.fillna(fill), "pre", m["venue_course"], m["st_mean"],
                       features=FEATURES["pre"], form_mean=m["form_mean"])
    raw = raw.join(history.loc[rows.index])
    z = (raw[m["features"]] - pd.Series(m["mean"])) / pd.Series(m["sd"])
    return predict(m["tree"], z[m["features"]].to_numpy())


def earlier_podium(entries):
    """同一日・場で同じ選手が前走で入った3着以内の順位。未出走・圏外は0。"""
    ordered = entries.sort_values("rno")
    previous = ordered.groupby(["date", "jcd", "toban"]).finish.shift()
    return previous.where(previous.isin([1, 2, 3]), 0).reindex(entries.index)


def compare(kind, old, new, races, va, history, first, pm, table, motor_params):
    rows, order, scores, z, x = matrices(va, history.drop(columns="earlier_podium", errors="ignore"), first, pm["live"])
    extra = motor.lookup(rows, table)
    places = pm
    if kind == "live":
        places = pm["live"]
        extra = motor.with_exhibition(extra, rows)
    else:
        z = inputs(rows, pm)
    if list(extra) != motor_params["features"]:
        raise ValueError("機力の特徴量が一致しません")
    w = motor_params["weights"]
    mx = extra.to_numpy().reshape(len(order), 6, -1)
    variants = {}
    for name, m in (("current", old), ("candidate", new)):
        second, third = places["second"], places["third"]
        if kind == "live":
            live_x = x
            if m.get("earlier_podium"):
                live_x = np.dstack((x, history.loc[rows.index, "earlier_podium"].to_numpy().reshape(-1, 6)))
            flat = live_x.reshape(-1, live_x.shape[-1])
            a, b, c = [predict(m["trees"][k], flat) for k in STAGES]
            win = scores + a
            augmented = np.dstack((z, b, c))
            second = dict(second, weights=second["weights"] + [1., 0.])
            third = dict(third, weights=third["weights"] + [0., 1.])
        else:
            win = morning_scores(m, rows, history)
            augmented = np.dstack((z, mx))
            second = dict(second, weights=second["weights"] + w[1])
            third = dict(third, weights=third["weights"] + w[2])
        variants[name] = (augmented, None, second, third, softmax(win + mx @ w[0], axis=1))
    n, days, metrics, _, matched = evaluate_variants(races, rows, order, variants, return_mask=True)
    for key, variant in variants.items():
        metrics[key]["first_hits"] = int((variant[-1][matched].argmax(axis=1) == order[matched, 0]).sum())
    return dict(validation=[va.date.min(), va.date.max()], races=n, days=days,
                metrics=metrics, accepted=accept(n, metrics))


def digest(name):
    return hashlib.sha256((DATA / name).read_bytes()).hexdigest()


def main():
    def read(name):
        return json.loads((DATA / name).read_text())

    base, pm, motors = map(read, ("model.json", "places_model.json", "motor_model.json"))
    first = deployed_first(base)
    if any(digest(k) != v for k, v in motors["base"].items()):
        raise ValueError("機力補正と基準モデルが不一致")
    start, end = pm["training"]
    yesterday = dt.datetime.now(JST).date() - dt.timedelta(days=1)
    r, e, missing = dataset.build(dt.date.fromisoformat(start), yesterday, cached_only=True)
    del r, e
    gc.collect()
    races, entries, _ = load()
    latest = entries.date.max()
    print("最新", latest, "欠け日", missing)
    if (yesterday - dt.date.fromisoformat(latest)).days > 2 or any(d["date"] <= end for d in missing):
        raise ValueError("学習キャッシュが古いか、基準期間が欠けています")
    report_path = ROOT / "docs/refresh.json"
    if report_path.exists():
        previous = json.loads(report_path.read_text())
        gaps = {d["date"] for d in previous["missing"]}
        if latest < previous["latest"] or any(
                d["date"] <= previous["latest"] and d["date"] not in gaps for d in missing):
            raise ValueError("前回取り込めた学習データが失われています")
    history = course_history(entries)
    table, _ = motor.windows(motor.daily_stats(entries))
    report = dict(latest=latest, missing=missing)
    for kind in ("pre", "live"):
        filename = f"gbm_{kind}.json"
        old = read(filename)
        cutoff = old["training"][1]
        split = split_day(entries.date.unique(), max(cutoff, end, base["final_fit"][1]))
        if not split:
            report[kind] = dict(current=cutoff, accepted=False, reason="insufficient_new_days")
            continue
        tr, va = entries[entries.date < split], entries[entries.date >= split]
        print(kind, tr.date.max(), split)
        if kind == "pre":
            new = export_candidate(tr, "gbm_course", 150)
            del new["totals"]
        else:
            history["earlier_podium"] = earlier_podium(entries)
            trees = train_stages(tr, history, first, pm["live"], 80)
            new = dict(training=[start, tr.date.max()], base=old["base"], earlier_podium=True,
                       trees={k: t.model_to_string() for k, t in trees.items()})
        result = compare(kind, old, new, races, va, history, first, pm, table, motors[kind])
        report[kind] = dict(current=cutoff, candidate=tr.date.max(), **result)
        print(report[kind])
        if result["accepted"]:
            (DATA / filename).write_text(json.dumps(new, allow_nan=False))
            motors["base"][filename] = digest(filename)
    (DATA / "motor_model.json").write_text(json.dumps(motors, indent=2, allow_nan=False) + "\n")
    path = DATA / "scenario_model.json"
    if path.exists():
        from .compare_scenario import refresh as refresh_scenario

        candidate, report["scenario"] = refresh_scenario(races, entries, read(path.name))
        if candidate is not None:
            path.write_text(json.dumps(candidate, allow_nan=False) + "\n")
    report_path.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
