"""daily.yml の、壊れると気づきにくい設定のテスト（起動のつなぎ方・push・公開前の確認）。"""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def daily():
    w = yaml.safe_load((ROOT / ".github" / "workflows" / "daily.yml").read_text())
    return w, w[True]          # YAML 1.1 では「on」が True として読まれる


def step(job, text):
    return next(s for s in job["steps"] if text in (s.get("name", "") + s.get("run", "") + s.get("uses", "")))


def test_triggers_and_concurrency():
    w, on = daily()
    assert "schedule" in on                                  # 保険として残す
    assert on["workflow_dispatch"]["inputs"]["wait_only"]["default"] is False
    assert w["concurrency"] == {"group": "daily", "cancel-in-progress": False}


def test_update_starts_from_latest_and_fails_on_push_error():
    w, _ = daily()
    up = w["jobs"]["update"]
    assert "wait_only" in up["if"]
    assert step(up, "actions/checkout")["with"]["ref"] == "${{ github.ref_name }}"
    names = [s.get("name") or s.get("uses") for s in up["steps"]]
    # push → JSONの確認 → デプロイ の順（push に失敗したら公開しない）
    i_push = names.index("データをコミット")
    i_check = names.index("公開するJSONが読めることを確かめる")
    i_deploy = names.index("actions/deploy-pages@v4")
    assert i_push < i_check < i_deploy
    assert "scripts/commit_data.sh" in up["steps"][i_push]["run"]
    assert "continue-on-error" not in up["steps"][i_push]


def test_next_run_is_chained_even_after_failure():
    w, _ = daily()
    nx = w["jobs"]["next"]
    # update に依存しない（更新の失敗や、待つだけの回で update が飛ばされても次をつなぐ）
    assert "needs" not in nx
    assert "refs/heads/main" in nx["if"]
    assert nx["permissions"]["actions"] == "write"
    assert nx["timeout-minutes"] * 60 > 5 * 3600            # 夜の待ち（最大5時間）が入る
    assert "boatrace.chain" in step(nx, "boatrace.chain")["run"]
    run = step(nx, "dispatches")["run"]
    assert "daily.yml/dispatches" in run and "inputs[wait_only]" in run
