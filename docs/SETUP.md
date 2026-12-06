# 段階7：利用者がやる手作業

リポジトリ `ferrarissound-design/boatrace-predictor` はもう作ってあり、コードは Pull Request #2 に push 済み。以下を上から順にやる。

## 1. Pull Request をマージする（＝ main に push）
時刻指定の自動実行（schedule）は、デフォルトブランチ（main）にあるワークフローしか動かない。Pages へのデプロイも main からしか許されない（初期設定）。

1. リポジトリのページ上部の **Pull requests** タブ → **#2** を開く
2. 下の方の **Ready for review** を押す（下書きを解除）
3. **Merge pull request** → **Confirm merge**

## 2. Pages の公開元を「GitHub Actions」にする
1. リポジトリ上部の **Settings**（歯車）
2. 左メニュー「Code and automation」の **Pages**
3. 「Build and deployment」の **Source** を **GitHub Actions** に変更（保存ボタンはなく、選んだ時点で反映）

※ Pages は公開リポジトリなら無料。非公開リポジトリで使うには GitHub Pro 以上が必要。

## 3. ワークフローに書き込み権限を与える
1. **Settings** → 左メニューの **Actions** → **General**
2. 一番下の「Workflow permissions」で **Read and write permissions** を選ぶ
3. **Save**

## 4. 手動で1回実行して、緑になるのを確認する
1. リポジトリ上部の **Actions** タブ
2. 左の一覧から **daily** を選ぶ
3. 右の **Run workflow** → ブランチが `main` のまま緑の **Run workflow**
4. 1〜3分で一覧に実行が出る。緑のチェックになれば成功。赤なら、開いて赤いステップのログを見る（そのログを貼ってくれれば直す）

成功すると、実行結果のページの「update」の下に公開URL（`https://ferrarissound-design.github.io/boatrace-predictor/`）が出る。

以後は自動で、日本時間 6:05〜23:35 に30分ごと実行される。各回の「next」が次の更新時刻まで待って次の回を起動する（実行どうしでつなぐ）ので、手で押し続ける必要はない。GitHub の時刻指定（schedule）は間引かれることがあるため、つながりが切れた時に再開させる保険としてだけ使っている。

## 5. スマホで開いてホーム画面に追加する
- **iPhone（Safari）**：公開URLを開く → 下の共有ボタン（□に↑）→ **ホーム画面に追加** → **追加**
- **Android（Chrome）**：公開URLを開く → 右上の︙ → **ホーム画面に追加**（または「アプリをインストール」）

## 6. 失敗したときにメールが届くようにする
1. GitHub 右上の自分のアイコン → **Settings**
2. 左メニューの **Notifications**
3. 「System」の **Actions** で **Email** にチェック、**Only notify for failed workflows** をオンにする

## 注意
- Actions タブの daily は、ほぼいつも1件が「実行中（黄色）」になっている。次の更新時刻まで待っている状態で、正常。夜（23:35〜翌6:05）は「待つだけの回」（wait_only）が1回はさまる
- 一覧に「取り消し（灰色）」の実行が混じるのも正常。保険の定期実行や手動実行が、待ちに並んでいる間に次の回と入れ替わったもの。同時に動くのは1回だけ
- 止めたい時：**Actions** → 左の **daily** → 右上の **…** → **Disable workflow**。再開は同じ場所の **Enable workflow** の後に **Run workflow**
- 画面に「最終成功から40分以上経過」が出続ける時は、つながりが切れているかもしれない。**Run workflow** を押せば再開する（押さなくても、次に定期実行が動いた時に再開する）
- 60日間リポジトリに動きがないと、GitHub が schedule を自動で止める。このワークフローは毎日データをコミットするので、通常は止まらない。もし止まったら Actions タブに黄色い案内が出るので、**Enable workflow** を押す
- 予想ページは公開URLを知っていれば誰でも見られる（検索エンジンには載せない設定にしてある）
