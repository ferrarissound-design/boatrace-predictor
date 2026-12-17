import json
import subprocess
from pathlib import Path

import pytest
import yaml

from boatrace import chain, daily, publication
from conftest import at, before, odds_table, DATE, program


def test_last_on_time_release_wins_even_when_followed_by_failure_and_late_release(env):
    daily.run(at("07:00"))
    publication.record(env.data, "1", at("07:00"), at("07:01"), True)
    env.before[4, 1] = before()
    env.odds[4, 1] = odds_table()
    t = daily.run(at("09:42"))
    publication.record(env.data, "2", at("09:42"), at("09:43"), True)
    env.odds[4, 1] = odds_table(.01, "09:50")
    later = daily.run(at("09:50"))
    publication.record(env.data, "3", at("09:50"), at("09:51"), False)
    publication.record(env.data, "4", at("09:59"), at("10:00"), True)
    publication.record(env.data, "4", at("09:51"), at("09:52"), True)
    assert t["audit_head"] != later["audit_head"]
    pending = daily.compact(later)
    shown = publication.published(env.data, pending)
    assert shown[4,1][1] == "2"
    assert shown[4,1][2]["value_picks"] == t["venues"][0]["races"][0]["value_picks"]
    env.k_text = "K"
    assert daily.settle_day(pending)
    day = daily.jload(env.data/"history"/"2026-12.json")["days"][DATE]
    assert day["list"][0]["published"]["run"] == "2"
    assert day["published"]["hit"]["races"] == 3
    assert day["published"]["value"]["races"] == 1
    assert day["published"]["value"]["skip"] == 0
    assert day["pred_value"]["skip"] == 1
    first = day["list"][0]
    assert first["published_trial"]
    assert first["study_v1"] == dict(changes={}, quinella=[])
    assert all("study_v1" not in race for race in day["list"][1:])
    assert set(first["portfolios_v1"]) == set(shown[4,1][2]["trial"]["portfolios_v1"])
    assert first["portfolios_v1"]["adaptive"][:2] == first["published_trial"]["adaptive"][:2]
    assert all("portfolios_v1" not in race for race in day["list"][1:])
    assert day["delivery"]["attempts"] == 4
    assert day["delivery"]["successes"] == 3
    assert day["delivery"]["average"] == 60
    assert day["delivery"]["quotes"] == 2 and day["delivery"]["on_time"] == 1
    assert day["delivery"]["odds_delay"] == 330


def test_no_publication_without_receipt_or_unknown_hash(env):
    t = daily.run(at("07:00"))
    pending = daily.compact(t)
    assert publication.published(env.data, pending) == {}
    publication.record(env.data, "1", at("07:00"), at("07:01"), True)
    path = env.data/"releases"/(DATE+".json")
    records = json.loads(path.read_text())
    records["1"]["head"] = "unknown"
    daily.jsave(path, records)
    with pytest.raises(ValueError):
        publication.published(env.data, pending)


def test_publish_early_while_other_races_wait(env):
    env.program = program(deadlines=("10:00","10:10"))
    env.before[4, 1] = before()
    env.odds[4, 1] = odds_table()
    t = daily.run(at("09:59"))
    assert t["venues"][0]["races"][0]["live"]
    assert ("before", 4, 2) not in env.calls
    assert not daily.errors


def test_advance_and_no_repeat(env):
    today = dict(date=DATE, status="ok", venues=[dict(races=[dict(deadline="10:22")])])
    day = at("10:00").date()
    assert publication.lead(env.data, day) == 195
    daily.jsave(env.data/"today.json", today)
    publication.record(env.data, "1", at("09:00"), at("09:03"), True)
    publication.record(env.data, "2", at("09:00"), at("09:30"), False)
    lead = publication.lead(env.data, day)
    assert lead == 225
    assert chain.dispatch(at("10:13"), today, lead) == (315, False, False)
    today["attempted_at"] = at("10:18").replace(second=30).isoformat()
    assert chain.dispatch(at("10:19"), today, lead) == (960, False, False)
    today["venues"][0]["races"][0]["deadline"] = "10:15"
    assert chain.dispatch(at("10:08"), today, lead) == (195, False, True)


def test_stage_contains_app_history_and_no_internal_logs(tmp_path):
    root = Path(__file__).resolve().parents[1]
    steps = yaml.safe_load((root/".github/workflows/daily.yml").read_text())["jobs"]["update"]["steps"]
    script = next(s["run"] for s in steps if s.get("name") == "配信用ファイルを準備")
    subprocess.run(["bash", "-ec", script], cwd=root, env={"RUNNER_TEMP": str(tmp_path)}, check=True)
    site = tmp_path/"pages"
    for name in ("sw.js","manifest.webmanifest","icons/icon-192.png","app.js","index.html",
                 "data/today.json","data/history/index.json"):
        assert (site/name).is_file()
    assert not (site/"data/audit").exists()
