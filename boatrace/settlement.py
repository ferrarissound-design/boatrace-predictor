"""翌日の照合で未取得の成績を不的中と混同しないための確認。"""
import datetime as dt
from collections import defaultdict

from .model import refunded_bet

TICKETS = {"win": ("単勝", 1), "place": ("複勝", 1), "exacta": ("2連単", 2),
           "quinella": ("2連複", 2), "trifecta": ("3連単", 3)}
RETRY = dt.timedelta(hours=6)


def _matches_finish(key, slots, ranks):
    """組番の艇を着順に置き換える。同着なら同じ着順を持つどちらの艇も対象になる。"""
    if any(slot not in ranks for slot in slots):
        return False
    order = sorted(ranks.values())
    actual = [ranks[slot] for slot in slots]
    if key == "place":
        return actual[0] in order[:2]
    if key == "quinella":
        actual.sort()
    return actual == order[:len(slots)]


def missing_payments(pay, ranks=None):
    """不足・重複・着順と矛盾する券種。複勝の払戻数や同着の数は固定しない。"""
    missing = []
    for key, (name, size) in TICKETS.items():
        note = pay.get(key + "_note") or ""
        if refunded_bet(note) or "特払" in note:
            continue
        rows = pay.get(key)
        if not rows:
            missing.append(name)
            continue
        seen = set()
        for item in rows:
            slots = item["combo"].split("-")
            combo = tuple(sorted(slots) if key == "quinella" else slots)
            if (len(slots) != size or len(set(slots)) != size or not set(slots) <= set("123456")
                    or item["yen"] <= 0 or combo in seen
                    or (ranks is not None and not _matches_finish(key, slots, ranks))):
                missing.append(name)
                break
            seen.add(combo)
    return missing


def problems(batch, races, entries, cancelled):
    """予想対象と学習対象の両方を検査。重複・欠落がある日は状態更新前に保留する。"""
    expected = {(r["jcd"], r["rno"]) for r in batch["races"]}
    cards, boats = defaultdict(list), defaultdict(list)
    for r in races:
        cards[r["jcd"], r["rno"]].append(r)
    for entry in entries:
        boats[entry["jcd"], entry["rno"]].append(entry)
    issues = []
    for key in sorted(expected | cards.keys() | boats.keys()):
        if key in cancelled and key not in cards and key not in boats:
            continue
        if not cards[key]:
            reason = "競走成績なし・中止未確認"
        elif len(cards[key]) != 1:
            reason = "競走成績が重複"
        elif sorted(e["waku"] for e in boats[key]) != list(range(1, 7)):
            reason = "6艇分の成績を確認できません"
        elif len({e["toban"] for e in boats[key] if e.get("toban")}) != 6:
            reason = "選手の登録番号が不足・重複"
        else:
            ranks = {str(e["waku"]): e["finish"] for e in boats[key] if e["finish"] is not None}
            if any(not 1 <= rank <= 6 for rank in ranks.values()) or (ranks and 1 not in ranks.values()):
                reason = "着順を確認できません"
            elif missing := missing_payments(cards[key][0]["pay"], ranks):
                reason = "払戻の不足・重複・着順不一致（" + "・".join(missing) + "）"
            else:
                continue
        issues.append(dict(jcd=key[0], rno=key[1], reason=reason))
    return issues
