from datetime import date, timedelta

import pytest

from boatrace import accuracy, daily, publication
from conftest import DATE, at, before


def test_published_confidence_is_independent_of_later_grade_and_outcome():
    end = date.fromisoformat(DATE)
    previous = end - timedelta(days=1)
    yes = dict(win=[1, 150, 1], trifecta=[6, 0, 0])
    no = dict(win=[1, 0, 0], trifecta=[6, 0, 0])
    public = dict(phase="live", confidence="B", hit=yes)
    row = dict(o="1-2-3", l=1, live=no, confidence="A", published=public)
    records = [
        row, dict(row, published=dict(phase="pre", confidence="A", hit=no)),
        dict(row, published=dict(public, hold=True)), dict(row, published={}),
        dict(row, published=dict(hit=yes)), dict(row, published=dict(public, phase=None)),
    ]
    result = accuracy.confidence({previous: records, end: [row], end-timedelta(days=31): [row]}, end)
    assert result["live"]["A"]["n"] == 6
    assert result["live"]["A"]["win"][0] == 0
    p = result["published"]
    assert set(p["live"]) == {"B"} and p["live"]["B"]["n"] == 1
    assert p["live"]["B"]["win"][0] == 1
    assert p["pre"]["A"]["n"] == 1 and p["pre"]["A"]["win"][0] == 0


def test_old_receipts_can_only_be_enriched_from_matching_verified_publication(env):
    daily.run(at("07:00"))
    env.before[4, 1] = before()
    t = daily.run(at("09:45"))
    publication.record(env.data, "first", at("09:45"), at("09:46"), True)
    # 2Rには後から直前予想を作るが、公開失敗により朝のみが対象。
    env.before[4, 2] = before()
    last = daily.run(at("10:12"))
    publication.record(env.data, "later", at("10:12"), at("10:13"), False)
    env.k_text = "K"
    assert daily.settle_day(daily.compact(last))
    month = daily.jload(env.data/"history/2026-12.json")
    rows = month["days"][DATE]["list"]
    for rec, race, phase in zip(rows, t["venues"][0]["races"], ["live", "pre", "pre"], strict=True):
        assert rec["published"].pop("phase") == phase
        assert rec["published"].pop("confidence") == race["pred_" + phase]["confidence"]
    assert publication.backfill_ranks(env.data, month) == 3
    assert publication.backfill_ranks(env.data, month) == 0
    assert [r["published"]["phase"] for r in rows] == ["live", "pre", "pre"]
    rows[0]["published"]["run"] = "wrong"
    with pytest.raises(ValueError, match="公開記録"):
        publication.backfill_ranks(env.data, month)


def test_first_update_migrates_verified_ranks_and_retries_after_mismatch(env, monkeypatch):
    import hashlib
    t = daily.run(at("07:00"))
    publication.record(env.data, "run", at("07:00"), at("07:01"), True)
    env.k_text = "K"
    assert daily.settle_day(daily.compact(t))
    folder = env.data / "history"
    path = folder / "2026-12.json"
    month = daily.jload(path)
    rows = month["days"][DATE]["list"]
    for r in rows:
        r["published"].pop("confidence")
        r["published"].pop("phase")
    rows[-1]["published"]["run"] = "wrong"
    daily.jsave(path, month)
    daily.jsave(folder / "index.json", {"months": ["2026-12"]})
    assert not daily.run(at("07:10"))["update_failed"]
    assert daily.jload(path) == month
    assert daily.jload(folder / "index.json")["rank_schema"] == 0
    rows[-1]["published"]["run"] = "run"
    daily.jsave(path, month)
    daily.run(at("07:20"))
    index = daily.jload(folder / "index.json")
    assert index["rank_schema"] == 1
    assert index["month_versions"]["2026-12"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert all(r["published"]["phase"] == "pre" for r in daily.jload(path)["days"][DATE]["list"])
    monkeypatch.setattr(publication, "backfill_ranks", lambda *a: pytest.fail("migration repeated"))
    daily.run(at("07:30"))
