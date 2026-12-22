"""的中重視の6点を維持し、別枠で点数と3点の選び方を比較する。"""
import datetime as dt
import json
from collections import defaultdict
from math import sqrt

from .config import VENUES
from .model import settle, shortlist_three, winning_payout

METHODS = ("blend", "prob", "market")
WINDOW = 90
EXPANSION_DAYS = 30


def _winner(rows, base, minimum):
    """同じレースで片方だけ当たった件数を比較。払戻も悪化しない時だけ変更。"""
    if len(rows) < minimum or len({day for day, _ in rows}) < 5:
        return base
    best = (0, 0, base)
    for other in METHODS:
        if other == base:
            continue
        delta = discordant = yen = 0
        for _, scores in rows:
            diff = scores[other][2] - scores[base][2]
            delta += diff
            discordant += abs(diff)
            yen += scores[other][1] - scores[base][1]
        # 対応のある二値比較（連続性補正あり）。多数の場を比較するため慎重に選ぶ。
        if discordant >= 12 and delta - 1 >= 2.58 * sqrt(discordant) and yen >= 0:
            best = max(best, (delta, yen, other))
    return best[2]


def expansion_history(rows, date):
    """全国の直前30日。制限中も元の6点案を採点し、再開の判定に使う。"""
    start = (dt.date.fromisoformat(date) - dt.timedelta(days=EXPANSION_DAYS)).isoformat()
    dates = set()
    n = yen = 0
    for day, scores in rows:
        if not start <= day < date:
            continue
        # 旧版には制限がないため、自動判定が6点の回から差額を復元できる。
        if scores.get("auto", [0])[0] != 6:
            continue
        dates.add(day)
        n += 1
        yen += scores["six"][1] - scores["selected"][1]
    ready = n >= 60 and len(dates) >= 5
    return dict(n=n, days=len(dates), yen=yen, limited=ready and yen < 300*n)


def strategies(days, date):
    """前日までの公開済みの通常決着だけを使用。比較が弱くなれば自動で元に戻す。"""
    start = (dt.date.fromisoformat(date) - dt.timedelta(days=WINDOW)).isoformat()
    all_rows = []
    venues = defaultdict(list)
    for day, data in days.items():
        if not start <= day < date:
            continue
        for race in data.get("list", []):
            saved = race.get("tri_v1")
            if saved and saved["regular"]:
                row = (day, saved["scores"])
                all_rows.append(row)
                venues[race["j"]].append(row)
    expansion = expansion_history(all_rows, date)
    common = _winner(all_rows, "blend", 180)
    out = {}
    for venue in VENUES:
        rows = venues[venue]
        method = _winner(rows, common, 60)
        scope = "venue" if method != common else "global" if common != "blend" else "default"
        out[venue] = dict(method=method, scope=scope, local_n=len(rows), total_n=len(all_rows),
                          expansion=expansion)
    return out


def load(history, date):
    start = (dt.date.fromisoformat(date) - dt.timedelta(days=WINDOW)).isoformat()
    days = {}
    for path in history.glob("????-??.json"):
        if start[:7] <= path.stem <= date[:7]:
            days.update(json.loads(path.read_text())["days"])
    return strategies(days, date)


def risk_level(items, p, uncertainty):
    """オッズ未取得の朝と直前にも同じ基準で波乱の兆候を判定する。"""
    if len(items) != 6 or not p:
        return None
    mass = round(sum(x["p"] for x in items), 4)
    spread = (uncertainty or {}).get("spread") or 0
    flags = []
    if mass < .32:
        flags.append("wide")
    if max(p) < .40:
        flags.append("open")
    if spread >= .15:
        flags.append("split")
    risk = "high" if flags else "low" if mass >= .49 and max(p) >= .60 else "mid"
    return dict(risk=risk, flags=flags, mass=mass)


def forecast(items, p, uncertainty, strategy):
    """波乱は上位6点が外れるリスク。オッズが揃わない回は採点対象に入れない。"""
    blend = shortlist_three(items)
    if not blend:
        return None
    six = [x["combo"] for x in items]
    popular = sorted(items, key=lambda x: x["odds"])[:3]
    options = dict(blend=blend, prob=six[:3], market=[x["combo"] for x in popular])
    three = options[strategy["method"]]
    assessment = risk_level(items, p, uncertainty)
    mass = assessment["mass"]
    extra = round(sum(x["p"] for x in items if x["combo"] not in three), 4)
    expand = mass >= .40 and extra >= .16
    focus = round(mass - extra, 4) >= .24

    def viable(combos):
        chosen = [x for x in items if x["combo"] in combos]
        # 均等各100円。取得時点で的中しても元本割れする組を含む案は選ばない。
        return min(x["odds"] for x in chosen) >= len(combos)

    if assessment["flags"]:
        action, reason = 0, "risk"
    elif expand and viable(six):
        action, reason = 6, "expand"
    elif focus and viable(three):
        action, reason = 3, "focus"
    else:
        action, reason = 0, "price" if focus or expand else "thin"
    # 抑制案は比較専用。元の6点判定を残して、追加しなかった場合も追跡する。
    reduced = action
    if action == 6 and strategy["expansion"]["limited"]:
        reduced = 3 if focus else 0
    return dict(**strategy, **assessment, extra=extra, reduced=reduced,
                reason=reason, action=action, options=options, six=six)


def score(plan, pay, refund):
    """保存済みの候補を精算。見送りの点数はゼロ。返還、特払いは的中に含めない。"""
    choices = plan["options"]
    selected = choices[plan["method"]]
    by_count = {0: [], 3: selected, 6: plan["six"]}
    scores = {}
    groups = dict(choices, selected=selected, six=plan["six"], auto=by_count[plan["action"]])
    if "reduced" in plan:
        groups["reduced"] = by_count[plan["reduced"]]
    if plan["action"] == 6:
        groups["extra"] = [c for c in plan["six"] if c not in selected]
    for name, combos in groups.items():
        yen = sum(settle("trifecta", c, pay, refund) for c in combos)
        hit = any(winning_payout("trifecta", c, pay) > 0 for c in combos)
        scores[name] = [len(combos), yen, int(hit)]
    return dict(method=plan["method"], scope=plan["scope"], risk=plan["risk"], scores=scores,
                regular=not refund and len(pay.get("trifecta") or []) == 1)
