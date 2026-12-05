"""行儀のよいHTTP取得。

- 連続アクセスは REQUEST_INTERVAL 秒以上あける（プロセス内で共有）
- User-Agent にリポジトリURLを入れる（ブラウザのふりはしない）
- cache_path を渡すと、あればそれを返して二度取りしない

取得には curl を使う。www1.mbrace.or.jp の前段（Akamai）が Python requests からの
接続を 403 にする一方、同じ User-Agent の curl は 200 を返すため（2026-12-05 確認）。
"""
import subprocess
import time
from pathlib import Path

from .config import REQUEST_INTERVAL, USER_AGENT

_last = 0.0


class NotFound(Exception):
    pass


def _curl(url: str) -> tuple[int, bytes]:
    p = subprocess.run(
        ["curl", "-sS", "--compressed", "-A", USER_AGENT, "--max-time", "60",
         "-w", "\n%{http_code}", url],
        capture_output=True,
    )
    if p.returncode != 0:
        raise ConnectionError(p.stderr.decode(errors="replace").strip())
    body, _, code = p.stdout.rpartition(b"\n")
    return int(code), body


def get(url: str, cache_path: Path | None = None, retries: int = 3) -> bytes:
    global _last
    if cache_path is not None and cache_path.exists():
        return cache_path.read_bytes()
    err = None
    for attempt in range(retries):
        wait = REQUEST_INTERVAL - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()
        try:
            code, body = _curl(url)
        except ConnectionError as e:
            err = e
            time.sleep(5 * (attempt + 1))
            continue
        if code == 404:
            raise NotFound(url)
        if code >= 500 or code == 429:
            err = RuntimeError(f"HTTP {code} {url}")
            time.sleep(10 * (attempt + 1))
            continue
        if code != 200:
            raise RuntimeError(f"HTTP {code} {url}")
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(cache_path.suffix + ".tmp")
            tmp.write_bytes(body)
            tmp.replace(cache_path)
        return body
    raise RuntimeError(f"取得失敗: {url}: {err}")
