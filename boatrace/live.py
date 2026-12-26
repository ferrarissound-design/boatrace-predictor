"""公式サイトの当日ページ（直前情報・払戻金一覧）の読み取り。

- 直前情報: {OFFICIAL}/beforeinfo?rno=R&jcd=JJ&hd=YYYYMMDD
    展示タイム・体重・チルト・スタート展示の進入（コース順に並ぶ）・水面気象
    展示前は展示タイムが空。締切前は毎回取り直す（展示後の欠場・選手交代に気づくため）。
    欠場艇は <tbody class="is-fs12 is-miss"> になり、展示タイムも進入も空。
- 出走表: {OFFICIAL}/racelist?rno=R&jcd=JJ&hd=YYYYMMDD
    選手交代を見つけた時だけ取る。交代後の選手の級別・勝率・モーター・ボートが載る。
- 払戻金一覧: {OFFICIAL}/pay?hd=YYYYMMDD
    全場・全レースの3連単の結果（着順の組番・払戻・人気）が1ページにある。
"""
import html as htmllib
import re
import unicodedata

from . import http
from .config import CACHE, OFFICIAL
from .features import setsu_stats
from .model import refunded_bet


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
    # 一部の行を読み取れなかった場合は、その艇を展示済みとみなさない。
    ready = set(boats) == set(range(1, 7)) and len(racing) >= 2 and all(b.get("exhibition") for b in racing)
    return dict(boats=boats, weather=weather, ready=ready)


class ParseError(Exception):
    """ページは取れたが、想定した形で読めなかった"""


def parse_deadlines(s: str, date: str, jcd: int) -> dict:
    """直前情報の場別時刻表。日付・場・全12列の対応と時刻順を確認する。"""
    hd = date.replace("-", "")
    for table in re.findall(r"<table\b[^>]*>(.*?)</table>", s, re.S):
        if "締切予定時刻" not in table:
            continue
        links = re.findall(r'/beforeinfo\?rno=(\d+)&jcd=(\d+)&hd=(\d+)"[^>]*>\s*(\d+)R\s*</a>',
                           htmllib.unescape(table))
        if links != [(str(i), f"{jcd:02d}", hd, str(i)) for i in range(1, 13)]:
            continue
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.S):
            cells = [_clean(x) for x in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)]
            if len(cells) != 13 or cells[0] != "締切予定時刻":
                continue
            times = cells[1:]
            if (all(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t) for t in times)
                    and all(a < b for a, b in zip(times, times[1:]))):
                return dict(enumerate(times, 1))
    return {}


def beforeinfo(date: str, jcd: int, rno: int) -> dict:
    """締切前は毎回取り直す（展示後の欠場・選手交代に気づくため）。
    出揃ったページは記録として保存する（読み返しはしない）。"""
    hd = date.replace("-", "")
    url = f"{OFFICIAL}/beforeinfo?rno={rno}&jcd={jcd:02d}&hd={hd}"
    s = http.get(url).decode("utf-8", errors="replace")
    info = parse_beforeinfo(s)
    info["deadlines"] = parse_deadlines(s, date, jcd)
    if "締切予定時刻が変更" in s and not info["deadlines"]:
        raise ParseError(f"変更後の締切予定時刻を確認できません {url}")
    if not info["boats"] and "データがありません" not in s:
        raise ParseError(f"直前情報ページを読めない {url}")
    if info["ready"]:
        cp = CACHE / "live" / hd / f"before_{jcd:02d}_{rno:02d}.html"
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(s, encoding="utf-8")
    return info


def _num(x: str):
    try:
        return float(x)
    except ValueError:
        return None


def parse_setsu(body: str, date: str | None = None) -> dict:
    """出走表の1艇分から今節成績。<tr class="is-fBold"> の raceresult リンクの文字（全角の１〜６、
    Ｆ・Ｌ・転 など）が今節の着順で、リンクの hd= がそのレースの日付。
    当日に終わったレースも載るので、date（予想する日）より前の日だけを数える（番組表と同じ「前日まで」）"""
    m = re.search(r'<tr class="is-fBold">(.*?)</tr>', body, re.S)
    codes = []
    for href, txt in re.findall(r'<a href="([^"]*raceresult[^"]*)">([^<]*)</a>', m.group(1) if m else ""):
        hd = re.search(r"hd=(\d{8})", href)
        t = unicodedata.normalize("NFKC", _clean(txt))
        if not t or not hd:
            continue
        if date and hd.group(1) >= date.replace("-", ""):
            continue
        codes.append(t)
    pts, n = setsu_stats(codes)
    return dict(setsu_codes="".join(codes), setsu_pts=pts, setsu_n=n)


def parse_racelist(s: str, date: str | None = None) -> dict:
    """出走表ページ（{OFFICIAL}/racelist）→ {枠: 番組表と同じ項目}。
    選手交代の後でも、その時点の選手・級別・勝率・モーター・ボートが載る。欠場は is-miss。
    今節成績は date より前の日の分だけ（parse_setsu）"""
    boats = {}
    for cls, body in re.findall(r'<tbody class="([^"]*is-fs12[^"]*)">(.*?)</tbody>', s, re.S):
        w = re.search(r'is-boatColor\d is-fs14" rowspan="4">\s*([1-6１-６])\s*</td>', body)
        tc = re.search(r'<div class="is-fs11">\s*(\d{4})\s*/\s*<span[^>]*>\s*([AB][12])\s*</span>', body)
        nm = re.search(r'<div class="is-fs18 is-fBold"><a [^>]*>([^<]+)</a>', body)
        aw = re.search(r'<div class="is-fs11">\s*([^<]+?)<br\s*/?>\s*(\d+)歳/([\d.]+)kg', body)
        cells = [re.findall(r"[\d.]+|-", _clean(c).replace("F", " ").replace("L", " "))
                 for c in re.findall(r'<td class="\s*is-lineH2" rowspan="4">(.*?)</td>', body, re.S)]
        if not (w and tc and nm and aw) or len(cells) < 5 or any(len(c) < 3 for c in cells[1:5]):
            raise ParseError("出走表の行を読めない")
        waku = int(w.group(1).translate(str.maketrans("１２３４５６", "123456")))
        nat, loc, mot, bt = cells[1], cells[2], cells[3], cells[4]
        boats[waku] = dict(
            waku=waku, toban=int(tc.group(1)), cls=tc.group(2),
            name=re.sub(r"\s+", "", htmllib.unescape(nm.group(1))).replace("\u3000", ""),
            branch=aw.group(1).split("/")[0].strip(), age=int(aw.group(2)),
            weight=int(round(float(aw.group(3)))),
            nat_win=_num(nat[0]), nat_2r=_num(nat[1]), loc_win=_num(loc[0]), loc_2r=_num(loc[1]),
            motor_no=int(_num(mot[0]) or 0) or None, motor_2r=_num(mot[1]),
            boat_no=int(_num(bt[0]) or 0) or None, boat_2r=_num(bt[1]),
            scratched="is-miss" in cls.split(),
            **parse_setsu(body, date),
        )
    if not boats:
        raise ParseError("出走表に艇が見つからない")
    return boats


def racelist(date: str, jcd: int, rno: int) -> dict:
    """選手交代を見つけた時だけ取りに行く。"""
    hd = date.replace("-", "")
    s = http.get(f"{OFFICIAL}/racelist?rno={rno}&jcd={jcd:02d}&hd={hd}").decode("utf-8", errors="replace")
    return parse_racelist(s, date)


GRADE_CLASS = {"is-SGa": "SG", "is-SGb": "SG", "is-G1a": "G1", "is-G1b": "G1",
               "is-G2a": "G2", "is-G2b": "G2", "is-G3a": "G3", "is-G3b": "G3", "is-ippan": "一般"}


def _pay_result(parts):
    """速報は単一の組番と払戻を確認できたときだけ採点。複数組は翌日のKで照合する。"""
    texts = [unicodedata.normalize("NFKC", _clean(p)) for p in parts]
    labels = [re.sub(r"\s+", "", t) for t in texts]
    orders = [re.findall(r'numberSet1_number[^"]*">([^<]*)</span>', p) for p in parts]
    nums = [unicodedata.normalize("NFKC", n.strip()) for n in orders[0]]
    # 人気の数字を払戻の末尾に取り込まない。カンマ位置の破損も金額に変換しない。
    amounts = [t for t in texts if "¥" in t]
    result = dict(order=None, yen=None, pop=None, note=None)
    if any(orders[1:]) or len(nums) >= 6 or len(amounts) > 1 or any("同着" in t for t in labels):
        result["pending"] = "multiple"
    elif not nums and any(re.fullmatch(r"(?:レース|開催|競走)?中止|打ち?切り?", t) for t in labels):
        result["cancelled"] = True
    elif any("特払" in t for t in labels):
        result["pending"] = "special"
    elif any(refunded_bet(t) for t in labels):
        # 2026-12-18 芦屋10R は組番欄に6・1の2艇があっても、3連単欄は不成立。
        result["pending"] = "refund"
    elif nums or amounts:
        yen = re.fullmatch(r"¥\s*([1-9]\d{0,2}(?:,\d{3})+|[1-9]\d*)\s*円?", amounts[0]) if amounts else None
        if len(nums) != 3 or len(set(nums)) != 3 or not set(nums) <= set("123456") or not yen:
            result["pending"] = "invalid"
        else:
            pop = texts[2] if len(texts) > 2 else ""
            result.update(order="-".join(nums), yen=int(yen[1].replace(",", "")),
                          pop=int(pop) if pop.isdecimal() else None,
                          note=None if pop.isdecimal() else (pop or None))
    return result


def parse_pay(s: str) -> dict:
    """{(jcd, rno): {"order": "1-3-4" or None, "yen": int|None, "pop": int|None, "note": str|None}}
    と {jcd: grade}。"""
    cells = re.findall(r'<td class="([^"]*)" data-href="/owpc/pc/race/raceresult\?rno=(\d+)&(?:amp;)?jcd=(\d+)[^"]*">(.*?)</td>',
                       s, re.S)
    by = {}
    for cls, rno, jcd, inner in cells:
        by.setdefault((int(jcd), int(rno)), []).append(inner)
    res = {key: _pay_result(parts) for key, parts in by.items()}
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


# ------------------------------------------------------------- オッズ
# 2026-12-08 蒲郡12R（締切前）・江戸川1R（締切後）の実物で確認した形:
# - 3ページとも、締切前は <p class="tab4_refreshText">オッズ更新時間 HH:MM</p> がある。
#   締切後は代わりに <p class="tab4_time">締切時オッズ</p> になり、更新時刻は無い
# - 値は <td class="oddsPoint ">9.9</td>。複勝は「下限-上限」（例 2.1-105.5）
# - 3連単（odds3t）: 列=1着（枠1〜6）。各列で 2着のセル（rowspan="4"）、3着のセル、
#   oddsPoint の順に並ぶ。1行に6列ぶん
# - 2連単・2連複（odds2tf）: 「2連単オッズ」「2連複オッズ」の見出しの下に表が1つずつ。
#   列=1着（2連複は小さい方の枠）、各セルの直前に相手の枠番。2連複の空きは is-disabled
# - 単勝・複勝（oddstf）: 「単勝オッズ」「複勝オッズ」の表。各行に 枠・選手名・oddsPoint
# 欠場などで数字でないセル（「欠場」「-」や空欄）は除く
ODDS_PAGES = ("odds3t", "odds2tf", "oddstf")


class OddsClosed(Exception):
    """締切後のページ（締切時オッズ）。締切をまたいだオッズは使わない"""


def parse_odds_refresh(s: str) -> str | None:
    """オッズ更新時間（HH:MM）。締切後のページや形が違う時は None"""
    m = re.search(r'class="tab4_refreshText">\s*オッズ更新時間\s*(\d{1,2}:\d\d)', s)
    return m.group(1) if m else None


def _odds_value(txt: str, lower: bool = False):
    t = _clean(txt).replace(",", "")
    if lower:
        t = t.split("-")[0]
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v > 0 else None


def _section(s: str, title: str) -> str:
    """見出し title（例「2連単オッズ」）から次の見出しまで"""
    k = s.find(f'title7_mainLabel">{title}<')
    if k < 0:
        raise ParseError(f"オッズの表が見つからない: {title}")
    nxt = s.find("title7_mainLabel", k + 20)
    return s[k:nxt if nxt > 0 else len(s)]


_TD = re.compile(r'<td class="([^"]*)"[^>]*>(.*?)</td>', re.S)


def _rows(seg: str):
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", seg, re.S):
        yield _TD.findall(tr)


def _label(cls: str, txt: str):
    """枠番のセル（is-boatColorN で中身が1〜6）なら枠番"""
    t = _clean(txt)
    return int(t) if "is-boatColor" in cls and t in ("1", "2", "3", "4", "5", "6") else None


def _pair_table(seg: str, ordered: bool) -> dict:
    out = {}
    for tds in _rows(seg):
        col, partner = 0, None
        for cls, txt in tds:
            if "oddsPoint" in cls:
                first = col + 1
                col += 1
                if partner is None or partner == first:
                    raise ParseError("2連の表の並びが想定と違う")
                v = _odds_value(txt)
                if v is not None:
                    a, b = (first, partner) if ordered else sorted((first, partner))
                    out[f"{a}-{b}"] = v
                partner = None
            elif "is-disabled" in cls:
                col += 1  # 2連複の空き
            else:
                lb = _label(cls, txt)
                if lb is not None:
                    partner = lb
    return out


def parse_odds3t(s: str) -> dict:
    """{"1-2-3": 9.9, ...}（最大120通り）"""
    seg = _section(s, "3連単オッズ")
    out = {}
    second = [None] * 6
    for tds in _rows(seg):
        col, buf = 0, []
        for cls, txt in tds:
            if "oddsPoint" in cls:
                if col >= 6 or not buf:
                    raise ParseError("3連単の表の並びが想定と違う")
                if len(buf) >= 2:
                    second[col] = buf[-2]
                a, b, c = col + 1, second[col], buf[-1]
                if b is None or len({a, b, c}) != 3:
                    raise ParseError("3連単の表の並びが想定と違う")
                v = _odds_value(txt)
                if v is not None:
                    out[f"{a}-{b}-{c}"] = v
                col += 1
                buf = []
            else:
                lb = _label(cls, txt)
                if lb is not None:
                    buf.append(lb)
    return out


def parse_odds2tf(s: str) -> dict:
    return dict(exacta=_pair_table(_section(s, "2連単オッズ"), True),
                quinella=_pair_table(_section(s, "2連複オッズ"), False))


def parse_oddstf(s: str) -> dict:
    res = {}
    for key, title in (("win", "単勝オッズ"), ("place", "複勝オッズ")):
        out = {}
        for tds in _rows(_section(s, title)):
            w = next((x for x in (_label(c, t) for c, t in tds) if x is not None), None)
            v = next((t for c, t in tds if "oddsPoint" in c), None)
            if w is None or v is None:
                continue
            o = _odds_value(v, lower=key == "place")  # 複勝は下限オッズ
            if o is not None:
                out[str(w)] = o
        res[key] = out
    return res


def odds(date: str, jcd: int, rno: int) -> dict:
    """直前オッズ（3ページ）。締切後のページ（締切時オッズ）なら OddsClosed。
    戻り値: {win, place, exacta, quinella, trifecta: {組番: オッズ}, updated: "HH:MM"}"""
    hd = date.replace("-", "")
    res, updated = {}, []
    for page in ODDS_PAGES:
        s = http.get(f"{OFFICIAL}/{page}?rno={rno}&jcd={jcd:02d}&hd={hd}").decode("utf-8", errors="replace")
        t = parse_odds_refresh(s)
        if t is None:
            if "締切時オッズ" in s:
                raise OddsClosed(f"{page} は締切後のオッズ")
            raise ParseError(f"オッズの更新時刻を読めない {page}")
        updated.append(t)
        if page == "odds3t":
            res["trifecta"] = parse_odds3t(s)
        elif page == "odds2tf":
            res.update(parse_odds2tf(s))
        else:
            res.update(parse_oddstf(s))
    if not res["trifecta"] and not res["win"]:
        raise ParseError("オッズが1つも無い（発売前か、形が違う）")
    res["updated"] = min(updated)  # 3ページで一番古い更新時刻
    return res
