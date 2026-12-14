"""気象庁の潮位表（各港の天文潮位）を毎時の潮の段階に変換する。"""
import calendar
import datetime as dt
import json
from functools import lru_cache
from pathlib import Path

from .config import CACHE, JST
from . import http

STATIONS = {3: ("TK", "東京"), 4: ("TK", "東京"), 6: ("MI", "舞阪"),
            14: ("KM", "小松島"), 15: ("TX", "多度津"), 16: ("UN", "宇野"),
            17: ("Q8", "広島"), 18: ("QA", "徳山"),
            20: ("N0", "砂津"), 22: ("QF", "博多")}
PHASES = "上げ 下げ 満潮付近 干潮付近".split()
SOURCE = "https://www.data.jma.go.jp/kaiyou/data/db/tide/suisan/txt"
ARCHIVE = Path(__file__).with_name("tide_phases.json")


def convert(raw, year, code):
    lines = raw.decode("ascii").splitlines()
    if len(lines) != 365 + calendar.isleap(year):
        raise ValueError("潮位表の日数が不正")
    heights = []
    for i, line in enumerate(lines):
        date = dt.date(year, 1, 1) + dt.timedelta(days=i)
        if line[72:80] != f"{year % 100:02}{date.month:2}{date.day:2}{code}":
            raise ValueError("潮位表の地点・日付が不一致")
        heights.extend(int(line[j:j+3]) for j in range(0, 72, 3))
    out = []
    for i, level in enumerate(heights):
        a, b = heights[max(i-1, 0)], heights[min(i+1, len(heights)-1)]
        if max(a, b, level) >= 999:
            out.append("-")
        elif level > a and level >= b:
            out.append("2")
        elif level < a and level <= b:
            out.append("3")
        else:
            out.append("0" if b > a else "1")
    return "".join(out)


@lru_cache
def archive():
    data = json.loads(ARCHIVE.read_text()) if ARCHIVE.exists() else {}
    for path in (CACHE / "tides").glob("????-??.phase"):
        data[path.stem] = path.read_text()
    return data


def phase(jcd, date, deadline):
    if jcd not in STATIONS or not isinstance(deadline, str):
        return -1
    h, m = map(int, deadline.split(":"))
    stamp = dt.date.fromisoformat(date)
    idx = (stamp.timetuple().tm_yday - 1) * 24 + h + int(m >= 30)
    series = archive().get(f"{stamp.year}-{STATIONS[jcd][0]}", "")
    return int(series[idx]) if 0 <= idx < len(series) and series[idx] in "0123" else -1


def update(year):
    folder = CACHE / "tides"
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / f"{year}.attempt"
    today = dt.datetime.now(JST).date().isoformat()
    if marker.exists() and marker.read_text() == today:
        return
    marker.write_text(today)
    for code, _ in sorted(set(STATIONS.values())):
        key = f"{year}-{code}"
        if key in archive():
            continue
        try:
            raw = http.get(f"{SOURCE}/{year}/{code}.txt", retries=1)
            series = convert(raw, year, code)
        except (http.Forbidden, http.Offline) as exc:
            print(f"::warning::潮位取得を中断 {exc}")
            break
        except (http.NotFound, RuntimeError, ValueError, OSError) as exc:
            print(f"::warning::潮位なし {key} {exc}")
            continue
        (folder / (key + ".phase")).write_text(series)
        archive()[key] = series


if __name__ == "__main__":
    update(dt.datetime.now(JST).year)
