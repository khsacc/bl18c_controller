# 室温加圧・ルビー／XRD 自動測定チェックリスト

状態：ユーザー指定の9項目を実装済み。公開は通常のサイトデプロイ時に行う。

## ページ

- サイト内パス：`/apps/exp-scheduler/checklist/rt-compression`
- GitHub Pages の baseUrl：`/bl18c_controller/`
- 導線：Experimental Scheduler → 実験前チェックリスト → 室温加圧（ルビー・XRD）。既存の自動生成サイドバーとトップのページ一覧に表示する。
- ページ本文：[rt-compression.mdx](docs/apps/exp-scheduler/checklist/rt-compression.mdx)

## チェック項目

1. ガス圧の配線をつなぎ、0.1 MPa 程度の初期圧力を手動でかけた
2. 実験の名前とファイル保存先を変更した
3. Ch7 をこの DAC に合わせて変えた
4. Ch8、Ch9 の IN 位置のパルス数が合っていることを確認した
5. X 線の露光条件とファイル名の設定を行った
6. X 線回折の 1D reduction を行う場合、ダイヤの厚みの値を現在の DAC に合わせて変えた
7. Set up sample positions… を行った
8. ルビーのゼロ点波長 λ₀ を入力した
9. XRD測定後のルビー測定ステップに、試料圧力上限を設定した

## 動作

- 各項目は実際にチェック・解除できる HTML のチェックボックスとする。
- チェックリスト上部の「全てのチェックを解除」で、確認ダイアログを挟まず全項目を未チェックに戻す。ページ冒頭の説明文は表示しない。
- 確認文のクリック、Tab でのフォーカス移動、Space での切替に対応する。
- チェック状態は React のコンポーネント内だけで保持し、再読み込み時は未チェックに戻す。保存用の通信やストレージ書込みは行わない。
- ライト／ダーク表示と狭い画面に対応する。
- 加圧テンプレート、項目の追加、装置との連動は今回の対象に含めない。

実装：[Checklist](src/components/Checklist/index.tsx)、[表示スタイル](src/components/Checklist/styles.module.css)。

## 確認方法

- `docs-site/` で `npm run typecheck` と `npm run build` を実行する。
- ブラウザで9項目の表示、チェック・解除、上部ボタンによる全解除、確認文のクリック、キーボード操作、再読み込み後の初期化とページへの導線を確認する。
- ハードウェアを操作する変更はないため、実機測定は行わない。
