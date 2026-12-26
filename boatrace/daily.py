"""毎日の自動処理（GitHub Actions から30分ごとに呼ぶ）。

1回の実行でやること:
  1. 日付が変わっていたら、前日の予想を pending/ に退避する
  2. pending/ の日について競走成績が出ていれば照合して history/YYYY-MM.json に記録し、
     選手の平均ST・調子・コース成績を更新する
  3. 今日の番組表がまだ正しく取れていなければ取りに行き、朝の予想を作る。
     取れなかった時は理由（公開待ち・通信エラー・解析エラー・開催なし）を記録し、
     次の実行でまた取りに行く。前に取れたデータは空で上書きしない
  4. 締切前のレースの直前情報を取り、出揃っていれば直前予想を作る。
     朝の予想は上書きせず、両方を残す。締切後に取った情報は使わない。
     選手交代があれば出走表から交代後の選手のデータを取り直し、取れなければ予想を保留する
     展示が出揃ったレースは直前オッズも取り、期待値重視の買い目（value_picks）を作る。
     オッズが取れなくても直前予想は止めない（警告のみ）。締切をまたいだオッズは使わない
  5. 締切を過ぎたレースの結果（3連単の組番）を払戻金一覧から取り、的中・不的中を付ける
失敗は work/errors.txt に書き、ワークフローの最後でActionsを失敗扱いにする。
"""
import copy
import datetime as dt
import hashlib
import json
import os
import shutil
import sys
import traceback
from contextlib import nullcontext

from . import accuracy, audit, delivery as delivery_report, hit_challenger, http, inside, live, monitor, motor, portfolios, publication, return_validation, returns, review, safety, scenario, signals, timing_study, trifecta, venue, win_blend
from .config import CACHE, DATA, JST, VENUES, WORK
from .delivery import quick_hits
from .download import lzh_path, read_text
from .morning import add_results
from .features import update_form_ema, update_st_ema
from .model import settle, winning_payout
from .parse import parse_b, parse_k
from .predict import Predictor, adjust_third

SCHEMA = 2
BETS = ("win", "place", "exacta", "quinella", "trifecta")
LIVE_BEFORE = dt.timedelta(minutes=40)   # 締切の何分前から直前情報を見に行くか
RUSH_BEFORE = dt.timedelta(minutes=12)
LIVE_MARGIN = dt.timedelta(seconds=55)  # 展示反映後に公開のために残す時間
ODDS_MARGIN = dt.timedelta(seconds=90)  # オッズ取得時はより早く取得を切り上げる
KEEP_DAYS = 3                            # Actions 上で直前HTMLキャッシュを残す日数
RAW_KEEP_DAYS = 400                      # Actions 上で再学習用のLZHキャッシュを残す日数（約48MB/年）
WAIT_ERROR_AFTER = dt.time(8, 0)         # この時刻を過ぎても番組表が無ければ失敗扱い
# 「開催なし」と判定してよい時刻。どの場も最初の締切は8時台なので、10時を過ぎても
# 番組表が無く、公式の払戻金一覧にも開催場が1つも無ければ開催なしとみなす。
# それより前は払戻金一覧がまだ空のことがある（実際に確認）ので「公開待ち」にする
NO_RACES_AFTER = dt.time(10, 0)
HOLD_MSG = "選手交代を検知しました。最新情報を取得できないため、予想を一時停止しています。"
BOAT_KEYS = ("waku", "toban", "name", "age", "branch", "weight", "cls", "nat_win", "nat_2r",
             "loc_win", "loc_2r", "motor_no", "motor_2r", "boat_no", "boat_2r",
             "setsu_codes", "setsu_pts", "setsu_n")   # 今節の調子（番組表の今節成績。交代時は出走表）
# 予想に必要で、出走表から取れないと交代後の予想を出せない項目
SUB_REQUIRED = ("toban", "cls", "nat_win", "loc_win", "motor_2r", "boat_2r")

# 状態（today.json の status）
OK, WAITING, FETCH_ERROR, PARSE_ERROR, NO_RACES = "ok", "waiting", "fetch_error", "parse_error", "no_races"

ODDS_FAIL_LIMIT = 3                      # 1回の実行でオッズ取得がこの回数失敗したら、残りは取りに行かない

errors: list[str] = []
warnings: list[str] = []
_odds_fail = 0
_offset = dt.timedelta(0)  # テスト用: 時計をずらす


def clock() -> dt.datetime:
    return dt.datetime.now(JST) + _offset


def iso(t: dt.datetime) -> str:
    return t.isoformat(timespec="seconds")


def jload(p, default=None):
    return json.loads(p.read_text()) if p.exists() else default


def jsave(p, obj, indent=None):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":")))


def deadline_of(date: str, hhmm: str) -> dt.datetime:
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(dt.date.fromisoformat(date), dt.time(h % 24, m), JST) + \
        dt.timedelta(days=h // 24)


def migrate(T: dict | None) -> dict | None:
    """旧形式（朝・直前の予想を分けていない）today.json を新形式に読み替える。
    旧形式で直前予想に更新済みのレースは、朝の予想が残っていないので pred_pre は None。"""
    if T is None or T.get("schema") == SCHEMA:
        return T
    T.setdefault("fetched_at", T.get("updated_at"))
    for v in T.get("venues", []):
        for r in v["races"]:
            if "pred_pre" in r:
                continue
            p = [b["p"] for b in sorted(r["boats"], key=lambda b: b["waku"])]
            if r.get("live"):
                r["pred_pre"] = None
                r["pred_live"] = dict(at=r.get("live_at"), model=None, p=p, picks=r["picks"],
                                      exhibition=None, weather=r.get("weather"))
            else:
                r["pred_pre"] = dict(at=None, model=None, p=p, picks=r["picks"])
                r["pred_live"] = None
            r.setdefault("hold", None)
    return T


def status_of(T: dict | None) -> str | None:
    """旧形式（status なし）の today.json も読めるように"""
    if T is None:
        return None
    if "status" in T:
        return T["status"]
    return NO_RACES if T.get("no_races") and not T.get("venues") else OK


# ------------------------------------------------------------- 朝の予想
def load_venue(date):
    """場別モデルの学習終了後、日次照合で未反映の選手成績を補う。"""
    path = DATA / "venue_model.json"
    state = jload(path)
    if not state:
        return None
    day = dt.date.fromisoformat(state["through"]) + dt.timedelta(days=1)
    seen = set(state["days"])
    while day.isoformat() < date:
        if day.isoformat() not in seen and lzh_path("K", day).is_file():
            text = read_text("K", day)
            if text:
                races, entries = parse_k(text, day.isoformat())
                if races and entries:
                    venue.update(state, day.isoformat(), races, entries)
        day += dt.timedelta(days=1)
    if len(state["days"]) > len(seen):
        jsave(path, state)
    return state


def catch_up_courses(state, date):
    """前日までの手元のKだけで学習終了後の不足分を補う。"""
    day = dt.date.fromisoformat(state["through"]) + dt.timedelta(days=1)
    seen = set(state["days"])
    if any(d >= date for d in seen) or state["through"] >= date:
        raise ValueError("当日以降のコース成績は使えません")
    while day.isoformat() < date:
        if day.isoformat() not in seen and lzh_path("K", day).is_file():
            text = read_text("K", day)
            if text:
                _, entries = parse_k(text, day.isoformat())
                if entries:
                    add_results(state, day.isoformat(), entries)
        day += dt.timedelta(days=1)
    if len(state["days"]) > len(seen):
        jsave(DATA / "racer_course.json", state)


def prepare_motors(pred, date, entries):
    try:
        pred.motors = motor.today_table(motor.cached_days(CACHE, date), date, entries)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        warnings.append(f"直近のモーター成績を使えません: {exc}")
        pred.motors = {}


def _read_program(date, expected=()):
    """1レース単位で枠と選手を検査。不完全なBはキャッシュから外して次回取り直す。"""
    day = dt.date.fromisoformat(date)
    path = lzh_path("B", day)
    invalid = path.with_suffix(".lzh.invalid")

    def quarantine():
        if path.is_file():
            path.replace(invalid)

    try:
        text = read_text("B", day)
    except Exception as exc:
        quarantine()
        return None, FETCH_ERROR, f"番組表の取得に失敗: {exc}"
    if text is None:
        return None, WAITING, "番組表がまだ公開されていない"
    try:
        races, entries = parse_b(text, date)
        if not races:
            raise ValueError("レースが1つも読めない")
        cards, duplicate = {}, set()
        for r in races:
            key = r["jcd"], r["rno"]
            if key in cards:
                duplicate.add(key)
            cards[key] = (r, [])
        for boat in entries:
            cards[boat["jcd"], boat["rno"]][1].append(boat)
        missing = set(expected) - cards.keys()
        for key, (_, boats) in cards.items():
            if key in duplicate or not _valid_program(boats):
                boats.clear()
                missing.add(key)
    except Exception as exc:
        quarantine()
        return None, PARSE_ERROR, f"番組表の解析に失敗: {exc}"
    if missing:
        quarantine()
        names = ", ".join(f"{VENUES[jcd]}{rno}R" for jcd, rno in sorted(missing))
        warnings.append(f"番組表で6艇の枠・選手を確認できません: {names}")
    else:
        invalid.unlink(missing_ok=True)
    return cards, OK, None


def _valid_program(boats):
    return (len(boats) == 6 and {b.get("waku") for b in boats} == set(range(1, 7))
            and len({b["toban"] for b in boats if b.get("toban")}) == 6)


def _program_race(date, pred, r, entries):
    race = dict(rno=r["rno"], deadline=r["deadline"], race_name=r["race_name"],
                distance=r["distance"], fixed_course=r["fixed_course"],
                live=False, live_at=None, weather=None, hold=None, boats=[],
                value_picks=None, return_picks=None, odds_at=None, odds_updated=None,
                pred_pre=None, pred_live=None, result=None)
    if not entries:
        race.update(program_missing=True, picks={bt: [] for bt in BETS},
                    hold=dict(at=iso(clock()), reason="番組表で6艇の枠と選手を確認できないため、予想を保留しています。"))
        return race
    boats = [{k: e.get(k) for k in BOAT_KEYS} for e in entries]
    res = pred.race(boats, r["jcd"], "pre", timing=(date, r["deadline"]))
    local = res.get("local")
    grade = signals.rank(res["p"], [local["p"]] if local else [])
    uncertainty = audit.uncertainty(res["p"], [local["p"]] if local else [])
    for b in boats:
        b["avg_st"] = round(float(pred.st[b["toban"]]), 3) if b.get("toban") in pred.st else None
        b["p"] = res["p"][b["waku"] - 1]
        b["motor_form"] = motor.describe(pred.motors.get((r["jcd"], b["motor_no"])))
        b["reasons"] = res["reasons"].get(b["waku"], [])
    race.update(boats=boats, picks=res["picks"], pred_pre=dict(
        at=iso(clock()), model=pred.morning.version if pred.morning else pred.version,
        uncertainty=uncertainty,
        tri_risk=trifecta.risk_level(res["picks"]["trifecta"], res["p"], uncertainty),
        local=local, confidence=grade, scenario=res.get("scenario"), learning=res.get("learning"),
        motor_model=res.get("motor_model"), places_model=res.get("places_model"), p=res["p"], picks=res["picks"]))
    return race


def build_today(date: str, pred: Predictor, now: dt.datetime) -> tuple[dict | None, str, str | None]:
    """戻り値: (today, 状態, 詳細)。状態が OK 以外なら today は None。"""
    cards, status, detail = _read_program(date)
    if status in (FETCH_ERROR, PARSE_ERROR):
        return None, status, detail
    grades, pay_venues = {}, None
    try:
        P = live.pay(date)
        grades = P["grades"]
        pay_venues = len(set(P["grades"]) | {k[0] for k in P["results"]})
    except Exception as e:  # グレード表示用。予想は無くても作れる
        warnings.append(f"払戻金一覧（グレード取得）: {e}")
    if status == WAITING:
        if pay_venues == 0 and now.time() >= NO_RACES_AFTER and now.date().isoformat() == date:
            return None, NO_RACES, "番組表が無く、公式の本日の払戻金一覧にも開催場が無い"
        return None, status, detail
    prepare_motors(pred, date, [e for _, entries in cards.values() for e in entries])
    pred.local_model = load_venue(date)
    by_v = {}
    for r, entries in cards.values():
        v = by_v.setdefault(r["jcd"], dict(
            jcd=r["jcd"], name=VENUES[r["jcd"]], title=r["title"], day=r["day"],
            grade=grades.get(r["jcd"]) or r["grade"], races=[]))
        v["races"].append(_program_race(date, pred, r, entries))
    T = dict(schema=SCHEMA, date=date, status=OK, status_detail=None, no_races=False,
             venues=sorted(by_v.values(), key=lambda v: v["jcd"]))
    return T, OK, None


def retry_program(T, pred):
    """監査照合後に、未確定・締切前の保留分だけを再作成。正常な予想には触れない。"""
    date = T["date"]
    targets = {}
    for v in T["venues"]:
        for race in v["races"]:
            if race.get("result") or race.get("cancelled") or clock() >= deadline_of(date, race["deadline"]):
                continue
            if not race.get("program_missing") and not _valid_program(race["boats"]):
                # 旧版が不完全な番組から作った予想も、再取得できるまで保留する。
                held = _program_race(date, pred, race, [])
                for key in ("program_deadline", "deadline_updated"):
                    if key in race:
                        held[key] = race[key]
                race.clear()
                race.update(held)
            if race.get("program_missing"):
                targets[v["jcd"], race["rno"]] = race
    if not targets:
        return
    # 公式の応答は通常8〜10秒。長い再試行で他場の直前予想を遅らせない。
    with http.time_budget(15):
        cards, status, detail = _read_program(date, targets)
    if status != OK:
        warnings.append(f"保留中の番組表を再取得できません: {detail}")
        return
    if not any(key in cards and cards[key][1] for key in targets):
        return
    prepare_motors(pred, date, [e for _, entries in cards.values() for e in entries])
    pred.local_model = load_venue(date)
    for key, old in targets.items():
        if key not in cards:
            continue
        r, entries = cards[key]
        cutoff = min(deadline_of(date, old["deadline"]), deadline_of(date, r["deadline"]))
        if not entries or clock() >= cutoff:
            continue
        # 場の公式時刻表で締切の変更を確認した場合はそちらを優先。
        if "program_deadline" in old:
            r = dict(r, deadline=old["deadline"])
        repaired = _program_race(date, pred, r, entries)
        if clock() < cutoff:
            old.pop("program_missing")
            old.update(repaired)


# ------------------------------------------------------------- 直前予想
def _show_pre(r: dict):
    """画面の表示を朝の予想に戻す（保留時など）"""
    pre = r.get("pred_pre")
    if not pre:
        return
    for b in r["boats"]:
        b["p"] = pre["p"][b["waku"] - 1]
    r["picks"] = pre["picks"]


VALUE_KEYS = ("trial", "return_method", "value_picks", "return_picks", "odds_at", "odds_updated")


def _attach_odds(picks: dict, od: dict):
    """直前オッズが取れた時、的中重視の買い目にもその時点のオッズを添える（トリガミ判定用）"""
    for bt, items in picks.items():
        tbl = od.get(bt) or {}
        for x in items:
            o = tbl.get(x["combo"])
            if o is not None:
                x["odds"] = o


def live_value(T: dict, v: dict, r: dict, res: dict, pred: Predictor, dl: dt.datetime) -> tuple[dict | None, dict | None]:
    """直前オッズを取り、期待値重視の買い目を作る。戻り値: (保存項目, オッズ表)。使えなければ (None, None)"""
    global _odds_fail
    if _odds_fail >= ODDS_FAIL_LIMIT:
        return None, None
    try:
        od = live.odds(T["date"], v["jcd"], r["rno"])
    except live.OddsClosed:
        return None, None
    except http.BudgetExpired as e:
        warnings.append(f"オッズ {v['name']}{r['rno']}R は次回に延期: {e}")
        return None, None
    except Exception as e:
        _odds_fail += 1
        warnings.append(f"オッズ {v['name']}{r['rno']}R: {e}（直前予想は続行）"
                        + ("。この実行の残りのオッズ取得をやめる" if _odds_fail >= ODDS_FAIL_LIMIT else ""))
        return None, None
    at = clock()
    if at >= dl:  # 取れたのが締切後なら使わない
        return None, None
    res.update(adjust_third(res, od.get("trifecta") or {}))
    return dict(value_picks=pred.value(res, od), odds_at=iso(at), odds_updated=od["updated"]), od


def earlier_podium(venue, rno):
    ranks = {}
    for race in sorted(venue["races"], key=lambda r: r["rno"]):
        if race["rno"] >= rno or race.get("hold") or not race.get("result"):
            continue
        order = race["result"]["order"].split("-")
        for boat in race["boats"]:
            w = str(boat["waku"])
            if not boat.get("scratched"):
                ranks[boat["toban"]] = order.index(w) + 1 if w in order else 0
    return ranks


def update_deadlines(date, venue, times, now):
    """公式の改訂時刻を場全体に反映。結果済み・新旧とも締切済みは固定する。"""
    changed = False
    for race in venue["races"]:
        new = times.get(race["rno"])
        old = race["deadline"]
        if not new or old == new or race.get("result"):
            continue
        if max(deadline_of(date, old), deadline_of(date, new)) <= now:
            continue
        race.setdefault("program_deadline", old)
        race.update(deadline=new, deadline_updated=iso(now))
        # 前倒しを後で知った場合、変更後の締切に間に合わなかった版を表示・集計しない。
        cutoff = deadline_of(date, new)
        last = race.get("pred_live") or {}
        if any(last.get(k) and dt.datetime.fromisoformat(last[k]) >= cutoff for k in ("at", "odds_at")):
            race.update(live=False, live_at=None, pred_live=None, weather=None,
                        **{k: None for k in VALUE_KEYS})
            race.pop("odds_history", None)
            race.pop("drop_risk", None)
            _show_pre(race)
        changed = True
    return changed


def live_targets(T, visited):
    """時刻変更後も締切順を守り、同じレースは1回の実行で1回まで。"""
    return sorted(
        ((deadline_of(T["date"], r["deadline"]), bool(r.get("odds_at")), v["jcd"], r["rno"], v, r)
         for v in T["venues"] for r in v["races"]
         if not r.get("result") and not r.get("cancelled") and not r.get("program_missing")
         and (v["jcd"], r["rno"]) not in visited),
        key=lambda x: x[:4], reverse=True,
    )


def pop_live_target(targets, now):
    """公開の余裕がない先頭のために、まだ間に合う他場の初回取得を止めない。"""
    dl, has_odds, *_ = targets[-1]
    margin = ODDS_MARGIN if has_odds else LIVE_MARGIN
    if now < dl <= now + margin:
        for i in range(len(targets) - 2, -1, -1):
            later, _, _, _, _, race = targets[i]
            if later > now + RUSH_BEFORE:
                break
            if later > now + ODDS_MARGIN and not race.get("live"):
                # 見送った先頭は残す。展示待ちや時刻変更なら再び取得対象になる。
                return targets.pop(i)
    return targets.pop()


def publication_budget(publish_by):
    """後続の展示・出走表の再取得でも先に作った予想の公開時間を守る。"""
    return http.time_budget((publish_by - clock()).total_seconds()) if publish_by else nullcontext()


def live_check(race, code):
    # 原因を推測せず、最後に観測した状態を記録。予想の監査対象には含めない。
    race["live_check"] = dict(code=code, at=iso(clock()))


def refresh_live(T: dict, pred: Predictor):
    visited = set()
    targets = live_targets(T, visited)
    try:
        rates = returns.factors(DATA / "history", T["date"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        warnings.append(f"回収率重視の履歴を読み込めません: {exc}")
        rates = None
    sample, report = None, None
    if rates is not None:
        try:
            sample, report = return_validation.validate(DATA / "history", T["date"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError) as exc:
            warnings.append(f"回収率重視の比較を中止し従来方式を使います: {exc}")
    try:
        tri_methods = trifecta.load(DATA / "history", T["date"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        warnings.append(f"3連単の比較履歴を読み込めないため標準方式を使います: {exc}")
        tri_methods = trifecta.strategies({}, T["date"])
    history = jload(DATA / "signals.json", signals.empty())
    if any(day >= T["date"] for day in history["days"]):
        history = signals.empty()

    def add_quotes(v, r, res, dl, stop):
        """同じ展示から作った予想に限り、オッズ取得成功後にまとめて差し替える。"""
        with http.time_budget(min(45., (stop-clock()).total_seconds())):
            val, od = live_value(T, v, r, res, pred, dl)
        if od is None:
            return False
        watch = {bt: val["value_picks"][bt] + res["picks"][bt] for bt in BETS}
        trail = signals.snapshot(r.get("odds_history", []), val["odds_at"], od["updated"], watch, od)
        r["odds_history"] = trail
        r["drop_risk"] = signals.risk(trail, dl, history)
        val["return_method"] = None
        val["return_picks"] = None
        minutes = round((dl - dt.datetime.fromisoformat(val["odds_at"])).total_seconds() / 60, 1)
        val["trial"] = monitor.forecast(sample, val["value_picks"], minutes, res, od) if getattr(sample, "policy", None) else None
        if val["trial"] and (report or {}).get("execution"):
            val["trial"]["timing_v1"] = report["execution"]["selected"]
        if report and report.get("adaptive", {}).get("active"):
            val["return_picks"], _, _ = sample.policy.select(val["value_picks"], minutes)
            val["return_method"] = "adaptive-v2"
        elif report and report["active"]:
            val["return_picks"] = sample.select(val["value_picks"], rates, minutes)
            val["return_method"] = "calibrated-v1"
        elif rates is not None:
            val["return_picks"] = returns.return_picks(val["value_picks"], rates)
            val["return_method"] = "base"
        _attach_odds(res["picks"], od)
        prediction = r["pred_live"]
        plan = trifecta.forecast(res["picks"]["trifecta"], res["p"], prediction["uncertainty"],
                                  tri_methods[v["jcd"]])
        prediction.update(picks=res["picks"], third_adjustment=res.get("third_adjustment"),
                          hit_challenger_v1=hit_challenger.forecast(res, od, val["odds_at"]),
                          tri_risk=None if plan else trifecta.risk_level(
                              res["picks"]["trifecta"], res["p"], prediction["uncertainty"]),
                          tri_v1=plan, shortlist=plan["options"][plan["method"]] if plan else [], **val)
        r.update(picks=res["picks"], **val)
        return True

    rush = os.getenv("BOATRACE_RUSH") == "true"
    attempts = 0
    denied = 0
    publish_by = None
    pending = []
    followups = 0
    while targets or pending:
        check_by = publish_by
        if pending:
            # 12分以内に初回の展示が重なれば最大4Rまで先に確認。先頭の
            # 3ページ分のオッズに35秒、公開に55秒を残し、後続には使わせない。
            now = clock()
            pending.sort(key=lambda item: deadline_of(T["date"], item[1]["deadline"]))
            earliest = deadline_of(T["date"], pending[0][1]["deadline"])
            publish_by = min(publish_by, earliest - LIVE_MARGIN)
            check_by = min(publish_by, earliest - ODDS_MARGIN)
            more = (targets and followups < 3 and now < check_by and denied < 2
                    and (not rush or attempts < 4) and targets[-1][0] <= now + RUSH_BEFORE
                    and not targets[-1][-1].get("live"))
            if not more:
                for venue, race, prediction in pending:
                    if clock() >= publish_by or denied >= 2:
                        break
                    # 別レースの時刻表で締切変更・版の取り消しがあり得る。
                    deadline = deadline_of(T["date"], race["deadline"])
                    if not race.get("live") or deadline - clock() > LIVE_BEFORE:
                        continue
                    if add_quotes(venue, race, prediction, deadline, publish_by):
                        publish_by = min(publish_by, deadline - ODDS_MARGIN)
                pending.clear()
                followups = 0
                continue
        # 次の場の展示・オッズを待つ間に、取得済みの直前予想の公開が遅れるのを防ぐ。
        if publish_by and clock() >= publish_by:
            now = clock()
            for deadline, _, _, _, _, race in targets:
                if now < deadline <= now + RUSH_BEFORE and not race.get("live"):
                    live_check(race, "budget")
            break
        dl, _, _, _, v, r = pop_live_target(targets, clock())
        if not (dl - LIVE_BEFORE <= clock() < dl):
            continue
        if rush:
            if dl - clock() > RUSH_BEFORE:
                continue
            if attempts >= 4:
                if not r.get("live"):
                    live_check(r, "limit")
                continue
            # 展示だけ成功しオッズが欠けた場合は、追加回の4レース枠内で早めに再試行する。
            complete = r.get("odds_at") and r.get("live_at") and r["odds_at"] >= r["live_at"]
            recent = dt.timedelta(seconds=240 if complete else 150)
            if r.get("live_at") and clock() - dt.datetime.fromisoformat(r["live_at"]) < recent:
                continue
            attempts += 1
        if denied >= 2:
            live_check(r, "blocked")
            r["live_update_failed"] = True
            continue
        if pending:
            followups += 1  # 展示待ち・失敗も確認件数に含める
        visited.add((v["jcd"], r["rno"]))
        try:
            with publication_budget(check_by):
                info = live.beforeinfo(T["date"], v["jcd"], r["rno"])
        except http.BudgetExpired:
            live_check(r, "budget")
            # 既存の公開版を優先。実際の拒否・障害は下のエラー処理を通す。
            continue
        except Exception as e:
            live_check(r, "blocked" if isinstance(e, http.Forbidden) else
                       "parse" if isinstance(e, live.ParseError) else "fetch")
            r["live_update_failed"] = True
            errors.append(f"直前情報 {v['name']}{r['rno']}R: {e}")
            denied = denied + 1 if isinstance(e, http.Forbidden) else 0
            if denied >= 2:
                errors.append("直前情報が連続で拒否されたため次の更新まで取得を停止します")
            continue
        denied = 0
        fetched = clock()
        # 展示前にも時刻表はある。変更時は同じ場の他レースも再整列する。
        times = info.get("deadlines", {})
        if update_deadlines(T["date"], v, times, fetched):
            targets = live_targets(T, visited)
            dl = deadline_of(T["date"], r["deadline"])
        if fetched >= dl or dl - fetched > LIVE_BEFORE:
            live_check(r, "late" if fetched >= dl else "rescheduled")
            continue
        if not info["ready"]:
            live_check(r, "waiting" if len(info.get("boats", {})) == 6 else "incomplete")
            continue
        if (r.get("program_deadline") and fetched >= deadline_of(T["date"], r["program_deadline"])
                and times.get(r["rno"]) != r["deadline"]):
            live_check(r, "deadline")
            r["live_update_failed"] = True
            warnings.append(f"{v['name']}{r['rno']}R の延長後の締切を再確認できません")
            continue
        boats = copy.deepcopy(r["boats"])
        by_w = {b["waku"]: b for b in boats}
        subs = [w for w, bi in info["boats"].items()
                if w in by_w and bi.get("toban") and bi["toban"] != by_w[w]["toban"]]
        if subs:
            try:
                with publication_budget(check_by):
                    card = live.racelist(T["date"], v["jcd"], r["rno"])
                fetched = clock()
                if fetched >= dl:
                    live_check(r, "late")
                    continue
                for w in subs:
                    nb = card.get(w)
                    if nb is None or nb["toban"] != info["boats"][w]["toban"]:
                        raise ValueError(f"枠{w}の交代後の選手が出走表に無い")
                    missing = [k for k in SUB_REQUIRED if nb.get(k) is None]
                    if missing:
                        raise ValueError(f"枠{w}の交代後の選手の項目が無い: {missing}")
            except Exception as e:
                if clock() >= dl:
                    live_check(r, "late")
                    continue
                live_check(r, "held")
                warnings.append(f"選手交代 {v['name']}{r['rno']}R 枠{subs}: 交代後の情報を取得できず保留: {e}")
                r.pop("odds_history", None)
                r.pop("drop_risk", None)
                r.update(hold=dict(reason=HOLD_MSG, at=iso(fetched), detail=str(e)),
                         live=False, live_at=None, pred_live=None,
                         **{k: None for k in VALUE_KEYS})
                _show_pre(r)
                publish_by = min(publish_by or dl, dl - ODDS_MARGIN)
                continue
            for w in subs:
                b = by_w[w]
                b["sub"] = dict(from_toban=b["toban"], from_name=b["name"])
                b.update({k: card[w].get(k) for k in BOAT_KEYS})
                b["avg_st"] = round(float(pred.st[b["toban"]]), 3) if b.get("toban") in pred.st else None
                b["reasons"] = []
            # モーター・ボートの割り当ても出走表の最新に合わせる
            for w, b in by_w.items():
                if w in card:
                    for k in ("motor_no", "motor_2r", "boat_no", "boat_2r"):
                        b[k] = card[w][k]
            warnings.append(f"選手交代 {v['name']}{r['rno']}R 枠{subs}: 交代後の選手で予想")
        used = {}
        prior = earlier_podium(v, r["rno"])
        racing = []
        for b in boats:
            b["earlier_podium"] = prior.get(b["toban"], 0)
            bi = info["boats"].get(b["waku"], {})
            b["exhibition"] = bi.get("exhibition")
            b["course"] = bi.get("course")
            b["tilt"] = bi.get("tilt")
            b["ex_st"] = bi.get("ex_st")
            b["scratched"] = bool(bi.get("scratched"))
            used[b["waku"]] = dict(toban=bi.get("toban"), exhibition=b["exhibition"],
                                   course=b["course"], tilt=b["tilt"], ex_st=b["ex_st"],
                                   scratched=b["scratched"])
            if not b["scratched"]:
                racing.append(b)
        try:
            res = pred.race(racing, v["jcd"], "live", weather=info["weather"])
        except Exception as e:
            live_check(r, "prediction")
            r["live_update_failed"] = True
            errors.append(f"直前予想 {v['name']}{r['rno']}R: {e}")
            continue
        if clock() >= dl:
            live_check(r, "late")
            continue
        changed = subs or any(bool(b.get("scratched")) != used[b["waku"]]["scratched"]
                              for b in r["boats"])
        if changed:
            r.pop("odds_history", None)
            r.pop("drop_risk", None)
        # 先に展示だけで公開可能な版を作る。交代・欠場・復帰前の候補は引き継がない。
        prev = {} if changed else (r.get("pred_live") or {})
        val = {k: prev.get(k) for k in VALUE_KEYS}
        for b in boats:
            b["p"] = res["p"][b["waku"] - 1]  # 欠場艇は 0
            b["motor_form"] = motor.describe(pred.motors.get((v["jcd"], b["motor_no"])))
            b["reasons"] = res["reasons"].get(b["waku"], [])
        pre = r.get("pred_pre") or {}
        refs = [pre["p"]] if pre.get("p") and not any(b.get("sub") or b.get("scratched") for b in boats) else []
        if refs and pre.get("local"):
            refs.append(pre["local"]["p"])
        wind = signals.wind_prediction(history, v["jcd"], info["weather"], res["p"])
        uncertainty = audit.uncertainty(res["p"], refs + ([wind["p"]] if wind and wind.get("p") else []))
        live_check(r, "ready")
        r.pop("live_update_failed", None)
        r["boats"] = boats
        r.update(live=True, live_at=iso(fetched), weather=info["weather"], picks=res["picks"],
                 hold=None,
                 pred_live=dict(uncertainty=uncertainty, wind_model=wind, confidence=signals.rank(res["p"], refs), at=iso(fetched), model=pred.version, start_adjustment="delay-v1",
                                learning=res.get("learning"), motor_model=res.get("motor_model"),
                                places_model=res.get("places_model"),
                                p=res["p"], picks=res["picks"],
                                win_blend_v1=win_blend.forecast(pre.get("p"), res["p"], boats, used),
                                third_adjustment=res.get("third_adjustment"),
                                tri_risk=trifecta.risk_level(res["picks"]["trifecta"], res["p"], uncertainty),
                                tri_v1=None, shortlist=[],
                                exhibition=used, weather=info["weather"], **val),
                 **val)
        publish_by = min(publish_by or dl, dl - LIVE_MARGIN)
        pending.append((v, r, res))
    return report


# ------------------------------------------------------------- 当日の結果
def refresh_results(T: dict):
    now = clock()
    pend = [(v, r) for v in T["venues"] for r in v["races"]
            if r["result"] is None and not r.get("cancelled") and deadline_of(T["date"], r["deadline"]) < now]
    if not pend:
        return
    try:
        p = live.pay(T["date"])
    except Exception as e:
        errors.append(f"払戻金一覧: {e}")
        return
    for v, r in pend:
        x = p["results"].get((v["jcd"], r["rno"]))
        if x and x.get("cancelled"):
            r.pop("result_pending", None)
            r["cancelled"] = True
            continue
        if x and x.get("pending"):
            r["result_pending"] = x["pending"]
            continue
        if x and x["order"]:
            r.pop("result_pending", None)
            r["result"] = dict(order=x["order"], trifecta_yen=x["yen"], pop=x["pop"], note=x["note"],
                               hits=None if r.get("program_missing") else quick_hits(r["picks"], x["order"]),
                               hits_pre=quick_hits(r["pred_pre"]["picks"], x["order"]) if r.get("pred_pre") else None,
                               hits_return=quick_hits(r["return_picks"], x["order"])
                               if r.get("return_picks") and not r.get("hold") else None,
                               hits_value=quick_hits(vp, x["order"]) if (vp := _value_of(r)) is not None else None)


def _value_of(r: dict) -> dict | None:
    """記録する期待値重視の買い目（直前予想があり、保留でないレースだけ）"""
    lv = r.get("pred_live")
    if not lv or r.get("hold"):
        return None
    return lv.get("value_picks")


# ------------------------------------------------------------- 翌朝の照合
def _combos(picks: dict | None):
    return {bt: [p["combo"] for p in picks[bt]] for bt in BETS} if picks else None


def compact(T: dict) -> dict:
    """照合待ちとして残す最小限（朝・直前それぞれの買い目、期待値の詳細、保留かどうか）"""
    races = []
    for v in T["venues"]:
        for r in v["races"]:
            if "pred_pre" in r:
                pre = r["pred_pre"]["picks"] if r["pred_pre"] else None
                lv = r["pred_live"]["picks"] if r.get("pred_live") else None
            else:  # 旧形式: 直前予想で上書きされていて、朝の予想は残っていない
                pre, lv = (None, r["picks"]) if r["live"] else (r["picks"], None)
            vp = _value_of(r)
            plv = r.get("pred_live") or {}
            races.append(dict(jcd=v["jcd"], rno=r["rno"], deadline=r.get("deadline"),
                              hold=bool(r.get("hold")), cancelled=bool(r.get("cancelled")),
                              program_missing=bool(r.get("program_missing")),
                              live_check=r.get("live_check"),
                              pre=_combos(pre), live=_combos(lv), value=_combos(vp),
                              pre_p=(r.get("pred_pre") or {}).get("p"), live_model=plv.get("model"),
                              uncertainty=(plv or r.get("pred_pre") or {}).get("uncertainty"),
                              trial=plv.get("trial"),
                              win_blend_v1=None if r.get("live_update_failed") else plv.get("win_blend_v1"),
                              hit_challenger_v1=None if r.get("live_update_failed") else plv.get("hit_challenger_v1"),
                              tri_v1=None if r.get("live_update_failed") else plv.get("tri_v1"),
                              return_method=plv.get("return_method"),
                              return_picks=plv.get("return_picks") if vp is not None else None,
                              value_picks=vp,
                              odds_at=plv.get("odds_at"), odds_updated=plv.get("odds_updated"),
                              places_pre=(r.get("pred_pre") or {}).get("places_model"),
                              places_live=plv.get("places_model"),
                              local=(r.get("pred_pre") or {}).get("local"),
                              confidence_pre=(r.get("pred_pre") or {}).get("confidence"),
                              confidence_live=plv.get("confidence"), live_p=plv.get("p"),
                              wind_model=plv.get("wind_model"), weather=plv.get("weather"),
                              odds_history=r.get("odds_history", []),
                              scenario=(r.get("pred_pre") or {}).get("scenario"),
                              pre_at=(r.get("pred_pre") or {}).get("at"),
                              live_at=plv.get("at"),
                              model=(r.get("pred_pre") or {}).get("model")))
    return dict(schema=SCHEMA, date=T["date"], races=races, audit_head=T.get("audit_head"),
                audit_late=T.get("audit_late", []))


def _blank():
    # n: その券種を1点以上買ったレース数（期待値重視は見送りがあるので的中率の分母にする）
    return dict(races=0, skip=0, bets={bt: dict(points=0, hits=0, ret=0, n=0) for bt in BETS})


def _add(agg: dict, picks: dict, pay: dict, refund: set) -> dict:
    """1レース分を集計に足し、[点数, 払戻, 的中] を券種ごとに返す"""
    agg["races"] += 1
    if not any(picks[bt] for bt in BETS):
        agg["skip"] += 1  # 全券種見送り
    rec = {}
    for bt in BETS:
        rets = [settle(bt, c, pay, refund) for c in picks[bt]]
        hit = any(winning_payout(bt, c, pay) > 0 for c in picks[bt])
        s = agg["bets"][bt]
        s["points"] += len(rets)
        s["hits"] += int(hit)
        s["ret"] += sum(rets)
        s["n"] += int(bool(rets))
        rec[bt] = [len(rets), sum(rets), int(hit)]
    return rec


def _value_results(detail, pay, ref):
    return {
        bt: [[x["combo"], x["p"], x["odds"], x["ev"], settle(bt, x["combo"], pay, ref),
              int(winning_payout(bt, x["combo"], pay) > 0)] for x in detail[bt]]
        for bt in BETS if detail.get(bt)
    }


def _score_public(day, rec, release, pay, ref):
    stamp, run, version = release
    rec["published"] = dict(at=iso(stamp), run=run, hold=version["hold"])
    if version["hold"]:
        return
    rec["published"].update(publication.rank_info(version))
    out = day["published"]
    for mode, picks in (("hit", version["live"] or version["pre"]),
                        ("value", _combos(version["value_picks"])),
                        ("return", _combos(version["return_picks"]))):
        if picks is not None:
            rec["published"][mode] = _add(out[mode], picks, pay, ref)
    if version.get("win_blend_v1"):
        win_blend.score(day.setdefault("win_blend_v1", {}), version, pay, ref)
    if version.get("hit_challenger_v1") and version.get("odds_at") and version["odds_at"] <= iso(stamp):
        diff = hit_challenger.score(day.setdefault("hit_challenger_v1", {}), version, pay, ref, rec.get("o"))
        if diff:
            rec["hit_diff_v1"] = diff
    if version.get("tri_v1") and version.get("live") and version.get("odds_at"):
        rec["tri_v1"] = trifecta.score(version["tri_v1"], pay, ref)
    trial = version.get("trial")
    if trial and trial.get("version") == 1 and version["value_picks"] is not None:
        vp = _value_results(version["value_picks"], pay, ref)
        rec["published_trial"] = monitor.score(trial, vp)
        if trial.get("accuracy_v1"):
            accuracy.published(day.setdefault("accuracy_v1", {}), trial["accuracy_v1"], vp, pay, ref,
                               version=version)
        if trial.get("portfolios_v1"):
            choices = trial["portfolios_v1"]
            rec["portfolios_v1"] = portfolios.score_saved(choices, vp)
            if "quinella_v1" in trial:
                amounts = {(bt, c): yen for bt, items in vp.items() for c, _, _, _, yen, _ in items}
                rec["study_v1"] = safety.differences(choices, trial["quinella_v1"], amounts)


def settle_day(P: dict, status=None) -> bool:
    from . import settlement
    from .download import retry_pending_result
    from .parse import cancelled_k

    d = dt.date.fromisoformat(P["date"])
    path = lzh_path("K", d)
    invalid = path.with_suffix(".lzh.invalid")
    retry = path.with_suffix(".retry.json")

    def schedule_retry(item):
        item["retry_at"] = iso(clock() + settlement.RETRY)
        jsave(retry, dict(after=item["retry_at"], status=item))

    def defer(reason, issues=None, *, malformed=False):
        item = dict(date=P["date"], reason=reason, races=issues or [])
        if malformed and path.is_file():
            # 壊れたKを次回も使い回したり、コース等の学習で先に読んだりしない。
            path.replace(invalid)
            schedule_retry(item)
        if status is not None:
            status.update(item)
        errors.append(f"{P['date']} {reason}。照合を保留します")
        return False

    cancelled = {(r["jcd"], r["rno"]) for r in P["races"] if r.get("cancelled")}
    all_cancelled = bool(P["races"]) and all(r.get("cancelled") for r in P["races"])
    if not all_cancelled and not path.exists() and retry.exists():
        wait = jload(retry)
        if clock() < dt.datetime.fromisoformat(wait["after"]):
            if status is not None:
                status.update(wait["status"])
                status["retry_at"] = wait["after"]
            return False
    old_result = d < clock().date() - dt.timedelta(days=3)
    try:
        if old_result and not all_cancelled and not path.exists():
            retry_pending_result(d)
        tk = None if all_cancelled else read_text("K", d)
    except Exception as exc:
        # 取得障害は当日の番組の作成を妨げない。キャッシュがあれば解凍失敗。
        return defer(f"競走成績を取得・解凍できません（{type(exc).__name__}）", malformed=path.exists())
    if tk is None and not all_cancelled:
        item = dict(date=P["date"], reason="競走成績の公開待ち", races=[])
        if old_result:
            schedule_retry(item)
        if status is not None:
            status.update(item)
        return False
    try:
        cancelled.update(cancelled_k(tk or "", P["date"]))
        races, entries = parse_k(tk, P["date"]) if tk else ([], [])
        issues = settlement.problems(P, races, entries, cancelled)
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        return defer(f"競走成績の解析失敗（{type(exc).__name__}）", malformed=True)
    if issues or (not races and not cancelled):
        return defer("競走成績に不足・重複・不一致があります", issues, malformed=True)
    invalid.unlink(missing_ok=True)
    retry.unlink(missing_ok=True)
    try:
        verified = audit.verify(DATA / "audit", P)
        timing = review.Timing()
        releases = publication.published(DATA, P, timing)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        return defer(f"予想履歴の検証失敗（{exc}）")
    if not races:  # 全レースの中止が確認できた日。成績・学習には加えない。
        return True
    pay = {(r["jcd"], r["rno"]): r["pay"] for r in races}
    methods = {(r["jcd"], r["rno"]): r.get("kimarite") for r in races}
    refund, order = {}, {}
    for e in entries:
        k = (e["jcd"], e["rno"])
        if e["finish_code"][0] in ("F", "L", "K"):
            refund.setdefault(k, set()).add(e["waku"])
        rank = e["finish"]
        if rank in (1, 2, 3):
            # 同着を最後に読んだ艇の単独着順として記録しない。精算は全払戻行を使う。
            places = order.setdefault(k, {})
            places[rank] = None if rank in places else e["waku"]
    month_p = DATA / "history" / f"{P['date'][:7]}.json"
    H = jload(month_p, dict(month=P["date"][:7], days={}))
    w1 = lambda: dict(races=0, hits=0, ret=0)
    day = dict(schema=SCHEMA, audit_head=P.get("audit_head"), races=0, live=0, hold=0,
               bets=_blank()["bets"],            # 画面に出していた最終の予想（旧形式と互換）
               pred_pre=_blank(), pred_live=_blank(),
               scenario=dict(base=_blank(), mixed=_blank(), known=0, hits=0),
               paired=dict(races=0, pre=_blank(), live=_blank(), waku1=w1()),
               pred_return=_blank(), return_baseline=_blank(),
               pred_value=_blank(),                      # 期待値重視（直前オッズで選んだ買い目）
               paired_value=dict(races=0, live=_blank(), value=_blank()),  # 同じレースで的中重視と比較
               waku1=w1(), list=[])
    state = jload(DATA / "signals.json", signals.empty())
    odds_archive = {}
    day["confidence"] = {g: _blank() for g in "SABC"}
    day["compare_win"] = {}
    if publication.load(DATA, P["date"]):
        day["published"] = {mode: _blank() for mode in ("hit", "value", "return")}
        day["delivery"] = publication.stats(DATA, P["date"])
        issues = []
        day["delivery"]["coverage"] = publication.coverage(P, releases, pay, issues=issues)
        if any(r.get("live_check") for r in P["races"]):
            day["delivery"].update(date=P["date"], issues=issues)
        day["delivery"]["windows"] = delivery_report.windows(
            timing, {(r["jcd"], r["rno"]) for r in P["races"]} & pay.keys())
        day["timing"] = timing.results({k: (p, refund.get(k, set())) for k, p in pay.items()})
    seen = set()
    for r in P["races"]:
        k = (r["jcd"], r["rno"])
        if k not in pay or k in seen:
            continue  # 中止・重複
        seen.add(k)
        if "pre" in r:
            pre, lv = r.get("pre"), r.get("live")
        else:  # 旧形式
            pre, lv = (None, r["picks"]) if r.get("live") else (r["picks"], None)
        # 時刻の記録がない旧形式は従来どおり集計する。
        if r.get("deadline"):
            deadline = deadline_of(P["date"], r["deadline"])
            if r.get("pre_at") and dt.datetime.fromisoformat(r["pre_at"]) >= deadline:
                pre = None
            if r.get("live_at") and dt.datetime.fromisoformat(r["live_at"]) >= deadline:
                lv = None
        vl = r.get("value")
        vdetail = r.get("value_picks")
        if r.get("hold"):
            lv = vl = vdetail = None  # 保留したレースは直前予想の集計に入れない
        if lv is None:
            vl = vdetail = None
        if pre is None and lv is None:
            continue
        ref = refund.get(k, set())
        o = {rank: boat for rank, boat in order.get(k, {}).items() if boat is not None}
        rec = dict(j=r["jcd"], r=r["rno"], deadline=r.get("deadline"), verified=k in verified,
                   uncertainty=r.get("uncertainty"), places_pre=r.get("places_pre"),
                   places_live=r.get("places_live"), l=int(lv is not None), h=int(bool(r.get("hold"))),
                   o="-".join(str(o[i]) for i in (1, 2, 3)) if len(o) == 3 else None)
        if k in releases:
            _score_public(day, rec, releases[k], pay[k], ref)
            timing_study.observe(day.setdefault("timing_study_v1", {}), P["date"], timing, rec,
                                 r.get("odds_history", []), pay[k], ref)
        grade = r.get("confidence_live") if lv else r.get("confidence_pre")
        if grade in day["confidence"] and not r.get("hold"):
            _add(day["confidence"][grade], lv or pre, pay[k], ref)
            rec["confidence"] = grade
        if lv and r.get("deadline"):
            trail = [point for point in r.get("odds_history", [])
                     if dt.datetime.fromisoformat(point["at"]) < deadline]
            if trail:
                odds_archive[f"{k[0]}-{k[1]}"] = trail
            if not ref and P["date"] not in state["days"] and o.get(1):
                signals.learn(state, k[0], r.get("weather"), r.get("live_p"), o[1],
                              trail, deadline)
        if not ref and o.get(1):
            for label, trial, original in (("venue", r.get("local"), pre), ("wind", r.get("wind_model"), lv)):
                if trial and trial.get("p") and original and original["win"]:
                    row = day["compare_win"].setdefault(label, [0, 0, 0, 0, 0])
                    a = original["win"][0]
                    b = str(trial["p"].index(max(trial["p"])) + 1)
                    for idx, value in enumerate((1, int(a == str(o[1])), int(b == str(o[1])),
                                                 settle("win", a, pay[k], ref), settle("win", b, pay[k], ref))):
                        row[idx] += value
        day["races"] += 1
        day["live"] += int(lv is not None)
        day["hold"] += int(bool(r.get("hold")))
        fin = _blank()
        rec.update(_add(fin, lv or pre, pay[k], ref))
        for bt in BETS:
            for x in ("points", "hits", "ret", "n"):
                day["bets"][bt][x] += fin["bets"][bt][x]
        w1_ret = settle("win", "1", pay[k], ref)
        w1_hit = int(winning_payout("win", "1", pay[k]) > 0)
        for agg in (day["waku1"],) + ((day["paired"]["waku1"],) if pre and lv else ()):
            agg["races"] += 1
            agg["hits"] += w1_hit
            agg["ret"] += w1_ret
        if pre:
            if r.get("confidence_pre") and not r.get("hold"):
                rec["confidence_pre"] = r["confidence_pre"]
            rec["pre"] = _add(day["pred_pre"], pre, pay[k], ref)
            outlook = r.get("scenario")
            if outlook and outlook["through"] < P["date"] and not ref and len(o) == 3:
                trial = day["scenario"]
                _add(trial["base"], pre, pay[k], ref)
                _add(trial["mixed"], outlook["picks"], pay[k], ref)
                method = "".join((methods[k] or "").split())
                if method:
                    best = max(outlook["methods"], key=lambda x: x["p"])["name"]
                    trial["known"] += 1
                    category = method if method in scenario.METHODS else "その他"
                    trial["hits"] += int(best == category)
                rec["scenario"] = dict(model=outlook["model"], method=method,
                                       forecast=outlook["methods"])
        if lv:
            rec["live"] = _add(day["pred_live"], lv, pay[k], ref)
        if vl is not None:
            rp = r.get("return_picks")
            if rp is not None:
                rec["return"] = _add(day["pred_return"], _combos(rp), pay[k], ref)
                _add(day["return_baseline"], vl, pay[k], ref)
                rec["return_picks"] = rp
                rec["return_method"] = r.get("return_method")
            rec["value"] = _add(day["pred_value"], vl, pay[k], ref)
            day["paired_value"]["races"] += 1
            _add(day["paired_value"]["live"], lv, pay[k], ref)
            _add(day["paired_value"]["value"], vl, pay[k], ref)
            if r.get("deadline") and r.get("odds_at"):
                try:
                    dl_dt = deadline_of(P["date"], r["deadline"])
                    oa_dt = dt.datetime.fromisoformat(r["odds_at"])
                    rec["odds_min"] = round((dl_dt - oa_dt).total_seconds() / 60, 1)
                except ValueError:
                    pass
            if isinstance(vdetail, dict):
                # 期待値閾値の事後検証用に [組番, 予測確率, 取得オッズ, 期待値, 払戻, 的中] を残す（全見送りは {}）
                rec["vp"] = _value_results(vdetail, pay[k], ref)
                if (k in verified and (r.get("trial") or {}).get("version") == 1
                        and r.get("odds_at") and r.get("deadline")
                        and dt.datetime.fromisoformat(r["odds_at"]) < deadline):
                    rec["trial_v1"] = monitor.score(r["trial"], rec["vp"])
        if pre and lv:
            day["paired"]["races"] += 1
            _add(day["paired"]["pre"], pre, pay[k], ref)
            _add(day["paired"]["live"], lv, pay[k], ref)
        day["list"].append(rec)
    if releases:
        day["inside_samples"] = inside.samples(day["list"], releases)
        try:
            past = inside.history(DATA / "history", P["date"])
            day["inside_check"] = inside.evaluate(past, P["date"], day["inside_samples"])
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            warnings.append(f"1号艇の比較を保留: {exc}")
    H["days"][P["date"]] = day  # 同じ日をもう一度照合しても上書きになる（二重計上しない）
    jsave(month_p, H)
    if odds_archive:
        jsave(DATA / "odds" / (P["date"] + ".json"), odds_archive)
    if P["date"] not in state["days"]:
        state["days"].append(P["date"])
        jsave(DATA / "signals.json", state)
    local_path = DATA / "venue_model.json"
    if local_path.exists():
        local = jload(local_path)
        venue.update(local, P["date"], races, entries)
        jsave(local_path, local)
    course_path = DATA / "racer_course.json"
    if course_path.exists():
        state = jload(course_path)
        add_results(state, P["date"], entries)
        jsave(course_path, state)
    # 平均STと直近の調子の更新（その日の成績を1回だけ反映）
    st_p = DATA / "racer_st.json"
    st = jload(st_p)
    if P["date"] > st["as_of"]:
        update_st_ema(st["ema"], [(e["toban"], e["st"], e["st_flag"]) for e in entries])
        st["as_of"] = P["date"]
        jsave(st_p, st)
    fm_p = DATA / "racer_form.json"
    fm = jload(fm_p)
    if fm is not None and P["date"] > fm["as_of"]:
        update_form_ema(fm["ema"], [(e["jcd"], e["rno"], e["waku"], e["toban"], e["finish_code"], e["finish"])
                                    for e in entries])
        fm["as_of"] = P["date"]
        jsave(fm_p, fm)
    return True


def backfill_morning_risk(T: dict, now: dt.datetime):
    """更新前の朝予想の確率から表示を補完。締切済みの予想・採点には触れない。"""
    for venue in T["venues"]:
        for race in venue["races"]:
            pre = race.get("pred_pre")
            if not pre or "tri_risk" in pre or race.get("result") or not race.get("deadline"):
                continue
            if now < deadline_of(T["date"], race["deadline"]):
                pre["tri_risk"] = trifecta.risk_level(pre["picks"]["trifecta"], pre["p"], pre.get("uncertainty"))


def backfill_setsu(T: dict, pred: Predictor | None = None):
    """今節成績や平均STの項目が入る前に作った today.json に、番組表と Predictor から補完する。
    番組表は取得済み（キャッシュ）のものを読む"""
    races = [(v, r) for v in T["venues"] for r in v["races"]]
    if not races:
        return
    if pred is not None:
        for _, r in races:
            for b in r["boats"]:
                if "avg_st" not in b:
                    b["avg_st"] = round(float(pred.st[b["toban"]]), 3) if b.get("toban") in pred.st else None
    if all("setsu_n" in b and "setsu_codes" in b for _, r in races for b in r["boats"]):
        return
    try:
        _, entries = parse_b(read_text("B", dt.date.fromisoformat(T["date"])), T["date"])
    except Exception as e:
        warnings.append(f"今節成績の補完に失敗: {e}")
        return
    by = {(e["jcd"], e["rno"], e["waku"], e["toban"]): e for e in entries}
    for v, r in races:
        for b in r["boats"]:
            e = by.get((v["jcd"], r["rno"], b["waku"], b["toban"]))
            if e is None:
                continue
            if "setsu_n" not in b:
                b["setsu_pts"], b["setsu_n"] = e.get("setsu_pts"), e.get("setsu_n")
            if "setsu_codes" not in b:
                b["setsu_codes"] = e.get("setsu_codes")


def check(T: dict):
    if all(r.get("program_missing") for v in T["venues"] for r in v["races"]):
        errors.append("番組表で6艇の枠と選手を確認できたレースがありません")
    for v in T["venues"]:
        for r in v["races"]:
            if r.get("program_missing"):
                continue
            for name, p in (("朝", (r.get("pred_pre") or {}).get("p")),
                            ("直前", (r.get("pred_live") or {}).get("p")),
                            ("表示", [b["p"] for b in r["boats"]])):
                if p is None:
                    continue
                s = sum(p)
                if not (0.98 < s < 1.02) or len(r["boats"]) == 0:
                    errors.append(f"確率の検証に失敗 {v['name']}{r['rno']}R {name} 合計={s:.3f}")


def prune_cache(today: dt.date):
    """古い取得キャッシュを消す。直前情報HTMLは数日分、再学習にも使うLZHは約1年分を残す"""
    live_limit = today - dt.timedelta(days=KEEP_DAYS)
    for d in (CACHE / "live").glob("????????"):
        if d.name < live_limit.strftime("%Y%m%d"):
            shutil.rmtree(d, ignore_errors=True)
    raw_limit = today - dt.timedelta(days=RAW_KEEP_DAYS)
    for f in (CACHE / "raw").glob("*/*/*.lzh"):
        try:
            fd = dt.datetime.strptime(f.stem[1:], "%y%m%d").date()
        except ValueError:
            continue
        if fd < raw_limit:
            f.unlink()


def migrate_public_ranks():
    """初回だけ既存の成績を補完。月別ファイルと索引を同じ更新で公開する。"""
    folder = DATA / "history"
    try:
        if jload(folder / "index.json", {}).get("rank_schema") == 1:
            return True
        for path in sorted(folder.glob("????-??.json")):
            month = jload(path)
            if publication.backfill_ranks(DATA, month):
                tmp = path.with_suffix(".tmp")
                jsave(tmp, month)
                tmp.replace(path)
        return True
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        warnings.append(f"過去の公開ランクを確認できないため次回再試行します: {exc}")
        return False


def settle_pending(now):
    """前日までの成績を日付順に反映。照合失敗時は後続日だけを待機させる。"""
    pending_status = []
    for path in sorted((DATA / "pending").glob("*.json")):
        if path.stem >= now.date().isoformat():
            continue
        # EMAは時系列順が必須。新しい日を先に反映すると遅れた日が永久に抜ける。
        if pending_status:
            reason = f"{pending_status[0]['date']} の照合完了待ち"
            pending_status.append(dict(date=path.stem, reason=reason, races=[]))
            continue
        try:
            batch = jload(path)
            if batch["date"] != path.stem:
                raise ValueError("照合待ちの日付とファイル名が異なります")
            status = {}
            if settle_day(batch, status):
                path.unlink()
            else:
                pending_status.append(status)
                if dt.date.fromisoformat(batch["date"]) < now.date() - dt.timedelta(days=2):
                    errors.append(f"{batch['date']} の競走成績が2日たっても取得できない")
        except Exception as exc:
            reason = f"照合処理に失敗（{type(exc).__name__}）"
            pending_status.append(dict(date=path.stem, reason=reason, races=[]))
            errors.append(f"{path.stem} {reason}\n{traceback.format_exc()}")
    if pending_status:
        # 反映時期が異なる場合は、両方に反映済みの最終日を表示する。
        dates = [jload(DATA / name, {}).get("as_of")
                 for name in ("racer_st.json", "racer_form.json")]
        through = min((day for day in dates if day), default=None)
        for item in pending_status:
            item["applied_through"] = through
    return pending_status


# ------------------------------------------------------------- 本体
def run(now_override: dt.datetime | None = None) -> dict:
    global _offset, _odds_fail
    _odds_fail = 0
    errors.clear()
    warnings.clear()
    _offset = (now_override - dt.datetime.now(JST)) if now_override else dt.timedelta(0)
    now = clock()
    target = now.date().isoformat()
    tp = DATA / "today.json"
    T = migrate(jload(tp))
    report = None
    history_error_count = 0
    ranks_ready = False
    pending_status = []
    try:
        if os.environ.get("GITHUB_ACTIONS") == "true":  # 手元の3年分のキャッシュは消さない
            prune_cache(now.date())
        # 1. 前日分を照合待ちへ（1回だけ）
        if T is not None and T["date"] != target and status_of(T) == OK \
                and T.get("venues") and not T.get("archived"):
            jsave(DATA / "pending" / f"{T['date']}.json", compact(T))
            T["archived"] = True
        # 2. 過去の照合エラーはActionsに報告し、当日分の取得成否からは分ける。
        ranks_ready = migrate_public_ranks()
        pending_status = settle_pending(now)
        history_error_count = len(errors)
        pred = Predictor()
        if pred.morning:
            catch_up_courses(pred.morning.state, target)
        if (DATA / "motor_model.json").exists() and pred.motor_model is None:
            warnings.append("基準モデルが変わったため直近の機力補正を停止しました")
        # 3. 今日の番組表（正しく取れるまで毎回）
        rebuilding = T is None or T["date"] != target or status_of(T) != OK
        if rebuilding:
            newT, st, detail = build_today(target, pred, now)
            if st == OK:
                T = newT
            else:
                if st in (FETCH_ERROR, PARSE_ERROR):
                    errors.append(detail)
                elif st == WAITING:
                    (errors if now.time() >= WAIT_ERROR_AFTER else warnings).append(detail)
                if st == NO_RACES or T is None or not T.get("venues"):
                    T = dict(schema=SCHEMA, date=target, venues=[], no_races=st == NO_RACES)
                # 前に取れたデータ（前日分など）があれば残し、画面で「前回のデータ」と示す
                T.update(status=st, status_detail=detail)
        T["target_date"] = target
        T["stale"] = T["date"] != target
        # 4, 5. 当日の直前予想と結果
        if T["date"] == target and status_of(T) == OK:
            audit.verify(DATA / "audit", compact(T))
            try:
                if not rebuilding:
                    retry_program(T, pred)
                if pred.motors is None:
                    prepare_motors(pred, target, [
                        dict(jcd=v["jcd"], motor_no=b.get("motor_no"), motor_2r=b.get("motor_2r"))
                        for v in T["venues"] for r in v["races"] for b in r["boats"]])
                backfill_morning_risk(T, clock())
                backfill_setsu(T, pred)
                if os.getenv("BOATRACE_RUSH") != "true":
                    refresh_results(T)
                report = refresh_live(T, pred)
                T["reliability"] = (report or {}).get("accuracy", {}).get("confidence")
                check(T)
            finally:
                # 後続レースで例外が起きても、すでに更新した予想と履歴を一致させる。
                T["audit_head"], T["audit_late"] = audit.append(DATA / "audit", compact(T), clock())
    except Exception:
        errors.append(traceback.format_exc())
    if T is None:
        T = dict(schema=SCHEMA, date=target, target_date=target, venues=[], no_races=False,
                 status=FETCH_ERROR, status_detail="処理中のエラー", stale=False)
    T["schema"] = SCHEMA
    T["status"] = status_of(T)
    T.setdefault("status_detail", None)
    T["update_failed"] = len(errors) > history_error_count
    T["attempted_at"] = iso(now)                 # 最終更新試行
    if not T["update_failed"] and status_of(T) in (OK, NO_RACES):
        T["fetched_at"] = iso(now)               # 当日の最終取得成功
    T["updated_at"] = T.get("fetched_at")        # 旧画面との互換（データの新しさ）
    delivery = dict(date=target, **publication.stats(DATA, target))
    if not T.get("stale") and T["status"] == OK:
        try:
            delivery_report.attach(T, compact(T), DATA, delivery)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            warnings.append(f"直前予想の公開状況を集計できません: {exc}")
    jsave(tp, T)
    # 月ごとの内容が変わった時だけ成績画面で取り直せるようにする。
    versions = {path.stem: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted((DATA / "history").glob("????-??.json"))}
    comparison = None
    try:
        prior = jload(DATA / "history" / "index.json", {})
        if prior.get("month_versions") == versions:
            comparison = prior.get("hit_challenger_v1")
        if not comparison:
            comparison = hit_challenger.report(DATA)
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
        warnings.append(f"的中率の比較を保留: {exc}")
    jsave(DATA / "history" / "index.json", dict(months=list(versions), month_versions=versions,
                                              hit_challenger_v1=comparison,
                                              rank_schema=int(ranks_ready),
                                              updated_at=iso(now), return_validation=report,
                                              delivery=delivery, pending=pending_status))
    WORK.mkdir(exist_ok=True)
    (WORK / "errors.txt").write_text("\n".join(errors))
    return T


def main():
    now = None
    if len(sys.argv) > 1:  # テスト用: 時刻を指定
        now = dt.datetime.fromisoformat(sys.argv[1]).replace(tzinfo=JST)
    T = run(now)
    for e in warnings:
        print("WARNING:", e, file=sys.stderr)
    for e in errors:
        print("ERROR:", e, file=sys.stderr)
    rs = [r for v in T["venues"] for r in v["races"]]
    print(f"{T['target_date']} 状態={T['status']} 場={len(T['venues'])} レース={len(rs)} "
          f"直前反映={sum(r['live'] for r in rs)} 保留={sum(bool(r.get('hold')) for r in rs)} "
          f"結果={sum(r['result'] is not None for r in rs)} エラー={len(errors)}")


if __name__ == "__main__":
    main()
