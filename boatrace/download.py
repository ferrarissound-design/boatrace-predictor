"""公式ダウンロードデータ（競走成績 K / 番組表 B）の取得と解凍。

URL形式（https://www1.mbrace.or.jp/od2/K/YYYYMM/mday.html の JavaScript で確認）:
  競走成績: {MBRACE}/K/YYYYMM/kYYMMDD.lzh  中身 KYYMMDD.TXT
  番組表  : {MBRACE}/B/YYYYMM/bYYMMDD.lzh  中身 BYYMMDD.TXT
"""
import argparse
import datetime as dt
import io
import json

import lhafile

from . import http
from .config import CACHE, JST, MBRACE

RAW = CACHE / "raw"
MISSING = CACHE / "missing.json"


def lzh_path(kind: str, d: dt.date):
    return RAW / kind / f"{d:%Y%m}" / f"{kind.lower()}{d:%y%m%d}.lzh"


def _missing() -> dict:
    return json.loads(MISSING.read_text()) if MISSING.exists() else {}


def retry_pending_result(d: dt.date):
    """過去の一括取得で404を記録していても、照合待ちの当日分だけは再確認する。"""
    missing = _missing()
    key = f"K{d:%Y%m%d}"
    if key in missing:
        del missing[key]
        MISSING.write_text(json.dumps(missing, indent=0, sort_keys=True))


def fetch(kind: str, d: dt.date) -> bytes | None:
    """LZHを取得（キャッシュ優先）。ファイルが無い日は None。"""
    assert kind in ("K", "B")
    p = lzh_path(kind, d)
    key = f"{kind}{d:%Y%m%d}"
    miss = _missing()
    if not p.exists() and key in miss:
        return None
    url = f"{MBRACE}/{kind}/{d:%Y%m}/{kind.lower()}{d:%y%m%d}.lzh"
    try:
        return http.get(url, cache_path=p)
    except http.NotFound:
        # 3日以上前で無いものは今後も出ないとみなして記録（二度取りしない）
        if d < dt.datetime.now(JST).date() - dt.timedelta(days=3):
            miss[key] = True
            MISSING.parent.mkdir(parents=True, exist_ok=True)
            MISSING.write_text(json.dumps(miss, indent=0, sort_keys=True))
        return None


def read_text(kind: str, d: dt.date) -> str | None:
    """解凍してテキスト（Shift_JIS → str）を返す。"""
    b = fetch(kind, d)
    if b is None:
        return None
    f = lhafile.LhaFile(io.BytesIO(b))
    names = f.namelist()
    if len(names) != 1:
        raise ValueError(f"想定外のLZH内容 {kind}{d}: {names}")
    return f.read(names[0]).decode("cp932", errors="replace")


def daterange(a: dt.date, b: dt.date):
    while a <= b:
        yield a
        a += dt.timedelta(days=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("start")
    ap.add_argument("end")
    ap.add_argument("--kinds", default="KB")
    a = ap.parse_args()
    s, e = dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end)
    n = 0
    for d in daterange(s, e):
        for k in a.kinds:
            had = lzh_path(k, d).exists()
            r = fetch(k, d)
            if not had:
                n += 1
                print(d, k, "ok" if r else "なし", flush=True)
    print("新規リクエスト", n)


if __name__ == "__main__":
    main()
