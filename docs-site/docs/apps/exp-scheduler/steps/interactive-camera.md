---
sidebar_position: 3
title: Interactive Camera
---

# Interactive Camera

Add steps → Interactive Camera の Operation は、以下の順に表示されます。

## align_to_reference

リファレンス画像に合わせて試料位置を **1 回だけ** 補正し、次のステップへ進みます。追従を 1 周期だけ実行するもので、バックグラウンドの処理は残りません。

| 設定項目 | 内容 |
|---|---|
| Ch3: run autofocus after XY correction | Ch3 のオートフォーカスを有効にします。通常は XY 補正後、ガスケット検出失敗時の復旧では参照位置付近で行います。外すと、このステップでは Ch3 を一度も動かしません |
| Ch4: apply XY correction | Ch4 の位置補正を有効にします |
| Ch5: apply XY correction | Ch5 の位置補正を有効にします |

**Channels to move** で動かす軸を個別に選択します。既定はすべてオンです。
未選択の軸には、再補正やガスケット検出失敗時の復旧でも移動命令を送りません。
選択内容はシーケンスに保存され、編集時にも保持されます。以前のシーケンスは
Ch4・Ch5 とも有効のまま読み込みます。

画像全体の類似度・ガスケットの許容範囲の判定基準は変わりません。未選択軸に
ずれが残る場合は補正を完了できないことがあり、ガスケット方式では許容範囲外のままなら
エラー終了します。すべて外すと、ステージを動かさず画像の測定・判定を行います。
この選択は当該ステップだけに適用され、他のステップやシーケンス終了時の初期位置復帰には影響しません。

Script では、例えば Ch5 だけを動かす場合に次のように指定します。

```python
align_to_reference(autofocus_enabled=False, move_ch4=False, move_ch5=True)
```

その他の条件は Global settings の値を使います。start_following と stop_following の間では使えません。

ガスケット方式では、検出に失敗したときだけ、参照位置付近への退避・再検出・X 線位置への復帰を 1 回試します。成功するとその位置合わせを完了し、後続ステップへ進みます。詳しくは [ガスケット検出失敗時の復旧](../sample-tracking.md#ガスケット検出失敗時の復旧) を参照してください。

## autofocus_ch7

セルの Ch3/Ch4/Ch5 を動かさず、顕微鏡側の **Ch7 だけ**でオートフォーカスします。セル側の焦点位置を保ったままルビーを測定したい場合に使います。スキャン後は最も鮮明な Ch7 位置へ移動し、停止してから次のステップへ進みます。

| 設定項目 | 内容 |
|---|---|
| Half-range (±µm) | 現在位置を中心とした片側の探索範囲。既定 ±30 µm |
| Step (µm) | 探索刻み。既定 5 µm。Ch7 の 0.2 µm/pulse に丸めます |
| Ch7 speed | L / M / H。既定 M |
| Sharpness metric | tenengrad（既定）/ laplacian |
| Average frames | 各位置で平均する新しい画像の枚数（1〜10、既定 1）|
| Peak selection | gaussian（既定）/ highest。Gaussian fit が使えない場合や失敗した場合は最高鮮明度の位置を使います |

顕微鏡モードとカメラ 0 が必要です。追従中は使用できないため、先に `stop_following()` を入れてください。この操作自体はリファレンス画像や XY 較正を必要としません。Ch7 の移動制約とソフトリミットを適用し、停止・異常時はシーケンスを終了します。

Script では次のように指定できます。

```python
autofocus_ch7(range_um=30, step_um=5)
take_spectrum(all_positions=True)
```

**後続のルビー測定では、従来どおり Ch4/Ch5 の画像位置合わせ、登録ルビー位置への移動、測定後の復帰を行います。** Ch3 のルビー差分が 0 なら、測定でも現在の Ch3 焦点位置を保持します。Ch7 のみの合焦は、ルビー測定前の AF 推奨警告を解消しますが、自動加減圧後の XRD 用の位置合わせ・AF 完了とは扱いません。

## start_following

バックグラウンドで試料追従を開始し、すぐに次のステップへ進みます。追従は [stop_following](#stop_following) を実行するまで続き、一定間隔でリファレンス画像と現在の画像を比較して、ずれを Ch4/Ch5 で補正します。

リファレンス画像、補正間隔、オートフォーカスなどの条件は Global settings の値を使います。

:::warning

start_following に対応する stop_following がないと、Validation で警告が出ます。

:::

## stop_following

試料追従を停止します。追従が実施中に stop_following が呼ばれた場合、その追従操作が完全に終わってから次のステップへ進みます。

## follow_sample_position

指定した時間だけ試料追従を行い、終わったら追従を止めて次のステップへ進みます。start_following → wait → stop_following の 3 ステップをまとめたものです。

| 設定項目 | 内容 |
|---|---|
| Duration | 追従する時間（`min` / `s`） |

追従の条件は Global settings の値を使います。

## save_snapshot

カメラの新しいフレームを 1 枚取得し、実行フォルダの `photo/` に `snapshot_YYYYMMDD_HHMMSS_mmm.png` として保存します。

## save_reference_image

その時点のカメラ画像をリファレンス画像として保存します。シーケンスの途中で新しいリファレンス画像が必要になった場合に使いますが、滅多に使わないと踏んでいます。

| 設定項目 | 内容 |
|---|---|
| Save path | 保存先。**Use Global Settings** をチェックしたままなら既定の場所（`__localdata/reference_frame.png`）に保存します |
| Camera index | 使用するカメラの番号（通常は 0） |
