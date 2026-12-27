"""次の daily を起動する。接続前の失敗だけを有限回再試行する。

応答を受け取れない場合は GitHub 側で POST が成立済みかもしれない。
二重起動を避けるため、接続確立失敗と判別できないエラーは再送しない。
"""
import os
import re
import subprocess
import sys
import time

BACKOFF = (5, 15, 30)
DIAL_FAILURE = re.compile(
    r"\bdial tcp\b[^\r\n]*:\s*(?:i/o timeout|connect: connection refused)\s*$",
    re.MULTILINE,
)


def dispatch(repo, ref, rush, wait_only, *, run=subprocess.run, sleep=time.sleep):
    command = ["gh", "api", "-X", "POST",
               f"repos/{repo}/actions/workflows/daily.yml/dispatches",
               "-f", f"ref={ref}", "-f", f"inputs[rush]={rush}",
               "-f", f"inputs[wait_only]={wait_only}"]
    for attempt in range(len(BACKOFF) + 1):
        try:
            result = run(command, capture_output=True, text=True, timeout=45)
        except subprocess.TimeoutExpired:
            # プロセスが応答待ちの段階だった可能性があるので再送しない。
            print("::error::次回起動の応答を確認できません（重複防止のため再送しません）",
                  file=sys.stderr)
            return 1
        if result.stdout:
            print(result.stdout, end="")
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)
        if result.returncode == 0:
            return 0
        if not DIAL_FAILURE.search(result.stderr or "") or attempt == len(BACKOFF):
            return result.returncode
        delay = BACKOFF[attempt]
        print(f"::warning::GitHubへの接続確立失敗。{delay}秒後に次回の起動を再試行します",
              file=sys.stderr)
        sleep(delay)
    raise AssertionError("unreachable")


def main():
    return dispatch(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF_NAME"],
                    os.environ["NEXT_RUSH"], os.environ["NEXT_WAIT_ONLY"])


if __name__ == "__main__":
    sys.exit(main())
