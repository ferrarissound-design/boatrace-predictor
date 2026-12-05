"""検証期間から無作為に選んだレースについて、公式の直前情報ページ（展示時点の情報）を取得する。

実運用と同じ「スタート展示の進入コース・展示タイム・その時点の気象」で検証するため。
全レース（約5.6万ページ）を取るとサイトに負荷をかけるので、標本だけにする。
  python scripts/exhibition_sample.py --from 2025-12-05 --to 2026-12-04 --n 1200
結果: work/exhibition_sample.json（取得したページは cache/live_hist/ にキャッシュ）
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from boatrace import http, live
from boatrace.config import CACHE, OFFICIAL, WORK


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", required=True)
    ap.add_argument("--to", dest="end", required=True)
    ap.add_argument("--n", type=int, default=1200)
    ap.add_argument("--seed", type=int, default=20261206)
    a = ap.parse_args()
    R = pd.read_parquet(WORK / "races.parquet")
    R = R[(R["date"] >= a.start) & (R["date"] <= a.end)]
    # 途中で止めても偏らないよう、取る順番も無作為のままにする
    S = R.sample(n=min(a.n, len(R)), random_state=a.seed)
    out_p = WORK / "exhibition_sample.json"
    out = json.loads(out_p.read_text()) if out_p.exists() else {}
    for i, r in enumerate(S.itertuples()):
        key = f"{r.date}_{r.jcd}_{r.rno}"
        if key in out:
            continue
        hd = r.date.replace("-", "")
        cp = CACHE / "live_hist" / hd / f"before_{r.jcd:02d}_{r.rno:02d}.html"
        if cp.exists():
            s = cp.read_text(encoding="utf-8")
        else:
            try:
                s = http.get(f"{OFFICIAL}/beforeinfo?rno={r.rno}&jcd={r.jcd:02d}&hd={hd}").decode("utf-8", "replace")
            except Exception as e:
                print(key, "ERR", e, flush=True)
                continue
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(s, encoding="utf-8")
        info = live.parse_beforeinfo(s)
        out[key] = dict(ready=info["ready"], weather=info["weather"],
                        boats={str(w): b for w, b in info["boats"].items()})
        if i % 20 == 0:
            out_p.write_text(json.dumps(out, ensure_ascii=False))
            print(i, key, info["ready"], flush=True)
    out_p.write_text(json.dumps(out, ensure_ascii=False))
    print("done", len(out), sum(v["ready"] for v in out.values()))


if __name__ == "__main__":
    main()
