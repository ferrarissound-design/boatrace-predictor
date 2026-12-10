"""（計測用・一時）朝の3連単比較で、1着モデルの尺度を直す前と後を同じデータ・同じ学習結果で比べる。
公式サイトにはアクセスしない。work/ の Parquet だけを使う。"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.special import softmax

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from boatrace import compare_places as cp  # noqa: E402
from boatrace.config import WORK  # noqa: E402
from boatrace.features import FEATURES  # noqa: E402
from boatrace.places import PAIR_L2  # noqa: E402
from boatrace.train import load  # noqa: E402


def first_place_stats(win, order):
    y = order[:, 0]
    p = win[np.arange(len(y)), y]
    return dict(top1_acc=float((win.argmax(1) == y).mean()), log_loss=float(-np.log(p + 1e-15).mean()))


def main():
    split = "2025-12-05"
    races, entries, _ = load()
    tr, va = entries[entries.date < split], entries[entries.date >= split]
    model = cp.train(tr, live_course="waku")  # 修正後：model["first"] は1着モデル自身の前処理つき
    first = model["first"]
    v1_pre = cp.fit_places(tr, "pre", features=FEATURES["pre"], pair_l2=None)
    pair_only = cp.fit_places(tr, "pre", features=FEATURES["pre"], pair_l2=PAIR_L2)

    # 尺度の食い違い（共通の特徴量）
    diff = {}
    for f in first["features"]:
        i, j = first["features"].index(f), model["features"].index(f)
        dm, ds = model["mean"][j] - first["mean"][i], model["sd"][j] / first["sd"][i]
        # 着順別側は小数6桁に丸めて保存するので、丸め以上の差だけを載せる
        if abs(dm) > 1e-5 * max(1.0, abs(first["mean"][i])) or abs(ds - 1) > 1e-5:
            diff[f] = dict(mean_first=first["mean"][i], mean_places=model["mean"][j],
                           sd_first=first["sd"][i], sd_places=model["sd"][j])
    act_tr = tr[~tr.finish_code.str.startswith("K")]
    act_va = va[~va.finish_code.str.startswith("K")]
    nan_counts = {c: dict(train_active=int(act_tr[c].isna().sum()), train_all=int(tr[c].isna().sum()),
                          valid_active=int(act_va[c].isna().sum()), valid_all=int(va[c].isna().sum()))
                  for c in ("motor_2r", "boat_2r")}
    fills = dict(first=first["fill"], places=model["fill"])

    rows, order = cp.complete(va)
    rv = races[races.date >= split]
    x = cp.inputs(rows, model, "pre")
    # 修正前（PR#21のまま）：1着の重みを末尾0埋めし、着順別モデルの尺度 x に掛ける
    w_old = np.asarray(first["weights"] + [0.0] * (len(model["features"]) - len(first["weights"])))
    win_old = softmax(x @ w_old, axis=1)
    z1, w1, win_new = cp.first_place(rows, first)

    out = dict(scale_diff=diff, nan_counts=nan_counts, fills=fills,
               win_prob=dict(max_abs_diff=float(np.abs(win_new - win_old).max()),
                             mean_abs_diff=float(np.abs(win_new - win_old).mean()),
                             races_argmax_changed=int((win_new.argmax(1) != win_old.argmax(1)).sum()),
                             races=len(order)),
               first_place=dict(before=first_place_stats(win_old, order),
                                after=first_place_stats(win_new, order)))
    results = {}
    for label, (xh, wh, win) in (("before", (x, w_old, win_old)), ("after", (z1, w1, win_new))):
        variants = {
            "harville": (xh, wh, None, None, None),
            "conditional_v1": (cp.inputs(rows, v1_pre, "pre"), None, v1_pre["second"], v1_pre["third"], win),
            "conditional_pair": (cp.inputs(rows, pair_only, "pre"), None, pair_only["second"], pair_only["third"], win),
            "conditional": (x, None, model["second"], model["third"], win),
        }
        n, days, metrics, diff_fn = cp.evaluate_variants(rv, rows, order, variants)
        results[label] = dict(races=n, days=days, metrics=metrics,
                              vs_harville=diff_fn("harville", "conditional"),
                              vs_v1=diff_fn("conditional_v1", "conditional"))
    out["pre"] = results
    # 上位6点の入れ替わり（v2）
    from boatrace.places import probabilities
    changed = 0
    for s in range(0, len(order), 512):
        pa = probabilities(x[s:s + 512], None, model["second"], model["third"], win=win_old[s:s + 512])
        pb = probabilities(x[s:s + 512], None, model["second"], model["third"], win=win_new[s:s + 512])
        ta = np.sort(np.argsort(-pa, axis=1, kind="stable")[:, :6], axis=1)
        tb = np.sort(np.argsort(-pb, axis=1, kind="stable")[:, :6], axis=1)
        changed += int((ta != tb).any(axis=1).sum())
    out["v2_top6_changed_races"] = changed
    (WORK / "scale_check.json").write_text(json.dumps(out, indent=1, ensure_ascii=False, default=float))
    print(json.dumps(out, indent=1, ensure_ascii=False, default=float))


if __name__ == "__main__":
    main()
