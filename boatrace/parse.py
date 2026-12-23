"""競走成績（K）・番組表（B）テキストの読み取り。

形式は公式のレイアウト説明が無いため、実ファイルから確認した（docs/DATA_SOURCES.md）。
- Shift_JIS(cp932)、CRLF、1行最大79バイトの固定長テキスト
- 場ごとに "NNKBGN" / "NNBBGN" で始まり "NNKEND" / "NNBEND" で終わる（NN=場コード）
- 選手行は「バイト位置」で切る（全角は2バイト）
"""
import re
import unicodedata

from .features import setsu_stats


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s).strip()


def _f(s: str):
    s = s.strip()
    try:
        return float(s)
    except ValueError:
        return None


def _i(s: str):
    s = s.strip()
    return int(s) if s.isdigit() else None


def _blocks(text: str, kind: str):
    """(場コード, 行リスト[bytes]) を返す。"""
    cur, lines = None, []
    for raw in text.split("\r\n") if "\r\n" in text else text.split("\n"):
        m = re.fullmatch(rf"(\d\d){kind}(BGN|END)", raw.strip())
        if m:
            if m.group(2) == "BGN":
                cur, lines = int(m.group(1)), []
            else:
                if cur is not None:
                    yield cur, lines
                cur = None
            continue
        if cur is not None:
            lines.append(raw.encode("cp932", errors="replace"))
    if cur is not None:
        yield cur, lines


def _bs(b: bytes, a: int, z: int | None = None) -> str:
    return b[a:z].decode("cp932", errors="replace")


# 場ごとの見出し（K・Bとも同じ並び。2026-12-05のK、2026-12-06のBで確認）:
#   ボートレース三 国   12月 6日  福井新聞社杯第30回  第 1日   ← Bの1行目（Kは「三 国[成績] ...」）
#   *** 番組表 ***
#   福井新聞社杯第30回三国ボートレース大賞                      ← 節タイトル
#   第 1日          2026年12月 6日                  ボートレース三 国
#   -内容については主催者発行のものと照合して下さい-
# その後にレース（Kは先に払戻金の一覧「1R  1-2-3 ...」）が続く。
# タイトル自体に「ボートレース」が入ることがある（〇〇ボートレース大賞、ボートレースダービーなど）ので、
# 「ボートレース」で始まる行だけを見出しとして除く。レースの行まで来たら探すのをやめる
_NOT_TITLE = re.compile(r"^ボートレース|\[成績\]|^\*|^-|内容について|^第\s*\d+\s*日")
_RACE_LINE = re.compile(r"^\d+R\s|^\[払戻金\]")


def _title(lines) -> tuple[str, int | None]:
    """節タイトルと「第N日」。"""
    title, day = "", None
    for b in lines[:12]:
        s = nfkc(_bs(b, 0))
        if _RACE_LINE.match(s):
            break
        m = re.search(r"第\s*(\d+)\s*日", s)
        if m and day is None:
            day = int(m.group(1))
        if not title and s and not _NOT_TITLE.search(s):
            title = s
    return re.sub(r"\s+", " ", title), day


GRADE_PATTERNS = [
    ("SG", r"SG|グランプリ|クラシック|オールスター|グランドチャンピオン|オーシャンカップ|"
           r"ボートレースメモリアル|ボートレースダービー|チャレンジカップ|全日本選手権"),
    ("G1", r"G1|GⅠ|周年|地区選手権|ダイヤモンドカップ|レディースチャンピオン|マスターズチャンピオン|"
           r"ヤングダービー|クイーンズクライマックス|BBCトーナメント|レディースオールスター|PG1"),
    ("G2", r"G2|GⅡ|モーターボート大賞|秩父宮妃|全国ボートレース甲子園"),
    ("G3", r"G3|GⅢ|企業杯|オールレディース|イースタンヤング|ウエスタンヤング|マスターズリーグ"),
]


def guess_grade(title: str) -> str:
    """節タイトルからグレードを推定（ファイルにグレード項目が無いため。推定であることに注意）。"""
    t = nfkc(title)
    # 場外発売所（BTS・ボートピア等）や新聞社の「周年」は一般戦
    if re.search(r"BTS|ボートピア|ミニボートピア|創刊", t):
        t = re.sub(r"周年", "", t)
    elif "周年" in t and not re.search(r"開設\s*\d+\s*周年|周年記念", t):
        t = t.replace("周年", "")
    for g, pat in GRADE_PATTERNS:
        if re.search(pat, t):
            return g
    return "一般"


# ---------------------------------------------------------------- 番組表 B
RACE_B = re.compile(r"^(\d+)R\s+(.*?)\s+H(\d+)m\s*(.*?)電話投票締切予定\s*(\d+):(\d+)")


def parse_b(text: str, date: str):
    races, entries = [], []
    for jcd, lines in _blocks(text, "B"):
        title, day = _title(lines)
        cur = None
        for b in lines:
            s = nfkc(_bs(b, 0))
            m = RACE_B.match(s)
            if m:
                cur = dict(date=date, jcd=jcd, rno=int(m.group(1)), title=title, day=day,
                           grade=guess_grade(title), race_name=m.group(2).replace(" ", "").replace("進入固定", ""),
                           distance=int(m.group(3)), fixed_course="進入固定" in s,
                           deadline=f"{int(m.group(5)):02d}:{m.group(6)}")
                races.append(cur)
                continue
            if cur is None or len(b) < 64 or not re.match(rb"^[1-6] \d{4}", b):
                continue
            entries.append(dict(
                date=date, jcd=jcd, rno=cur["rno"], waku=int(_bs(b, 0, 1)),
                toban=int(_bs(b, 2, 6)), name=nfkc(_bs(b, 6, 14)).replace(" ", ""),
                age=_i(_bs(b, 14, 16)), branch=nfkc(_bs(b, 16, 20)).replace(" ", ""),
                weight=_i(_bs(b, 20, 22)), cls=_bs(b, 22, 24).strip(),
                nat_win=_f(_bs(b, 24, 29)), nat_2r=_f(_bs(b, 29, 35)),
                loc_win=_f(_bs(b, 35, 40)), loc_2r=_f(_bs(b, 40, 46)),
                motor_no=_i(_bs(b, 46, 49)), motor_2r=_f(_bs(b, 49, 55)),
                boat_no=_i(_bs(b, 55, 58)), boat_2r=_f(_bs(b, 58, 64)),
                **setsu_fields(_bs(b, 65, 77)),
            ))
    return races, entries


def setsu_fields(raw: str) -> dict:
    """番組表の「今節成績」欄（65〜77バイト目）。前日までの今節の着順が1日2枠×6日で並ぶ
    （例 "565         "、空白は空き枠）。1〜6 のほか F・L・K・S などのコードが入る。
    2026-12-08 の番組表と出走表ページ（今節の着順のリンク）で一致を確認"""
    codes = raw.replace(" ", "").replace("\u3000", "")
    pts, n = setsu_stats(codes)
    return dict(setsu_codes=codes, setsu_pts=pts, setsu_n=n)


# ---------------------------------------------------------------- 競走成績 K
RACE_K = re.compile(
    r"^(\d+)R\s+(.*?)\s+H(\d+)m\s+(\S+)\s+風\s+(\S+)\s+(\d+)m\s+波\s+(\d+)cm")
BET_NAMES = {"単勝": "win", "複勝": "place", "2連単": "exacta", "2連複": "quinella",
             "拡連複": "wide", "3連単": "trifecta", "3連複": "trio"}
FINISH_CODES = {"F", "L0", "L1", "K0", "K1", "S0", "S1", "S2"}


def _st(s: str):
    s = s.strip()
    m = re.fullmatch(r"(F|L)?\s*(\d?\.\d\d)", s)
    if not m:
        return None, (s[:1] if s[:1] in ("F", "L", "K") else None)
    v = float(m.group(2))
    return (-v if m.group(1) == "F" else v), m.group(1)


def parse_k(text: str, date: str):
    races, entries = [], []
    for jcd, lines in _blocks(text, "K"):
        title, day = _title(lines)
        cur, bet = None, None
        for b in lines:
            s = nfkc(_bs(b, 0))
            m = RACE_K.match(s)
            if m:
                cur = dict(date=date, jcd=jcd, rno=int(m.group(1)), title=title, day=day,
                           grade=guess_grade(title), race_name=m.group(2).replace(" ", ""),
                           distance=int(m.group(3)), weather=m.group(4), wind_dir=m.group(5),
                           wind=int(m.group(6)), wave=int(m.group(7)), kimarite=None,
                           pay={}, status="ok")
                races.append(cur)
                bet = None
                continue
            if cur is None:
                continue
            if s.startswith("着 艇"):
                k = s.split("ﾚｰｽﾀｲﾑ")[-1].strip() if "ﾚｰｽﾀｲﾑ" in s else s.split("レースタイム")[-1].strip()
                cur["kimarite"] = k or None
                continue
            if re.match(rb"^  (\d\d|F |L\d|K\d|S\d)  [1-6] \d{4} ", b):
                code = _bs(b, 2, 4).strip()
                st, st_flag = _st(_bs(b, 47, 55))
                course = _i(_bs(b, 43, 47))
                entries.append(dict(
                    date=date, jcd=jcd, rno=cur["rno"], waku=int(_bs(b, 6, 7)),
                    toban=int(_bs(b, 8, 12)), finish_code=code,
                    finish=int(code) if code.isdigit() else None,
                    motor_no=_i(_bs(b, 29, 32)), boat_no=_i(_bs(b, 32, 37)),
                    exhibition=_f(_bs(b, 37, 43)), course=course, st=st, st_flag=st_flag,
                ))
                continue
            # 払戻
            t = s.replace(" ", " ")
            m2 = re.match(r"^(単勝|複勝|2連単|2連複|拡連複|3連単|3連複)\s*(.*)$", t)
            if m2:
                bet, rest = BET_NAMES[m2.group(1)], m2.group(2)
            elif bet and re.match(r"^[1-6](-[1-6]){0,2}\s+\d+", t):
                rest = t
            else:
                if t and not t.startswith("-"):
                    bet = None if not re.match(r"^[1-6]", t) else bet
                continue
            if "特払" in rest or "不成立" in rest or "返還" in rest:
                cur["pay"].setdefault(bet, [])
                cur["pay"][bet + "_note"] = rest.strip()
                continue
            pairs = re.findall(r"([1-6](?:-[1-6]){0,2})\s+(\d+)(?:\s+人気\s+(\d+))?", rest)
            for combo, yen, pop in pairs:
                cur["pay"].setdefault(bet, []).append(
                    dict(combo=combo, yen=int(yen), pop=int(pop) if pop else None))
    return races, entries


def cancelled_k(text: str, date: str) -> set[tuple[int, int]]:
    """Kの払戻一覧で中止と明記された場・レース。明細がないだけでは中止にしない。"""
    cancelled = set()
    for jcd, lines in _blocks(text, "K"):
        for b in lines:
            s = re.sub(r"\s+", "", nfkc(_bs(b, 0)))
            header = re.match(r"^第\d+日(\d{4})/(\d{1,2})/(\d{1,2})ボートレース", s)
            if header:
                y, m, d = map(int, header.groups())
                if f"{y:04}-{m:02}-{d:02}" != date:
                    raise ValueError("競走成績の日付が対象日と一致しません")
            match = re.fullmatch(r"(\d{1,2})R中止", s)
            if match:
                cancelled.add((jcd, int(match[1])))
    return cancelled
