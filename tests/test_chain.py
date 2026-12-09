"""日次処理を実行どうしでつなぐ時の「次の回」の時刻（boatrace.chain）のテスト。"""
import datetime as dt

from conftest import at

from boatrace import chain


def wait_of(t):
    s, wait_only = chain.plan(t)
    return dt.timedelta(seconds=s), wait_only


def test_daytime_waits_until_next_slot():
    assert wait_of(at("10:08")) == (dt.timedelta(minutes=27), False)    # 10:35 まで
    assert wait_of(at("10:36")) == (dt.timedelta(minutes=29), False)    # 11:05 まで


def test_too_close_slot_is_skipped():
    # 締切の判定と同じく、間に合わない時刻は次に回す（1分未満は次）
    assert wait_of(at("10:34").replace(second=30)) == (dt.timedelta(minutes=30, seconds=30), False)


def test_slots_cover_6_05_to_23_35():
    ts = [s.strftime("%H:%M") for s in chain.slots(dt.date(2026, 12, 6))]
    assert ts[0] == "06:05" and ts[-1] == "23:35" and len(ts) == 36


def test_night_bridged_by_one_wait_only_run():
    # 23:35 の回が終わった後 → 5時間待って「待つだけの回」を起動
    s, wait_only = chain.plan(at("23:38"))
    assert wait_only and s == 5 * 3600
    # 待つだけの回（04:38頃）→ 06:05 まで待って更新の回を起動
    assert wait_of(at("04:39", "2026-12-07")) == (dt.timedelta(hours=1, minutes=26), False)


def test_early_morning_before_first_slot():
    assert wait_of(at("05:00")) == (dt.timedelta(hours=1, minutes=5), False)


def test_every_wait_fits_in_one_job():
    t = at("00:00")
    for _ in range(24 * 12):        # 1日を5分きざみで
        s, _wait_only = chain.plan(t)
        assert 0 < s <= chain.MAX_WAIT.total_seconds()
        t += dt.timedelta(minutes=5)


def test_output_format(capsys):
    chain.main()
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("sleep=") and out[0][6:].isdigit()
    assert out[1] in ("wait_only=true", "wait_only=false")


def _today(deadlines, date="2026-12-06", status="ok", stale=False, done=False):
    return dict(
        date=date, status=status, stale=stale,
        venues=[dict(jcd=4, races=[dict(rno=i + 1, deadline=d, result={"order": "1-2-3"} if done else None)
                                   for i, d in enumerate(deadlines)])],
    )


def test_active_race_window_adds_15min_slots():
    td = _today(["10:30", "15:00"])
    # 10:08 → 10:20 の時点で 10:30 締切まで10分（35分以内）なので 10:20 に起動する
    s, wait_only = chain.plan(at("10:08"), td)
    assert not wait_only and dt.timedelta(seconds=s) == dt.timedelta(minutes=12)
    # 11:08 → 次の締切(15:00)まで遠いので 11:20 は入れず 11:35 の30分間隔に戻る
    s, wait_only = chain.plan(at("11:08"), td)
    assert not wait_only and dt.timedelta(seconds=s) == dt.timedelta(minutes=27)


def test_midnight_final_result_adds_23_50_once():
    # 23:30 締切で結果がまだ無い時は 23:50 に1回取りに行く
    td_pending = _today(["23:30"], done=False)
    s, wait_only = chain.plan(at("23:36"), td_pending)
    assert not wait_only and dt.timedelta(seconds=s) == dt.timedelta(minutes=14)
    # 結果取得済みなら 23:50 は足さず夜の待機に入る
    td_done = _today(["23:30"], done=True)
    s, wait_only = chain.plan(at("23:36"), td_done)
    assert wait_only and s == 5 * 3600


def test_stale_or_failed_today_falls_back_to_30min():
    assert chain.plan(at("10:08"), _today(["10:30"], stale=True)) == (27 * 60, False)
    assert chain.plan(at("10:08"), _today(["10:30"], status="fetch_error")) == (27 * 60, False)
    assert chain.plan(at("10:08"), _today(["10:30"], date="2026-12-05")) == (27 * 60, False)
