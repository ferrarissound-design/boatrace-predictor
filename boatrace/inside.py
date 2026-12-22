"""1号艇が1着を逃す確率の検証。締切前の最終公開版を使い、買い目は変えない。"""
import datetime as dt
import json

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, logit

from . import publication
from .config import DATA

KINDS = ("pre", "live")
DAYS = 30


def samples(records, releases):
    """朝と直前を別集計。着順不明、保留、確率欠損、出走6艇未満は除く。"""
    out = {kind: [] for kind in KINDS}
    for r in records:
        release = releases.get((r["j"], r["r"]))
        if not release or not r.get("o") or release[2].get("hold"):
            continue
        version = release[2]
        lost = int(r["o"].split("-")[0] != "1")
        for kind in KINDS:
            p = version.get(kind + "_p")
            if (p and len(p) == 6 and all(0 < x < 1 for x in p)
                    and abs(sum(p)-1) < .01):
                out[kind].append([*p, lost])
    return out


def inputs(rows):
    data = np.asarray(rows, dtype=float)
    base = 1 - data[:, 0]
    rival = data[:, 1:6] / base[:, None]
    # 1号艇が負けた場合の2、3号艇の比重と、最も強い対抗艇への集中度。
    x = np.column_stack((np.ones(len(rows)), logit(base), 4*(rival[:, 0]-.30),
                         4*(rival[:, 1]-.25), 4*(rival.max(axis=1)-.45)))
    return x, base, data[:, 6]


def fit(rows):
    x, base, y = inputs(rows)
    offset = logit(base)

    def objective(w):
        z = offset + x @ w
        cost = (np.logaddexp(0, z) - y*z).sum() + 40*(w @ w)
        return cost, x.T @ (expit(z)-y) + 80*w

    result = minimize(objective, np.zeros(x.shape[1]), jac=True, method="L-BFGS-B")
    if not result.success:
        raise ValueError(result.message)
    return result.x


def evaluate(past, date, current):
    start = (dt.date.fromisoformat(date) - dt.timedelta(days=DAYS)).isoformat()
    result = {}
    for kind in KINDS:
        batches = [data[kind] for day, data in sorted(past.items())
                   if start <= day < date and data.get(kind)]
        if len(batches) < 3 or not current[kind]:
            continue
        train = [r for batch in batches for r in batch]
        if len(train) < 150:
            continue
        w = fit(train)
        x, base, y = inputs(current[kind])
        candidate = expit(logit(base) + x @ w)
        row = dict(n=len(y), train=len(train), losses=int(y.sum()))
        for label, pred in (("base", base), ("candidate", candidate)):
            row[label] = dict(error=float(np.sum((y-pred)**2)), correct=int(np.sum((pred >= .5) == y)))
        result[kind] = row
    return result


def history(folder, date):
    start = (dt.date.fromisoformat(date) - dt.timedelta(days=DAYS)).isoformat()
    past = {}
    for path in folder.glob("????-??.json"):
        if start[:7] <= path.stem <= date[:7]:
            for d, data in json.loads(path.read_text())["days"].items():
                if start <= d < date and data.get("inside_samples"):
                    past[d] = data["inside_samples"]
    return past


def replay(data=DATA):
    """既存の監査ログがある日を再生。集計データや公開予想は上書きしない。"""
    past, scores = {}, {}
    for path in sorted((data / "history").glob("????-??.json")):
        for date, day in sorted(json.loads(path.read_text())["days"].items()):
            if not day.get("audit_head") or not (data / "audit" / f"{date}.jsonl").exists():
                continue
            batch = dict(date=date, audit_head=day["audit_head"],
                         races=[dict(jcd=r["j"], rno=r["r"], deadline=r.get("deadline"))
                                for r in day["list"]])
            current = samples(day["list"], publication.published(data, batch))
            scores[date] = evaluate(past, date, current)
            past[date] = current
    return scores


if __name__ == "__main__":
    scores = replay()
    for kind in KINDS:
        entries = [s[kind] for s in scores.values() if kind in s]
        n = sum(r["n"] for r in entries)
        print(kind, len(entries), "日", n, "R")
        if n:
            for label in ("base", "candidate"):
                error = sum(r[label]["error"] for r in entries)
                correct = sum(r[label]["correct"] for r in entries)
                print(f"{label} Brier={error/n:.6f} 正解 {correct}/{n}")
