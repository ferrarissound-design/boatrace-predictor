"""日次処理（daily.yml）の「次の回」をいつ起動するかを決める。

GitHub の定期実行（schedule）は間引かれることがあり、2026-12-06 は予定22回のうち2回しか
動かなかった。そこで各回の最後に次の回を自分で起動して、実行どうしでつなぐ。
定期実行は、つながりが切れた時に再開させる保険として残す。

- 基本の更新時刻は従来の定期実行と同じ、日本時間 6:05〜23:35 の毎時5分・35分
- 当日の番組表（today.json）があり、締切が近いレースがある時間帯は毎時20分・50分も加えて
  15分間隔にし、締切3〜12分前には間に1回追加する。展示終了〜締切の短い間（約15〜20分）を取りこぼしにくくする
- 23:20 以降に締切がある最終盤のレースで結果未取得のものがあれば 23:50 に1回だけ結果を取りに行く
- 1回のジョブは最長6時間なので、夜（最終更新〜翌6:05）は「待つだけの回」を1回はさんでつなぐ

  python -m boatrace.chain   →  sleep=<待つ秒数> と wait_only=<true|false> を1行ずつ出す
                                （GitHub Actions の $GITHUB_OUTPUT にそのまま追記する形）
"""
import datetime as dt
import json

from .config import DATA, JST
from .publication import lead

FIRST = dt.time(6, 5)                 # その日の最初の更新
LAST = dt.time(23, 35)                # 基本の最後の更新
LATE_RESULT = dt.time(23, 50)         # ミッドナイト最終盤の結果回収用
MINUTES = (5, 35)                     # 基本の更新分（毎時）
RUSH = (12, 27, 42, 57)
EXTRA_MINUTES = (20, 50)              # 締切が近いレースがある時間帯に足す更新分
ACTIVE_BEFORE = dt.timedelta(minutes=35)  # この時間内に締切が来るレースがあれば15分間隔にする
MARGIN = dt.timedelta(minutes=1)      # これより近い時刻は間に合わないので次に回す
MAX_WAIT = dt.timedelta(hours=5)      # 1回で待つ上限（ジョブの上限6時間より短く）


def slots(day: dt.date):
    """その日の基本の更新時刻（日本時間・30分おき）"""
    for h in range(FIRST.hour, LAST.hour + 1):
        for m in MINUTES:
            t = dt.time(h, m)
            if FIRST <= t <= LAST:
                yield dt.datetime.combine(day, t, JST)


def _races_of(day: dt.date, today: dict | None) -> list[tuple[dt.datetime, bool]]:
    """当日（status=ok・staleでない）の (締切日時, 結果取得済みか) 一覧"""
    if not isinstance(today, dict) or today.get("status") != "ok" or today.get("stale"):
        return []
    if today.get("date") != day.isoformat():
        return []
    out = []
    for v in today.get("venues") or []:
        for r in v.get("races") or []:
            hhmm = r.get("deadline")
            if r.get("cancelled") or not hhmm or ":" not in hhmm:
                continue
            try:
                h, m = map(int, hhmm.split(":"))
            except ValueError:
                continue
            dl = dt.datetime.combine(day, dt.time(h % 24, m), JST) + dt.timedelta(days=h // 24)
            out.append((dl, r.get("result") is not None))
    return out


def schedule_slots(day: dt.date, today: dict | None = None) -> list[dt.datetime]:
    """その日の更新時刻一覧。締切が近い時間帯に追加する"""
    out = set(slots(day))
    races = _races_of(day, today)
    if races:
        for h in range(FIRST.hour, 24):
            for m in EXTRA_MINUTES:
                t = dt.time(h, m)
                if t < FIRST or t > LATE_RESULT:
                    continue
                s = dt.datetime.combine(day, t, JST)
                if t <= LAST and any(dt.timedelta(0) < dl - s <= ACTIVE_BEFORE for dl, _ in races):
                    out.add(s)
                elif t == LATE_RESULT and (
                    any(dt.timedelta(0) < dl - s <= ACTIVE_BEFORE for dl, _ in races)
                    or any(not done and dt.datetime.combine(day, dt.time(23, 20), JST) < dl <= s
                           for dl, done in races)
                ):
                    out.add(s)
        # 通常の回の中間。直近の取得失敗時は負荷を増やさない。
        if not today.get("update_failed"):
            for hour in range(FIRST.hour, LAST.hour + 1):
                for minute in RUSH:
                    slot = dt.datetime.combine(day, dt.time(hour, minute), JST)
                    if slot.time() <= LAST and any(not done and 3 <= (dl-slot).total_seconds()/60 <= 12
                                                   for dl, done in races):
                        out.add(slot)
    return sorted(out)


def _load_today() -> dict | None:
    p = DATA / "today.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def missing_quotes(day, today):
    """未取得の締切を抽出。予想保留中・終了済みは前倒しの理由にしない。"""
    if not _races_of(day, today):
        return set()
    missing = [r for venue in today.get("venues", []) for r in venue.get("races", [])
               if not r.get("cancelled") and not r.get("odds_at") and not r.get("hold") and r.get("result") is None]
    filtered = dict(today, venues=[dict(races=missing)])
    return {dl for dl, _ in _races_of(day, filtered)}


def dispatch(now, today, seconds):
    """近い締切に公開が間に合うよう前倒し。追加回かどうかは元の時刻で判定する。"""
    now = now.astimezone(JST)
    for day in (now.date(), now.date() + dt.timedelta(days=1)):
        races = _races_of(day, today)
        missing = missing_quotes(day, today) if seconds else set()
        for slot in schedule_slots(day, today):
            if slot < now + MARGIN:
                continue
            when = slot
            if races and not today.get("update_failed"):
                # 新しい枠は増やさず、追加回だけ最大150秒前倒し。展示前の空振りを避ける。
                if slot.minute in RUSH and seconds:
                    advance = dt.timedelta(seconds=150)
                    last = today.get("attempted_at")
                    if last and slot-advance <= dt.datetime.fromisoformat(last) <= now:
                        continue
                    for dl in missing:
                        target = dl - dt.timedelta(seconds=seconds+300)
                        if max(now+MARGIN, slot-advance) <= target < slot:
                            when = min(when, target)
                for dl, done in races:
                    if not done and dl >= slot:
                        when = min(when, dl - dt.timedelta(seconds=seconds))
            when = max(when, dt.datetime.combine(day, FIRST, JST))
            if when < now + MARGIN:
                # 直前の前倒し回を二重起動しない。未実行なら間に合う最短で起動。
                last = today.get("attempted_at")
                if last and dt.datetime.fromisoformat(last) >= when:
                    continue
                when = now + MARGIN
            wait = when - now
            if wait > MAX_WAIT:
                return int(MAX_WAIT.total_seconds()), True, False
            return int(wait.total_seconds()), False, slot.minute in RUSH
    raise AssertionError("翌日には必ず更新時刻がある")


def plan(now, today=None):
    """前倒しをしない基本の予定（待つ秒数、夜間の待機か）。"""
    return dispatch(now, today, 0)[:2]


def main():
    now = dt.datetime.now(JST)
    today = _load_today()
    sleep, wait_only, rush = dispatch(now, today, lead(DATA, now.date()))
    print(f"sleep={sleep}")
    print(f"wait_only={'true' if wait_only else 'false'}")
    print(f"rush={str(rush).lower()}")


if __name__ == "__main__":
    main()
