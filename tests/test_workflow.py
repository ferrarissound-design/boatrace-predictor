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


def test_deploy_waits_for_artifact_and_retries_once():
    w, _ = daily()
    up = w["jobs"]["update"]
    assert w["permissions"]["actions"] == "read"             # 成果物の一覧を読む
    steps = up["steps"]
    i_upload = next(i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/upload-pages-artifact"))
    i_wait = next(i for i, s in enumerate(steps) if s.get("name") == "公開用の成果物が見えるまで待つ")
    i_deploy = next(i for i, s in enumerate(steps) if s.get("id") == "deploy")
    i_retry = next(i for i, s in enumerate(steps) if s.get("id") == "deploy_retry")
    assert i_upload < i_wait < i_deploy < i_retry
    name = steps[i_upload]["with"]["name"]
    assert steps[i_wait]["env"]["ARTIFACT"] == name
    assert steps[i_deploy]["with"]["artifact_name"] == name
    assert steps[i_retry]["with"]["artifact_name"] == name
    # 1回目の失敗だけ許し、やり直しの失敗はジョブの失敗にする
    assert steps[i_deploy]["continue-on-error"] is True
    assert "continue-on-error" not in steps[i_retry]
    assert steps[i_retry]["if"] == "steps.deploy.outcome == 'failure'"
    assert "deploy_retry" in up["environment"]["url"]


def test_next_run_is_chained_even_after_failure():
    w, _ = daily()
    nx = w["jobs"]["next"]
    # update が push した最新の today.json で次の時刻を決める。
    # ただし更新の失敗や、待つだけの回で update が飛ばされても次をつなぐ（取り消しの時だけ止まる）
    assert nx["needs"] == "update"
    assert "!cancelled()" in nx["if"]
    assert "always()" not in nx["if"]
    assert "refs/heads/main" in nx["if"]
    assert nx["permissions"]["actions"] == "write"
    assert nx["timeout-minutes"] * 60 > 5 * 3600            # 夜の待ち（最大5時間）が入る
    assert "boatrace.chain" in step(nx, "boatrace.chain")["run"]
    dispatch = step(nx, "boatrace.dispatch_retry")
    assert dispatch["env"]["NEXT_RUSH"] == "${{ steps.plan.outputs.rush }}"
    assert dispatch["env"]["NEXT_WAIT_ONLY"] == "${{ steps.plan.outputs.wait_only }}"
    assert "continue-on-error" not in dispatch


def test_retrain_cache_is_kept_alive():
    """retrain.yml が戻す places-v1-a/b/c を、7日で消える前に定期的に戻しておく"""
    k = yaml.safe_load((ROOT / ".github" / "workflows" / "cache-keepalive.yml").read_text())
    r = yaml.safe_load((ROOT / ".github" / "workflows" / "retrain.yml").read_text())
    assert "schedule" in k[True]
    restore = lambda w: {s["with"]["restore-keys"] for j in w["jobs"].values() for s in j["steps"]
                         if s.get("uses", "").startswith("actions/cache/restore")
                         and s["with"]["restore-keys"].startswith("places-v1-")}
    assert restore(r) and restore(k) == restore(r)
    for j in k["jobs"].values():
        for s in j["steps"]:
            if s.get("uses", "").startswith("actions/cache/restore"):
                assert s["with"]["fail-on-cache-miss"] is True


def test_save_raw_even_after_partial_failure():
    steps = daily()[0]["jobs"]["update"]["steps"]
    restore, save = [next(s for s in steps if s.get("uses", "").startswith("actions/cache/" + k))
                     for k in ("restore", "save")]
    assert restore["with"]["key"] == save["with"]["key"]
    assert restore["with"]["path"] == save["with"]["path"] == "cache"
    assert restore["with"]["restore-keys"] == "fetch-cache-"
    run = next(s for s in steps if "boatrace.daily" in s.get("run", ""))
    commit = next(s for s in steps if "commit_data" in s.get("run", ""))
    receipt = next(s for s in steps if "boatrace.publication" in s.get("run", ""))
    retry = next(s for s in steps if s.get("id") == "deploy_retry")
    assert steps.index(restore) < steps.index(run) < steps.index(commit) < steps.index(retry)
    assert steps.index(retry) < steps.index(receipt) < steps.index(save)
    assert "!cancelled()" in save["if"] and "!cancelled()" in receipt["if"]
    assert "steps.deploy_retry.outcome" in receipt["env"]["PUBLISHED"]


def test_weekly_fallback_does_not_break_daily_chain():
    job = daily()[0]["jobs"]["next"]
    watch = step(job, "boatrace.refresh_watch")
    assert watch["continue-on-error"] is True
    assert job["steps"].index(watch) < job["steps"].index(step(job, "boatrace.chain"))
