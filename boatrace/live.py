"""公式サイトの当日ページ（直前情報・払戻金一覧）の読み取り。

- 直前情報: {OFFICIAL}/beforeinfo?rno=R&jcd=JJ&hd=YYYYMMDD
    展示タイム・体重・チルト・スタート展示の進入（コース順に並ぶ）・水面気象
    展示前は展示タイムが空。展示タイムが揃ったページだけキャッシュする（二度取りしない）。
    欠場艇は <tbody class="is-fs12 is-miss"> になり、展示タイムも進入も空。
- 払戻金一覧: {OFFICIAL}/pay?hd=YYYYMMDD
    全場・全レースの3連単の結果（着順の組番・払戻・人気）が1ページにある。
"""
import html as htmllib
import re

from . import http
from .config import CACHE, OFFICIAL


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse_beforeinfo(s: str) -> dict:
    boats = {}
    for cls, body in re.findall(r'<tbody class="(is-fs12[^"]*)">(.*?)</tbody>', s, re.S):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", body, re.S)
        cells = [_clean(t) for t in tds]
        try:
            waku = int(cells[0])
        except (ValueError, IndexError):
            continue
        m = re.search(r"toban=(\d+)", body)
        ex = re.search(r'<td rowspan="4">(\d\.\d\d)</td>', body)
        wt = re.search(r'<td rowspan="2">([\d.]+)kg</td>', body)
        tilt = re.search(r'<td rowspan="4">(-?\d\.\d)</td>', body)
        boats[waku] = dict(
            toban=int(m.group(1)) if m else None,
            exhibition=float(ex.group(1)) if ex else None,
            weight=float(wt.group(1)) if wt else None,
            tilt=float(tilt.group(1)) if tilt else None,
            scratched="is-miss" in cls.split(),  # 欠場（行が灰色になる）
        )
    # スタート展示：行の順番がコース、数字が枠番
    course = {}
    k = s.find("スタート展示")
    if k >= 0:
        seg = s[k:k + 8000]
        rows = re.findall(r'table1_boatImage1Number is-type\d">(\d)</span>.*?'
                          r'table1_boatImage1Time[^"]*">([^<]*)</span>', seg, re.S)
        for i, (w, st) in enumerate(rows[:6], start=1):
            course[int(w)] = i
            st = st.strip()
            if int(w) in boats:
                boats[int(w)]["ex_st"] = (-float(st[1:]) if st.startswith("F")
                                         else float(st) if re.fullmatch(r"\d?\.\d\d", st) else None)
    for w, c in course.items():
        if w in boats:
            boats[w]["course"] = c
    weather = {}
    w = s.find('class="weather1"')
    if w >= 0:
        seg = s[w:w + 4000]
        t = re.search(r"水面気象情報\s*(\d+R)時点", seg)
        weather["as_of"] = t.group(1) if t else None
        for key, label in (("wind", "風速"), ("wave", "波高"), ("temp", "気温"), ("water_temp", "水温")):
            m = re.search(label + r'</span>\s*<span class="weather1_bodyUnitLabelData">\s*([\d.]+)', seg)
            weather[key] = float(m.group(1)) if m else None
        m = re.search(r'is-weather">\s*<p class="weather1_bodyUnitImage[^"]*"></p>\s*'
                      r'<div class="weather1_bodyUnitLabel">\s*<span class="weather1_bodyUnitLabelTitle">([^<]+)<', seg)
        weather["weather"] = m.group(1).strip() if m else None
        m = re.search(r"is-wind(\d+)", seg)
        weather["wind_dir_code"] = int(m.group(1)) if m else None
    # 欠場艇を除いた全艇の展示タイムが出ていれば「出揃った」
    racing = [b for b in boats.values() if not b["scratched"]]
    ready = len(racing) >= 2 and all(b.get("exhibition") for b in racing)
    return dict(boats=boats, weather=weather, ready=ready)


def beforeinfo(date: str, jcd: int, rno: int) -> dict:
    hd = date.replace("-", "")
    cp = CACHE / "live" / hd / f"before_{jcd:02d}_{rno:02d}.html"
    if cp.exists():
        return parse_beforeinfo(cp.read_text(encoding="utf-8"))
    url = f"{OFFICIAL}/beforeinfo?rno={rno}&jcd={jcd:02d}&hd={hd}"
    s = http.get(url).decode("utf-8", errors="replace")
    info = parse_beforeinfo(s)
    if info["ready"]:  # 展示が出揃ったものだけ保存
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(s, encoding="utf-8")
    return info


GRADE_CLASS = {"is-SGa": "SG", "is-SGb": "SG", "is-G1a": "G1", "is-G1b": "G1",
               "is-G2a": "G2", "is-G2b": "G2", "is-G3a": "G3", "is-G3b": "G3", "is-ippan": "一般"}


def parse_pay(s: str) -> dict:
    """{(jcd, rno): {"order": "1-3-4" or None, "yen": int|None, "pop": int|None, "note": str|None}}
    と {jcd: grade}。"""
    res = {}
    cells = re.findall(r'<td class="([^"]*)" data-href="/owpc/pc/race/raceresult\?rno=(\d+)&(?:amp;)?jcd=(\d+)[^"]*">(.*?)</td>',
                       s, re.S)
    by = {}
    for cls, rno, jcd, inner in cells:
        by.setdefault((int(jcd), int(rno)), []).append(inner)
    for key, parts in by.items():
        nums = re.findall(r'numberSet1_number[^"]*">(\d)</span>', parts[0]) if parts else []
        yen = re.search(r"&yen;([\d,]+)", "".join(parts))
        texts = [_clean(p) for p in parts]
        pop = texts[2] if len(texts) > 2 else ""
        res[key] = dict(
            order="-".join(nums) if len(nums) == 3 else None,
            yen=int(yen.group(1).replace(",", "")) if yen else None,
            pop=int(pop) if pop.isdigit() else None,
            note=None if pop.isdigit() else (pop or None),
        )
    grades = {}
    heads = re.findall(r'table1_areaType ([^"]*)"></p>.*?text_place1_(\d\d)\.png', s, re.S)
    for cls, jcd in heads:
        g = next((v for k, v in GRADE_CLASS.items() if k in cls.split()), None)
        grades[int(jcd)] = g
    return dict(results=res, grades=grades)


def pay(date: str) -> dict:
    hd = date.replace("-", "")
    s = http.get(f"{OFFICIAL}/pay?hd={hd}").decode("utf-8", errors="replace")
    return parse_pay(s)
