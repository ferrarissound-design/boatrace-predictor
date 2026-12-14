"""月曜の定期再学習が起動しなかった場合だけ、日次更新から補う。"""
import datetime as dt
import json
import subprocess

from .config import JST

WORKFLOW = "repos/{owner}/{repo}/actions/workflows/refresh.yml"


def check(now, *, dispatch=False):
    now = now.astimezone(JST)
    # 通常の03:17起動には余裕を持たせ、朝の更新以降に確認する。
    if now.weekday() != 0 or now.hour < 6:
        return False
    since = now.replace(hour=3, minute=17, second=0, microsecond=0)
    result = subprocess.check_output(
        ["gh", "api", WORKFLOW + "/runs?branch=main&per_page=1"], text=True, timeout=15)
    runs = json.loads(result)["workflow_runs"]
    # 実行中、失敗や手動キャンセルも起動済み。繰り返し再実行しない。
    if runs and dt.datetime.fromisoformat(runs[0]["created_at"]) >= since:
        return False
    if dispatch:
        subprocess.run(["gh", "api", "-X", "POST", WORKFLOW + "/dispatches",
                        "-f", "ref=main"], check=True, timeout=15)
        print("月曜の再学習が未起動のため実行を依頼しました")
    return True


if __name__ == "__main__":
    check(dt.datetime.now(JST), dispatch=True)
