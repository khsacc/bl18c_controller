---
sidebar_position: 3
title: XRD測定の設定
---

# XRD測定の設定

## XRD Settings のグループ

Global settings の **XRD Settings** は、次の5つの枠に分けて表示します。

| グループ | 設定項目 |
|---|---|
| **Acquisition** | 露光時間（Exposure） |
| **Data correction** | 画像反転、dark補正、defect補正と補正用ファイル |
| **File saving** | TIFFファイル名のSuffix |
| **Oscillation** | Ch11の揺動の有効・無効、位置A/B、待機時間、速度 |
| **1D reduction** | Instant 1Dの有効・無効、校正、ダイヤ厚み補正、積分範囲、マスク、1Dデータの保存・PDIndexer転送 |

揺動の詳細は揺動を有効にしたとき、1D reductionの詳細は
**Instant 1D reduction (XRD)** を有効にしたときに表示します。

ES起動時・設定読込時にPONIの校正が登録済みで、Instant 1Dの選択が未保存の場合は、
既定でONになります。校正が未登録ならOFFです。保存済みのON/OFFは優先されます。

## ダイヤモンド厚み補正

**1D reduction** 内の **Diamond thickness correction** と **Diamond thickness** は、
[Settings → XRD analysis](../../settings/xrd-analysis.md) と同じ補正設定を編集します。
どちらから変更しても開いている画面に即時反映され、共通の設定として保存されます。
補正を使う場合はチェックをONにして下流側のダイヤモンド厚み（mm）を入力し、
使わない場合はOFFにします。

補正がONの場合、校正時の検出器距離に厚みを加えて1D化します。
実行開始時の補正値を固定し、その実行中に共有設定が変更されても処理済み・処理中の
測定には反映しません。次の実行から新しい値を使います。実際に使った値は
シーケンスJSON・ログブック・条件PDFに記録します。PONIファイルは変更しません。

シーケンスを読み込んでも、現在の共有設定は維持します。保存された補正値がある場合は
**Loaded sequence** に表示されます。その値を共有設定へ反映するには
**Apply sequence diamond correction** を押します。この操作は他のXRDアプリにも反映されます。
古いシーケンスに値がない場合は、現在の共有値をそのまま使います。

## Instant 1D reduction のマスク

Global settings → **XRD Settings** → **Instant 1D reduction (XRD)** を有効にし、
**Mask file** の **Browse…** から除外マスクを選択します。
[XRD 1D reduction](../xrd/1d-reduction.md) で保存した `.npz` と、
IPAnalyzer の `.mas` に対応しています。ファイル欄を空にすると適用を解除します。
選択したパスは ES の設定とシーケンス JSON に保存されます。

マスクは、反転・補正後の TIFF と同じ向き・画像サイズで作成してください。
非ゼロ（True）の画素を積分から除外します。`.mas` は寸法を持たないため画素数で確認します。
**Find spots before 1D integration** と併用でき、検出器マスク・スポットマスクと
合わせて適用します。ファイルマスクで除外した画素はスポット検出の統計にも含めません。
保存する TIFF と画像プレビューは変わらず、1D パターンにのみ反映されます。

Validate 時と実行開始前の再検証で、指定ファイルの読込とサイズを確認します。
実行時にも最初の XRD 撮影前に読み込み、シーケンス内ではそのマスクを保持します。
読込失敗やサイズ不一致はエラーになります。解析用 PC などで再実行するときは、
マスクの保存場所と画像のビニングが一致していることを確認してください。

## シャッターの設定

Manual Control では **Only open shutter during XRD measurements** を個別に設定します。
Tools → X-ray shutter で Auto Control を選択している間は、このチェックにかかわらず XRD 時のみ開き、終了後は IN にします。初期 OUT 位置への復元確認は表示しません。ビームダンプ検出は独立した設定です。
詳しくは [X-ray shutter](../xrd/shutter-control.md) を参照してください。
