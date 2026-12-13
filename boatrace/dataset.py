"""ダウンロード済みのK/Bを Parquet（レース表・出走表）にまとめる。

  work/races.parquet   1レース1行
  work/entries.parquet 1艇1行（番組表の項目 + 成績の項目）

Parquetを選んだ理由: 列指向で圧縮が効き、pandasでそのまま読める。
追記・検索のようなDB的な使い方はしない（毎回作り直す）のでSQLiteの利点がない。
"""
import argparse
import datetime as dt
import json

import pandas as pd

from .config import WORK
from .download import daterange, lzh_path, read_text
from .parse import parse_b, parse_k

PAY_KEYS = ["win", "place", "exacta", "quinella", "trifecta"]


def build(start: dt.date, end: dt.date, *, cached_only=False):
    races, ents, bents, missing = [], [], [], []
    braces = []
    for d in daterange(start, end):
        if cached_only:
            found = {k: lzh_path(k, d).is_file() for k in ("K", "B")}
            if not all(found.values()):
                missing.append(dict(date=str(d), **found))
                continue
        tk, tb = read_text("K", d), read_text("B", d)
        if tk is None or tb is None:
            missing.append(dict(date=str(d), K=tk is not None, B=tb is not None))
        if tk:
            r, e = parse_k(tk, str(d))
            races += r
            ents += e
        if tb:
            r, e = parse_b(tb, str(d))
            braces += r
            bents += e
    R = pd.DataFrame(races)
    R["pay"] = R["pay"].map(lambda p: json.dumps(p, ensure_ascii=False))
    BR = pd.DataFrame(braces)[["date", "jcd", "rno", "deadline", "fixed_course"]]
    R = R.merge(BR, on=["date", "jcd", "rno"], how="left")
    E = pd.DataFrame(ents)
    B = pd.DataFrame(bents)
    E = B.merge(E.drop(columns=["motor_no", "boat_no"]), on=["date", "jcd", "rno", "waku", "toban"],
                how="inner")
    WORK.mkdir(exist_ok=True)
    R.to_parquet(WORK / "races.parquet", index=False)
    E.to_parquet(WORK / "entries.parquet", index=False)
    pd.DataFrame(missing).to_csv(WORK / "missing_days.csv", index=False)
    return R, E, missing


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("start")
    ap.add_argument("end")
    a = ap.parse_args()
    R, E, missing = build(dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end))
    print("レース", len(R), "出走", len(E), "欠け日", len(missing))


if __name__ == "__main__":
    main()
