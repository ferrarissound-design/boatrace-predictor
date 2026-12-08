# boatrace-predictor 作業ルール（Claude Code が毎回読む）

このリポジトリの仕様書は `docs/SPEC.md`。作業の前に必ず全文を読み、その段階・ルールに従うこと。

@docs/SPEC.md

## 毎回守ること（SPECの要点）
- 段階ごとに区切り、終わりに報告する。報告では「コードを書いた」「ローカルで動作確認した」「GitHub上で動作確認した」を区別する。
- データ源のURL・形式は推測で決め打ちしない。実物を取得して確かめ、根拠を書く。
- 利用規約と robots.txt を守る。キャッシュ必須、連続アクセスは1〜2秒以上あける、User-Agent にリポジトリURLを入れる。
- ログイン情報・投票（舟券購入）機能は扱わない。AIのAPIは使わない。
- 生データ（LZH）はコミットしない。
- 「完了の定義」を満たすまで「完成」と言わない。

## 進捗（段階が終わるたびに更新する）
- [x] 段階1：データ源の調査（docs/DATA_SOURCES.md）
- [x] 段階2：過去データの取り込み（docs/VALIDATION.md）
- [x] 段階3：予想モデル（docs/VALIDATION.md）
- [x] 段階4：GitHub Actions による当日予想・結果記録（2026-12-08 GitHub上で確認：朝予想・30分ごとの直前更新・翌朝6:06の結果記録が github-actions[bot] で自動実行。Pages公開の一時失敗への対策は main に入った後に要確認）
- [ ] 段階5：画面（GitHub Pages・PWA）（コード・ローカル確認済み。GitHub上はデプロイ成功まで確認。公開URLの表示はこの環境から開けないため利用者の確認待ち）
- [x] 段階7：手作業リスト（docs/SETUP.md）

## 決定事項・仮定のメモ
（段階ごとに、選んだこと・仮定したこと・確認待ちのことをここに追記する）
- 取得は curl で行う（mbrace の Akamai が Python requests を 403 にするため）。UA は正直なもの
- 加工データは Parquet（work/、コミットしない）。学習用データはどこにも置かず、model.json と racer_st.json だけをコミット。再学習はローカル／Claude Code で行う
- グレードは過去分は節タイトルから推定、当日分は払戻金一覧ページの CSS クラスから取る
- 風向はアイコンのクラスと方位の対応が未確認のため使わない（風速・波高のみ）
- モデルは pre（朝・枠番＝コース）と live（直前情報あり）の2本。検証：学習〜2025-12-04、検証 2025-12-05〜2026-12-04
- 公開リポジトリのまま運用する（noindex）。非公開は Pages に有料プランが要り、Actions の無料枠も超えるため（2026-12-06 決定）
- 2026-12-06 見直し（SPEC.md の追補を参照）
  - 朝予想と直前予想を別々に保存。締切後に取った情報は使わない。成績は朝・直前・1号艇を分けて集計
  - 直前モデルの検証は「進入=枠番で代用」を正式、「本番進入」は参考値。展示時点の情報での検証は直前情報ページの標本で行う（全件取得はサイトの負荷になるので標本だけ。scripts/exhibition_sample.py）
  - train.py は既定で検証のみ。model.json の置き換えは --save-model を付けた時だけ
  - today.json の status（ok / waiting / fetch_error / parse_error / no_races）、attempted_at / fetched_at
  - 選手交代は出走表ページ（racelist）で取り直し、取れなければ予想保留
  - テストは `python -m pytest -q tests`（requirements-dev.txt）

- 2026-12-06 Actions の起動方法を変更（daily.yml）
  - GitHub の schedule が間引かれ、予定22回のうち2回しか動かなかったため、各回の next ジョブが次の更新時刻（JST 6:05〜23:35 の毎時5分・35分。boatrace/chain.py）まで待って workflow_dispatch で次の回を起動する。夜は wait_only の回を1回はさむ。schedule は再開用の保険として残す
  - checkout は起動時点のコミットではなく最新の main から始める（再実行や待ちに並んだ回が古い today.json から始まり、push で必ず衝突していた）
  - push は scripts/commit_data.sh。失敗したら rebase を取り消して失敗扱いにし、デプロイしない（以前は失敗しても成功扱いで、衝突マーカー入りの today.json を公開しうる流れだった）
- 節タイトルは「ボートレース」で始まる行だけを見出しとして除く（タイトル自体に「ボートレース」が入ることがある）。レースの行まで来たら探すのをやめる
- 2026-12-08 Pages 公開の一時失敗に対策（daily.yml）
  - 12/7〜8 に deploy-pages が「No artifacts named github-pages-1」で5回失敗（アップロード完了の0.4秒後に一覧を見て0件）。データの push は済んでいて、公開だけが次の回まで遅れていた
  - 成果物が一覧に出るまで最長60秒待ってから公開し、それでも失敗したら30秒後に1回だけやり直す
- 直前予想が出るのは締切の約20分前以降に実行が当たったレースだけ（12/8 実測：締切済み99レース中52、締切の0〜26分前）。30分おきでは約半分しか拾えない。頻度を上げるかは利用者と相談中
- 朝の3連単の比較実験は `python -m boatrace.compare_places`。手順は docs/VALIDATION.md 末尾。本番用は Train places で全期間を学習。係数が入った後の新規予想に自動適用する。
