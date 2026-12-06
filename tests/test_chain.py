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
