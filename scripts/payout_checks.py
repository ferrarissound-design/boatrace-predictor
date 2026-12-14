"""日次処理のキャッシュから公開履歴との照合用の払戻・返還情報を抽出する。"""
import datetime as dt
import json

from boatrace.config import WORK
from boatrace.download import daterange, lzh_path, read_text
from boatrace.parse import parse_k


def build():
    checks = {}
    for d in daterange(dt.date(2026, 12, 6), dt.date(2026, 12, 14)):
        if not lzh_path("K", d).exists():
            print("no cache", d)
            continue
        races, entries = parse_k(read_text("K", d), str(d))
        for r in races:
            key = f'{d}/{r["jcd"]}/{r["rno"]}'
            refund = [e["waku"] for e in entries if (e["jcd"],e["rno"]) == (r["jcd"],r["rno"])
                      and e["finish_code"][0] in "FLK"]
            checks[key] = [r["pay"], refund]
        print(d, len(races))
    return checks


if __name__ == "__main__":
    WORK.mkdir(exist_ok=True)
    (WORK/"checks.json").write_text(json.dumps(build(),ensure_ascii=False))
