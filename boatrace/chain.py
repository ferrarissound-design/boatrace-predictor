"""日次処理（daily.yml）の「次の回」をいつ起動するかを決める。

GitHub の定期実行（schedule）は間引かれることがあり、2026-12-06 は予定22回のうち2回しか
動かなかった。そこで各回の最後に次の回を自分で起動して、実行どうしでつなぐ。
定期実行は、つながりが切れた時に再開させる保険として残す。

- 更新の時刻は従来の定期実行と同じ、日本時間 6:05〜23:35 の毎時5分・35分
- 1回のジョブは最長6時間なので、夜（23:35〜翌6:05）は「待つだけの回」を1回はさんでつなぐ

  python -m boatrace.chain   →  sleep=<待つ秒数> と wait_only=<true|false> を1行ずつ出す
                                （GitHub Actions の $GITHUB_OUTPUT にそのまま追記する形）
"""
import datetime as dt

from .config import JST

FIRST = dt.time(6, 5)                 # その日の最初の更新
LAST = dt.time(23, 35)                # その日の最後の更新
MINUTES = (5, 35)                     # 毎時この分に更新
MARGIN = dt.timedelta(minutes=1)      # これより近い時刻は間に合わないので次に回す
MAX_WAIT = dt.timedelta(hours=5)      # 1回で待つ上限（ジョブの上限6時間より短く）


def slots(day: dt.date):
    """その日の更新時刻（日本時間）"""
    for h in range(FIRST.hour, LAST.hour + 1):
        for m in MINUTES:
            t = dt.time(h, m)
            if FIRST <= t <= LAST:
                yield dt.datetime.combine(day, t, JST)


def next_slot(now: dt.datetime) -> dt.datetime:
    now = now.astimezone(JST)
    for day in (now.date(), now.date() + dt.timedelta(days=1)):
        for s in slots(day):
            if s >= now + MARGIN:
                return s
    raise AssertionError("翌日には必ず更新時刻がある")


def plan(now: dt.datetime) -> tuple[int, bool]:
    """(待つ秒数, 次に起動する回が「待つだけの回」か)。
    次の更新時刻まで MAX_WAIT より長い（夜）なら、MAX_WAIT だけ待って「待つだけの回」を起動し、
    その回がまた残りを待って更新の回を起動する。"""
    wait = next_slot(now) - now
    if wait > MAX_WAIT:
        return int(MAX_WAIT.total_seconds()), True
    return max(0, int(wait.total_seconds())), False


def main():
    sleep, wait_only = plan(dt.datetime.now(JST))
    print(f"sleep={sleep}")
    print(f"wait_only={'true' if wait_only else 'false'}")


if __name__ == "__main__":
    main()
