#!/usr/bin/env bash
# 予想データ（site/data）をコミットして push する（daily.yml から呼ぶ）。
#   scripts/commit_data.sh <ブランチ名>
# push できなかった時は、途中の rebase を取り消して終了コード1で終わる。
# 以前は失敗しても成功扱いになり、衝突マーカー入りの today.json が残ったまま
# Pages に上がる流れだった（2026-12-06 の再実行で発生）。
set -u
branch="${1:?ブランチ名を指定してください}"
wait="${PUSH_RETRY_WAIT:-5}"

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add site/data
if git diff --cached --quiet; then
  echo "変更なし"
  exit 0
fi
git commit -q -m "data: $(TZ=Asia/Tokyo date '+%Y-%m-%d %H:%M') 更新" || exit 1
for _ in 1 2 3; do
  if git pull -q --rebase origin "$branch" && git push -q origin "HEAD:$branch"; then
    echo "push しました"
    exit 0
  fi
  # 衝突したまま次へ進まない（作業ツリーを自分のコミットの状態に戻す）
  git rebase --abort 2>/dev/null || true
  sleep "$wait"
done
echo "::error::site/data を push できませんでした（リモートの変更と衝突したか、通信エラー）"
exit 1
