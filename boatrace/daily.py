"""毎日の自動処理（GitHub Actions から30分ごとに呼ぶ）。

1回の実行でやること:
  1. 日付が変わっていたら、前日の予想を pending/ に退避し、今日の番組表から朝の予想を作る
  2. pending/ の日について競走成績が出ていれば照合して history/YYYY-MM.json に記録し、
     選手の平均STを更新する
  3. 締切が近いレースの直前情報を取り、出揃っていれば予想を作り直す（live）。締切後は作り直さない
  4. 締切を過ぎたレースの結果（3連単の組番）を払戻金一覧から取り、的中・不的中を付ける
失敗は work/errors.txt に書き、ワークフローの最後でActionsを失敗扱いにする。
"""
import datetime as dt
import json
import os
import sys
import traceback

from . import live
from .config import DATA, JST, VENUES, WORK
from .download import read_text
from .features import update_st_ema
from .model import settle
from .parse import parse_b, parse_k
from .predict import Predictor

BETS = ("win", "place", "exacta", "quinella", "trifecta")
LIVE_BEFORE = dt.timedelta(minutes=40)   # 締切の何分前から直前情報を見に行くか
# 締切を過ぎたら予想は作り直さない（買えない時点の予想で成績を付けないため）
KEEP_DAYS = 3                            # 取得キャッシュを残す日数（Actions のキャッシュを太らせない）
errors: list[str] = []
warnings: list[str] = []


def jload(p, default=None):
    return json.loads(p.read_text()) if p.exists() else default


def jsave(p, obj, indent=None):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":")))


def deadline_of(date: str, hhmm: str) -> dt.datetime:
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(dt.date.fromisoformat(date), dt.time(h % 24, m), JST) + \
        dt.timedelta(days=h // 24)


BOAT_KEYS = ("waku", "toban", "name", "age", "branch", "weight", "cls", "nat_win", "nat_2r",
             "loc_win", "loc_2r", "motor_no", "motor_2r", "boat_no", "boat_2r")


def build_today(date: str, pred: Predictor) -> dict:
    tb = read_text("B", dt.date.fromisoformat(date))
    T = dict(date=date, venues=[], no_races=tb is None)
    if tb is None:
        return T
    races, entries = parse_b(tb, date)
    grades = {}
    try:
        grades = live.pay(date)["grades"]
    except Exception as e:  # グレード表示用。無くても予想はできる
        errors.append(f"払戻金一覧（グレード取得）: {e}")
    by_v = {}
    for r in races:
        boats = [{k: e[k] for k in BOAT_KEYS} for e in entries
                 if e["jcd"] == r["jcd"] and e["rno"] == r["rno"]]
        res = pred.race(boats, r["jcd"], "pre")
        for b in boats:
            b["p"] = res["p"][b["waku"] - 1]
            b["reasons"] = res["reasons"].get(b["waku"], [])
        v = by_v.setdefault(r["jcd"], dict(
            jcd=r["jcd"], name=VENUES[r["jcd"]], title=r["title"], day=r["day"],
            grade=grades.get(r["jcd"]) or r["grade"], races=[]))
        v["races"].append(dict(
            rno=r["rno"], deadline=r["deadline"], race_name=r["race_name"],
            distance=r["distance"], fixed_course=r["fixed_course"], live=False, live_at=None,
            weather=None, boats=boats, picks=res["picks"], result=None))
    T["venues"] = sorted(by_v.values(), key=lambda v: v["jcd"])
    return T


def refresh_live(T: dict, pred: Predictor, now: dt.datetime):
    for v in T["venues"]:
        for r in v["races"]:
            if r["live"]:
                continue
            dl = deadline_of(T["date"], r["deadline"])
            if not (dl - LIVE_BEFORE <= now < dl):
                continue
            try:
                info = live.beforeinfo(T["date"], v["jcd"], r["rno"])
            except Exception as e:
                errors.append(f"直前情報 {v['name']}{r['rno']}R: {e}")
                continue
            if not info["ready"]:
                continue
            boats = []
            for b in r["boats"]:
                bi = info["boats"].get(b["waku"], {})
                if bi.get("toban") and bi["toban"] != b["toban"]:
                    # 選手交代。予想は番組表の選手のデータのまま（失敗扱いにはしない）
                    warnings.append(f"直前情報の選手不一致 {v['name']}{r['rno']}R 枠{b['waku']}")
                b["exhibition"] = bi.get("exhibition")
                b["course"] = bi.get("course")
                b["tilt"] = bi.get("tilt")
                b["scratched"] = bool(bi.get("scratched"))
                if not b["scratched"]:
                    boats.append(b)
            res = pred.race(boats, v["jcd"], "live", weather=info["weather"])
            for b in r["boats"]:
                b["p"] = res["p"][b["waku"] - 1]  # 欠場艇は 0
                b["reasons"] = res["reasons"].get(b["waku"], [])
            r.update(live=True, live_at=now.isoformat(timespec="minutes"),
                     weather=info["weather"], picks=res["picks"])


def quick_hits(picks: dict, order: str) -> dict:
    o = order.split("-")
    srt = lambda s: "-".join(sorted(s.split("-")))
    return dict(
        win=any(p["combo"] == o[0] for p in picks["win"]),
        place=any(p["combo"] in o[:2] for p in picks["place"]),
        exacta=any(p["combo"] == "-".join(o[:2]) for p in picks["exacta"]),
        quinella=any(srt(p["combo"]) == srt("-".join(o[:2])) for p in picks["quinella"]),
        trifecta=any(p["combo"] == order for p in picks["trifecta"]),
    )


def refresh_results(T: dict, now: dt.datetime):
    pend = [(v, r) for v in T["venues"] for r in v["races"]
            if r["result"] is None and deadline_of(T["date"], r["deadline"]) < now]
    if not pend:
        return
    try:
        p = live.pay(T["date"])
    except Exception as e:
        errors.append(f"払戻金一覧: {e}")
        return
    for v, r in pend:
        x = p["results"].get((v["jcd"], r["rno"]))
        if x and x["order"]:
            r["result"] = dict(order=x["order"], trifecta_yen=x["yen"], pop=x["pop"], note=x["note"],
                               hits=quick_hits(r["picks"], x["order"]))


# ------------------------------------------------------------- 翌朝の照合
def compact(T: dict) -> dict:
    """照合待ちとして残す最小限（買い目と live かどうか）"""
    return dict(date=T["date"], races=[
        dict(jcd=v["jcd"], rno=r["rno"], live=r["live"],
             picks={bt: [p["combo"] for p in r["picks"][bt]] for bt in BETS})
        for v in T["venues"] for r in v["races"]])


def settle_day(P: dict) -> bool:
    d = dt.date.fromisoformat(P["date"])
    tk = read_text("K", d)
    if tk is None:
        return False
    races, entries = parse_k(tk, P["date"])
    pay = {(r["jcd"], r["rno"]): r["pay"] for r in races}
    refund, order = {}, {}
    for e in entries:
        k = (e["jcd"], e["rno"])
        if e["finish_code"][0] in ("F", "L", "K"):
            refund.setdefault(k, set()).add(e["waku"])
        if e["finish"] in (1, 2, 3):
            order.setdefault(k, {})[e["finish"]] = e["waku"]
    month_p = DATA / "history" / f"{P['date'][:7]}.json"
    H = jload(month_p, dict(month=P["date"][:7], days={}))
    day = dict(races=0, live=0, bets={bt: dict(points=0, hits=0, ret=0) for bt in BETS}, list=[])
    for r in P["races"]:
        k = (r["jcd"], r["rno"])
        if k not in pay:
            continue  # 中止など
        rec = dict(j=r["jcd"], r=r["rno"], l=int(r["live"]),
                   o="-".join(str(order[k][i]) for i in (1, 2, 3)) if len(order.get(k, {})) == 3 else None)
        day["races"] += 1
        day["live"] += int(r["live"])
        for bt in BETS:
            rets = [settle(bt, c, pay[k], refund.get(k, set())) for c in r["picks"][bt]]
            hit = any(settle(bt, c, pay[k], set()) > 0 for c in r["picks"][bt])
            s = day["bets"][bt]
            s["points"] += len(rets)
            s["hits"] += int(hit)
            s["ret"] += sum(rets)
            rec[bt] = [len(rets), sum(rets), int(hit)]
        day["list"].append(rec)
    H["days"][P["date"]] = day
    jsave(month_p, H)
    # 平均STの更新（その日の成績を1回だけ反映）
    st_p = DATA / "racer_st.json"
    st = jload(st_p)
    if P["date"] > st["as_of"]:
        update_st_ema(st["ema"], [(e["toban"], e["st"], e["st_flag"]) for e in entries])
        st["as_of"] = P["date"]
        jsave(st_p, st)
    return True


def check(T: dict):
    for v in T["venues"]:
        for r in v["races"]:
            s = sum(b["p"] for b in r["boats"])
            if not (0.98 < s < 1.02) or len(r["boats"]) == 0:
                errors.append(f"確率の検証に失敗 {v['name']}{r['rno']}R 合計={s:.3f}")


def prune_cache(today: dt.date):
    """古い取得キャッシュを消す（同じ日のうちは二度取りしない、という目的には数日分で足りる）"""
    import shutil
    from .config import CACHE
    limit = today - dt.timedelta(days=KEEP_DAYS)
    for d in (CACHE / "live").glob("????????"):
        if d.name < limit.strftime("%Y%m%d"):
            shutil.rmtree(d, ignore_errors=True)
    for f in (CACHE / "raw").glob("*/*/*.lzh"):
        try:
            fd = dt.datetime.strptime(f.stem[1:], "%y%m%d").date()
        except ValueError:
            continue
        if fd < limit:
            f.unlink()


def main():
    now = dt.datetime.now(JST)
    if len(sys.argv) > 1:  # テスト用: 時刻を指定
        now = dt.datetime.fromisoformat(sys.argv[1]).replace(tzinfo=JST)
    today = now.date().isoformat()
    pred = Predictor()
    tp = DATA / "today.json"
    T = jload(tp)
    try:
        if os.environ.get("GITHUB_ACTIONS") == "true":  # 手元の3年分のキャッシュは消さない
            prune_cache(now.date())
        if T is None or T["date"] != today:
            if T is not None and T["venues"]:
                jsave(DATA / "pending" / f"{T['date']}.json", compact(T))
            T = build_today(today, pred)
        # 照合待ちの日を処理
        for p in sorted((DATA / "pending").glob("*.json")) if (DATA / "pending").exists() else []:
            P = jload(p)
            if settle_day(P):
                p.unlink()
            elif dt.date.fromisoformat(P["date"]) < now.date() - dt.timedelta(days=2):
                errors.append(f"{P['date']} の競走成績が2日たっても取得できない")
        pred = Predictor()  # 平均STが更新されたかもしれないので読み直す
        refresh_live(T, pred, now)
        refresh_results(T, now)
        check(T)
    except Exception:
        errors.append(traceback.format_exc())
    if T is None:  # 初回に番組表の取得で失敗した場合。何も保存せず失敗にする
        WORK.mkdir(exist_ok=True)
        (WORK / "errors.txt").write_text("\n".join(errors))
        print("ERROR:", *errors, file=sys.stderr)
        return
    T["updated_at"] = now.isoformat(timespec="seconds")
    if T.get("venues") is not None:
        jsave(tp, T)
    # 成績ページ用の月一覧
    months = sorted(p.stem for p in (DATA / "history").glob("????-??.json"))
    jsave(DATA / "history" / "index.json", dict(months=months, updated_at=T["updated_at"]))
    WORK.mkdir(exist_ok=True)
    (WORK / "errors.txt").write_text("\n".join(errors))
    for e in warnings:
        print("WARNING:", e, file=sys.stderr)
    for e in errors:
        print("ERROR:", e, file=sys.stderr)
    n_live = sum(r["live"] for v in T["venues"] for r in v["races"])
    n_res = sum(r["result"] is not None for v in T["venues"] for r in v["races"])
    print(f"{today} 場={len(T['venues'])} レース={sum(len(v['races']) for v in T['venues'])} "
          f"直前反映={n_live} 結果={n_res} エラー={len(errors)}")


if __name__ == "__main__":
    main()
