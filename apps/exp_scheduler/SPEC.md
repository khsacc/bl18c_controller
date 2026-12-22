# Experimental Scheduler  設計仕様

このドキュメントは `apps/exp_scheduler/` の実装仕様を定義する。
実装作業を開始する前に必ずこのファイル全体を読むこと。



---

## 概要

ステージ・PACE5000・LakeShore335・Rad-icon 2022 の操作を
タイムライン形式で登録・実行する実験シーケンスシステム。

ユーザーは以下2モードで入力できる：
- **Mode 1（UI）**：ダイアログでステップをひとつずつ追加
- **Mode 2（DSL）**：独自スクリプト言語でシーケンスを記述

将来的に Mode 2 のコードをローカル LLM に自然言語から生成させる機能を追加する（現時点では UI スタブのみ）。

---

## ディレクトリ構成

```
apps/exp_scheduler/
├── SPEC.md                  ← このファイル
├── __init__.py
├── device_context.py        # 全バックエンドをまとめる DeviceContext dataclass
├── actions.py               # Action サブクラス群（操作の型定義）
├── device_registry.py       # 操作名 → Action コンストラクタのマッピング
├── sequence.py              # Sequence（Action リスト）＋ JSON シリアライズ
├── runner.py                # QThread ベースの実行エンジン
├── dsl/
│   ├── __init__.py
│   ├── parser.py            # DSL テキスト → Sequence（Python ast 使用）
│   ├── validator.py         # AST ホワイトリスト検証
│   └── api.py               # DSL から呼べる実験操作関数群
└── ui/
    ├── __init__.py
    ├── scheduler_window.py  # メインウィンドウ（2 モード切替タブ）
    ├── timeline_widget.py   # ステップ一覧 UI（ドラッグ並び替え対応）
    ├── step_editor.py       # ステップ追加/編集ダイアログ
    ├── dsl_editor.py        # テキストエディタ＋バリデーションボタン
    └── llm_panel.py         # （将来）LLM プロンプトパネル（スタブ）
```

**既存ファイルへの変更（最小限）：**
- `main.py`：`open_exp_scheduler()` メソッドと「Experimental Scheduler」ボタンを追加するのみ

---

## 装置と操作の一覧

操作は **primitive（単一装置・単一動作）** と **compound（複数ステップを順序制御する高レベル操作）** に分かれる。

### Stage（PM16CController / PM16CControllerSim）— Primitive

`ch` は 1〜11 の整数（チャンネル割り当ては CLAUDE.md 参照）。

| 操作名 | DSL シグネチャ | 完了条件 |
|--------|--------------|----------|
| `move_absolute` | `move_absolute(ch=4, position=1000)` | `get_is_moving()` が False |
| `move_relative` | `move_relative(ch=4, delta=-500)` | 同上 |
| `set_speed` | `set_speed(ch=4, speed="M")` | 即時 |
| `normal_stop` | `normal_stop()` | 即時（減速停止・ASSTP） |
| `emergency_stop` | `emergency_stop()` | 即時（緊急停止・AESTP） |

`position` / `delta` の単位はパルス（物理単位への変換は CLAUDE.md の PULSE_SCALE を参照）。
`speed` は `"H"` / `"M"` / `"L"` のいずれか。

### Stage — Compound（ショートカット操作）

既存の `stage_controller.py` のショートカットに相当する複合操作。
Global Limits の下の **Positions** で Ch8 In / Ch8 OUT / Ch9 OUT / Ch9 IN の
目標パルス数を共通設定する。初回値は
`apps/stage_fpd_scope/__localdata/stage_settings.json` の最後に保存された値から読み、
以後の変更はスケジューラー設定と保存したシーケンスに保持する。
個別ステップで位置を明示した場合はその値を優先する。

| 操作名 | DSL シグネチャ | 動作 |
|--------|--------------|------|
| `microscope_out_and_fpd_in` | 下記参照 | Ch8→OUT, 完了後 Ch9→IN（XRD 測定モード） |
| `fpd_out_and_microscope_in` | 下記参照 | Ch9→OUT, 完了後 Ch8→IN（顕微鏡観察モード） |

```python
# パラメータなし → global Positions の値を使う
microscope_out_and_fpd_in()
fpd_out_and_microscope_in()

# 個別パラメータ上書き（指定しないものは global Positions から）
microscope_out_and_fpd_in(speed="M")

# 全パラメータ明示
microscope_out_and_fpd_in(fpd_in_pos=1779, microscope_out_pos=0, speed="H")
fpd_out_and_microscope_in(fpd_out_pos=-40000, microscope_in_pos=281092, speed="H")
```

Runner は各 compound action を `to_steps(stage_settings)` で展開し、
primitive StageAction のリストとして逐次実行する。
Ch8/Ch9 の移動順序は制約を自然に満たす順（CLAUDE.md の MOVE_CONSTRAINTS 参照）。

### PACE5000（Pace5000Backend）

| 操作名 | DSL シグネチャ | 完了条件 |
|--------|--------------|----------|
| `set_pressure` | `set_pressure(pressure=2.0, unit="MPa", rate=0.2, rate_unit="MPa/min")` | `abs(get_pressure() - target) < tol` で監視 |
| `wait_pressure` | `wait_pressure(tol=0.01, unit="MPa")` | 同上（明示的な待機ステップ） |
| `set_control_mode` | `set_control_mode(enabled=True)` | 即時 |

`unit` は `"MPa"` / `"Bar"` のいずれか（デフォルト `"MPa"`）。
`rate_unit` は `"MPa/min"` / `"Bar/min"` のいずれか。
※ PACE5000バックエンドは GPa をサポートしない（`initialize_device()` が `:UNIT:PRES MPA` で初期化）。

### LakeShore 335（LakeShore335Backend）

ES 起動時に backend が存在し、`is_connected` が真の場合だけ、Visual の
Add/Edit Step の LakeShore カテゴリを有効にする（ループ内も同じ）。
未接続で保存済みの LakeShore ステップを開いた場合は、内容を表示するが操作欄と
OK を無効にする。他の装置への変更、ステップの削除、DSL/JSON の読込は可能。
Global settings の Logging > LakeShore 335、XRD/Ruby の Tset・TB suffix、
Pressure Calculation の温度源 LakeShore 335 Ch B と Max. reading age も無効にする。
Manual value による温度補正は利用できる。無効化しても保存済みの選択・数値は保持し、
温度源を自動変更しない。起動後の接続・切断は UI に反映せず、変更時は ES を開き直す。
Validate と Run 直前の接続チェックは従来どおり現在の backend 状態を検証する。

| 操作名 | DSL シグネチャ | 完了条件 |
|--------|--------------|----------|
| `set_temperature` | `set_temperature(value=300, unit="K", ramp_rate=5.0)` | ramp rate を発行して最大5秒間装置の読戻しを照合し、setpoint を発行する。setpoint の読戻し照合は行わない（温度到達待機は別ステップ） |
| `wait_temperature` | `wait_temperature(tol=1.0, unit="K", channel="B")` | 直前の `set_temperature` の指令値（なければ backend の現在の setpoint）を目標とし、選択した `T_A` / `T_B` の測定値が目標 ± tol に入り、かつ backend の実効 setpoint（`eff_setpoint_k`）が目標に一致（ランプ完了）したら進む。既定は `T_B`。待機中に backend の最終目標値が変わればエラー |
| `set_and_wait_temperature` | `set_and_wait_temperature(value=300, unit="K", ramp_rate=5.0, tol=1.0, channel="B")` | 一つのステップで `set_temperature` のランプ速度確認・setpoint 設定に続けて `wait_temperature` の到達判定を行う。停止・異常時の扱いも両ステップと同じ |
| `set_heater` | `set_heater(range_index=2)` | 即時 |
| `all_heaters_off` | `all_heaters_off()` | 即時 |

`unit` は現在 `"K"` のみ。
`range_index`：0=Off / 1=Low / 2=Medium / 3=High。

### Rad-icon 2022（RadiconBackend）

| 操作名 | DSL シグネチャ | 完了条件 |
|--------|--------------|----------|
| `take_xrd` | `take_xrd(exposure_ms=1000, save=True, prefix=None)` | 共通の `capture_triggered()` 返却後、oscillate=True の場合は Ch11 が θ=0° に戻り停止してから完了 |
| `take_dark` | `take_dark(exposure_ms=1000)` | 共通の `capture_triggered()` 返却（ブロッキング） |

`capture_triggered()` が設定露光時間より早くフレームを返した場合、バックエンドは
`EarlyFrameError` を送出し、そのフレームを破棄する。`take_xrd` と `take_dark` は
最大2回再試行する（合計3回）。3回とも早期終了した場合はステップをエラーで終了し、
短時間で返った画像を保存しない。`take_xrd` の開始・終了時刻は成功した試行のものを
記録する。Ch11 オシレーション中の再試行では、撮影が終わるまで往復を継続し、
最後に既存の停止・原点復帰処理を行う。

#### `take_xrd` のオシレーションオプション

```python
take_xrd(
    exposure_ms=1000,
    save=True,
    prefix=None,             # 旧形式互換。指定しても無視する
    oscillate=False,          # True にすると Ch11 を往復させながら露光
    osc_pos_a_deg=-5.0,       # 往復の端点 A（度）
    osc_pos_b_deg=20.0,       # 往復の端点 B（度）
    osc_dwell_ms=0,           # 各端点での待機時間（ms、0=待機なし）
    osc_speed="M",            # "H" / "M" / "L"
)
```

`oscillate=True` のとき、`SequenceRunner` は以下の手順で `take_xrd` ステップを実行する：
1. A/B を Ch11 のパルス位置へ丸め、異なる端点・非負のドウェル・有効な速度を検証する。
   Ch8/Ch11 の移動制約も両端点について確認し、いずれかが不正なら露光を開始しない
2. Ch11 を A→B→A→… と往復させるバックグラウンドスレッドを起動
3. `RadiconBackend.capture_triggered()` でブロッキング露光
4. 露光完了後にスレッドへ停止シグナルを送り join
5. `normal_stop()`（ASSTP）で進行中の Ch11 移動を停止
6. Ch11 を θ=0° へ絶対値移動し、停止を待機
7. ステップ完了

XRD Settings 内は見出し付きの5つの枠に分ける：**Acquisition**（露光時間）、
**Data correction**（画像反転・dark/defect補正）、**File saving**（TIFF名のsuffix）、
**Oscillation**（Ch11揺動）、**1D reduction**（積分・マスク・1D保存・PDIndexer転送）。
揺動と1D reductionの詳細設定は、それぞれの有効化チェックに応じて表示する。

パラメータは `GlobalXrdSettings`（XRD Settings パネル）でグローバルデフォルトを設定でき、  
`TakeXrdAction` の per-step フィールドで上書き可能（`None` = グローバル設定を継承）。
保存ファイルの prefix は実行開始時の Run name + `_XRD` に固定する。
XRD Settings / ステップ別の独自 prefix 入力欄は廃止する。旧JSONの prefix と
旧DSLの `prefix=` は読み込み互換性のため受け付けるが実行時は無視し、
新しいJSON・DSLには出力しない。
prefix の後に付ける suffix は XRD Settings の Suffix チェックボックスで複数選択でき
（`GlobalXrdSettings.filename_suffixes`、ステップ単位の上書きはなし）、選択肢は
`Pgas` / `Tset` / `TB` / `YYYY-MM-DD-HH-MM-SS` / `HH-MM-SS` / `index` で、
この順に連結される。Pgas は実測値を小数第2位（例: `Pgas_0.80MPa`）、Tset は
設定値を小数第2位（例: `Tset_200.00K`）、TB は実測値を小数第2位
（例: `TB_200.30K`）まで末尾のゼロも保持する。`index` は保存先にある
`<prefix>_*.tif` の数 + 1 を固定長4桁
（`0001`）で付ける。ファイル名は `<Run name>_XRD[_<suffix>...]_<binning>.tif`
（binning は `1x1` / `2x2`、常に付与）で、同名ファイルがあれば `_2`, `_3`… を付ける。
既定の suffix は `YYYY-MM-DD-HH-MM-SS` のみ。
XRD Settings の dark / defect ファイルが未設定の場合は、起動時に
`apps/Rad_icon_2022/__localdata/radicon_ui_prefs.json` の
`dark_file_path` / `defect_file_path` を初期値として表示する。
暗画像補正の有効・無効、画像反転、欠陥補正の有効・無効と方式（median / -1）、
カーネルサイズも同様に読み込む。スケジューラーで明示保存済みの項目はその値を優先する。
自動取得した値を変更しない限りスケジューラー側には固定せず、次回起動時に
Rad-icon の保存値を読み直す。
露光は Rad-icon UI と同じバックエンドメソッドを使う。補正順序・defect マスクの
反転・共通 TIFF ヘッダーと保存時の装置メタデータ取得は
`apps/Rad_icon_2022/image_utils.py` に集約する。スケジューラーの TIFF にも
Ch3/4/5/7/9 位置、利用可能な PACE5000 圧力と LakeShore335 温度を記録する。
Ch11 の制御、保存先・ファイル名、XRD master CSV はスケジューラーが管理する。
`take_dark` は既存の DSL・保存済みシーケンスとの互換性のため実行経路を残し、
Visual エディターの新規ステップ候補には表示しない。

### カメラ — Compound

#### Gasket detection tracking

The Sample Positions panel defaults to **Gasket detection** when no tracking
method is saved, with **Image similarity** available as an alternative. Both
are supported methods, without Beta/current labels; saved selections are restored.
The selected method is used for both sample following and XRD image alignment
before ruby acquisition. **Gasket tolerance (µm)** and **Average frames** are
shown only while gasket detection is selected. For gasket detection, open **Set
up sample positions…**, which proceeds in order: (1) capture the XRD reference
photo (or keep the saved one), (2) use **Mark gasket outline** to mark the
rim and choose either the detected gasket centre as the sample position or a
point manually on the reference photo, then (3) record ruby positions. The
manual choice reveals a **Place sample centre** button and requires a click on
the photo before saving. Neither
gasket mode has a Confirm button or requires moving the sample onto the beam
during setup. The saved reference capture position and registered X-ray beam
determine the ruby offset origin. Older manual setups need a new reference
capture because their saved XRD position may be from a later confirmation;
older centre setups can use their saved capture position. These steps,
and the Mark button, are not shown for image similarity.
**Import from Interactive Camera**, beside **Set up sample positions…**, takes
over the setup saved by Interactive Camera's Sample Tracking (Gasket
Detection) tab (`apps/interactive_camera/gasket_setup.py`): reference photo,
gasket outline, sample point and mode, capture position and ruby positions
(gasket-centre offsets), with its gasket tolerance, average frames and scaling
settings, and selects Gasket detection. It asks for confirmation, refuses
during a run, and refuses a setup without a readable photo, an outline whose
digest matches it, or a sample position, or with any invalid saved value
(`gasket_setup.sample_positions_result()` validates everything before the
scheduler changes anything, so an import is never partial). The result is applied through the
same path as closing the Sample Positions dialog; the scheduler keeps its own
copy, so later changes in either app do not affect the other. In step 2, drag an approximate
axis-aligned ellipse around the *outer rim* of the aperture. After drawing,
drag the four cyan handles to adjust its horizontal or vertical radius, or
enter the radii in pixels. Drag inside the ellipse to move it without changing
its radii or the marked sample centre. The centre stays fixed during resizing;
dragging outside the ellipse redraws it. The dialog checks
that the rim can be detected in the reference before saving the mark. A new
reference clears the mark; a SHA-256 digest prevents reuse with changed image
bytes. Per-step reference overrides must point to the annotated global image.

The shared, Qt-independent detector is
`apps/interactive_camera/gasket_tracking.py`. Reference validation, the beam
target, frame averaging and the correction cycle are in
`apps/interactive_camera/gasket_follow.py`, used by both the runner and
Interactive Camera's **Sample Tracking (Gasket Detection)** tab; the Sample
Positions and Mark gasket outline dialogs and the diagnostic overlay
(`gasket_overlay.py`) are shared the same way. The detector tracks annular image gradients, so the interior
may be brighter or darker than the surrounding sample. It rejects weak,
incomplete, or geometrically inconsistent rims.
**Allow uniform ellipse scaling** in Sample Positions permits a bounded
common radius change of ±20% while preserving the marked aspect ratio. It is
off by default for saved sequences without this setting. The detected centre
still drives alignment; the detected radii are shown in the diagnostic overlay.

Validation warns when a sequence combines ruby-guided compression with sample
following in this method while uniform scaling is off, because a substantial
change in aperture diameter may cause following to fail.

During gasket sample following, Scheduler Monitor scans live frames in a worker
thread and draws the cyan
reference and detected green ellipse on the exact frame that was analysed,
with centre offset, score, rim coverage, residual, or a failure reason. The
monitor does not run the detector outside following or during Ch3 autofocus;
in-flight results from those transitions are discarded. The live camera image
continues without the gasket overlay. This overlay is diagnostic and never
issues stage commands. Runner measurements for ruby and one-shot alignment
remain available independently of the monitor preview.
The Microscope panel's **Activate gasket detection** button is enabled while
idle when a valid gasket reference and marked ellipse are configured and a
camera frame is available. Pressing it turns on live detection: copies of the
current raw frame are analysed in a worker thread (at most every 0.5 s) and
each analysed frame is shown with the reference and detected outlines, or a
failure label. The button then reads **Terminate gasket detection**; pressing
it returns to the plain live image. Detection also ends when a sequence starts
(the button is disabled throughout execution), when the gasket settings
change, or when the live image is switched off. It never moves the stage.

The runner uses the same detector for motion. **Average frames** in
Sample Positions selects 1–10 fresh camera frames (default 5). For each gasket
position measurement, it detects each frame individually and averages the
coherent centres and scores. A strict majority of detections must agree within
a detector-coherence radius equivalent to 12 px of their median; this threshold
does not use the operator's gasket tolerance. A failed or
inconsistent batch
prevents a normal measurement-based XY correction or successful verification
(following may instead try the recovery excursion described below); the log records the
averaged offset and spread in both px and µm, score, and number of coherent frames.
The conversion is `diag(PULSE_SCALE[4], PULSE_SCALE[5]) @ matrix_inv @ [dx, dy]`;
the Euclidean length of that Ch4/Ch5 µm vector is compared with the user-entered
tolerance. Pixel and physical lengths can differ by direction, so a single
global µm/px factor is not used for alignment. Old saved px tolerances are
converted using the smallest singular value of the calibrated transform;
this keeps the migrated threshold conservative. The scalar detector-fit
residual has no direction; its extra µm display uses an approximate RMS
scale and is marked `~`. The Scheduler Monitor preview also shows the
calibrated offset. If calibration cannot be read, the old px value remains
in saved settings; reload it after restoring calibration to convert it.
The same batch
measurement is used for following corrections and final acceptance, one-shot
alignment, and ruby alignment. **Gasket tolerance** is the maximum residual
accepted after a correction attempt, not the threshold for starting movement.
The first averaged mismatch in each following cycle is converted to Ch4/Ch5
pulses and corrected whenever at least one whole pulse is available, even if
it is already within tolerance. Detector offsets retain fractional pixels
through averaging and calibration; only the motor command is truncated to
whole pulses (Ch4: 2 µm/pulse, Ch5: 0.11 µm/pulse). Subsequent measurements stop the correction
retries once the residual is within tolerance. If autofocus moves the measured
centre outside tolerance, one additional bounded XY correction cycle runs
without repeating autofocus before the sequence fails. The existing per-step
and total movement limits still apply.
For following, its final `stop_following` alignment, one-shot
`align_to_reference` and alignment before ruby acquisition, a failed detection
batch triggers one recovery excursion per attempt before failing the sequence. It assumes the sample is close to the beam, requests
`matrix_inv @ (reference_centre - target_centre)` to bring the rim back near its
reference location, optionally focuses there, and reacquires using the same
fresh-frame averaging and evidence thresholds. It then requests
`matrix_inv @ (target_centre - detected_centre)` to return the measured sample
to the beam. The entire recovery holds `_limited_stage_motion_lock` against competing
Ch3/Ch4/Ch5 moves, while stop requests remain lock-free. Both legs retain all
movement limits; Ch4/Ch5 readbacks must
confirm the applied movement. The actual outbound displacement predicts the
search centre even if the request was clamped. The beam/microscope are
revalidated before the excursion, during reacquisition, before the return and
after it. Success uses the inferred residual after the confirmed return move,
with the normal gasket tolerance, and logs it as inferred rather than image
verified. It does not autofocus or require another rim detection at the beam.
A second detection failure stops at the excursion position; there is no blind
return. Stops, motion/communication/beam errors, readback mismatches and a
return residual over tolerance retain their error/stop behaviour and cannot
start a second recovery. Normal successful detection and correction paths
remain unchanged. Ruby alignment uses the shared `recover_at_reference` only
after detection failure, preserving the current Ch3 without extra autofocus.
Its inferred return residual feeds the gasket-centre ruby-offset origin just
like a directly measured residual. Ruby alignment uses the
same annotated image, detector, and tolerance before moving to a recorded ruby
offset. Sample Positions validates the gasket mark, X-ray beam and camera
calibration before calculating ruby offsets. The current beta assumes
the same camera resolution and a roughly axis-aligned aperture, with up to
60 px of translation around each expected centre. Verify the live overlay and
the resulting stage motion on the real sample before relying on unattended
following.

##### Sample centre on the X-ray beam

The beta target is the X-ray beam, not the reference location. In
**Mark gasket outline**, choose manual sample positioning, press
**Place sample centre** and click the sample; manual sample selection requires
both the rim and this point (`GlobalFollowSettings.gasket_sample_point`,
reference-image pixels). The
runner stores the sample offset `d = sample − detected reference rim centre`
and aims the live rim centre at `T = beam − d`, so the sample point lands on
the beam. A rim deformed under pressure moves little relative to its centre;
mark again if the aperture changes markedly. Rotation is not modelled. Centre
mode stores the detected reference rim centre as the sample point, giving a
zero sample offset.

The beam pixel is read from `apps/interactive_camera/__localdata/xray_beam.json`
through `apps/interactive_camera/xray_beam.py`, the only copy shared by
Interactive Camera, the runner, Sample Positions and Scheduler Monitor. The
file stores the frame size and Ch6/Ch7/Ch8 pulses at registration. All beam
validity checks (IC and Sample Positions manual moves, gasket tracking and the
runner) compare only live Ch6/Ch8 with the registered values; Ch7 may differ
and is not queried for validity. The shared channel selection is
`gasket_units.XRAY_BEAM_CHANNELS` (`GASKET_BEAM_CHANNELS` is its alias). The runner re-reads the file and Ch6/Ch8
before every averaged measurement (`_gasket_target()`): a re-registered beam
takes effect immediately, and a moved Ch6/Ch8 fails with
`runtime.xray_beam_invalid` before any XY correction.
Preflight checks that the sample point exists and the beam matches the
reference image size (Ch6/Ch8 are checked only at run time). Detection
searches around `T` first, then the last detected centre, then the reference
location (`detect_gasket_hole_near`).

Ruby Ch4/Ch5 offsets for gasket detection are relative to the stage position
that puts the *gasket centre* on the beam (`ruby_offset_origin =
"gasket_centre"`); Ch3 stays relative to the XRD Ch3. Re-marking the sample
therefore keeps ruby positions valid. Sample Positions computes this origin from
the reference capture stage position and the registered beam; before a ruby move the runner computes
it from the final alignment residual and `matrix_inv`. Similarity tracking keeps
XRD-position offsets (`"xrd_position"`). Runner and preflight reject ruby
positions recorded for the other method; recording a ruby with the other
method replaces them. The static stage-limit prediction still applies offsets
from the departure position, so actual targets can differ by the sample offset;
the runner checks every target before the first ruby move.

USB カメラ（OpenCV `VideoCapture`）を使うサンプル追従操作。
キャリブレーションデータは `apps/interactive_camera/calibration.json` から読む。
`interactive_camera.py` の `_follow_task` をほぼそのまま移植する。

追従の初回試行は `start_following` の直後に開始し、以後の試行間に設定間隔を置く。
`stop_following` と固定時間追従の終了は、初回試行の最終画像で類似度が閾値を
満たしたことと、進行中の試行の完了を確認してから次のステップへ進む。
ガスケット方式で試行間の待機中に停止を要求した場合は、最後に
`align_to_reference` と同じ XY 補正・必要に応じたオートフォーカス・
新しい画像による許容範囲判定を行ってから次のステップへ進む。
最終位置合わせに失敗した場合はシーケンスをエラー終了する。
追従の各試行は Interactive Camera と同じく、Ch3 オートフォーカス、
新しいカメラフレームによる XY 補正、最大3回の類似度確認と再補正、
Ch3 オートフォーカス、最終画像による類似度確認の順に行う。最終類似度が
閾値未満、またはオートフォーカスが失敗した場合はステージを減速停止し、
シーケンスをエラー終了する。各 XY 移動は１回当たりの補正量と、
シーケンス開始位置からの Global Limits の両方に収めてから送信する。
停止待ちがタイムアウトした場合は
シーケンスを失敗として中断する。

**排他制約：** ランチャーが USB カメラ 0 の撮像セッションを所有する。
Interactive Camera、ES、Run Monitor は同じ未加工フレームを参照し、
シーケンス中の Interactive Camera はライブ映像のみ表示する。
ステージ移動を伴う操作は開始前に停止し、実行中は使用できない。

#### Ch7-only autofocus

Visual > Interactive Camera の `autofocus_ch7` はセルの Ch3/4/5 を動かさず、
顕微鏡 Ch7 だけで同期オートフォーカスを行う。`AutofocusCh7Action` の設定は
`range_um=30.0`（片側 ±µm）、`step_um=5.0`、`speed="M"`、
`method="tenengrad"`、`n_frames=1`、`peak_method="gaussian"`。
JSON と DSL `autofocus_ch7(...)` はすべてのフィールドを保持する。
範囲と刻みは Ch7 の 0.2 µm/pulse に丸め、ゼロパルスや全幅より大きい刻みは拒否する。
顕微鏡モード・カメラ0・ステージを必要とし、リファレンス画像と XY 較正は不要。
追従中の呼出しは事前検証と実行時の両方で拒否する。

Runner はシーケンスの motion lease と共有カメラを使い、スキャン両端の
PM16C 範囲・soft limit・移動制約を移動開始前に確認する。共有 `AutoFocus`
を channel=7、release_on_complete=False で実行し、移動後の新しい未加工画像を使う。
worker の完了を待ってから次へ進む。停止・カメラ／移動エラー時は通常の
シーケンス停止・停止確認・LOC／lease 解放処理を使い、自動復帰は行わない。
Ch3/4/5 の Global Limits はこの Ch7 スキャンには適用しない。

この操作は通常ルビー測定の AF 推奨警告を解消するが、自動加減圧後の XRD
準備完了とは扱わない。圧力・温度設定やセル／回転ステージ移動で準備状態を解除する。
後続 `take_spectrum` の XY 画像位置合わせ・ルビー差分移動・復帰は従来どおり。
Ch3 を保持するにはルビー位置の Ch3 差分を0にする。

#### リファレンス画像の設計

リファレンス画像は **ファイルパスで統一** して扱う。

```python
# ── シーケンス中にリファレンスを取得する場合 ──────────────────
save_reference_image()                      # → __localdata/reference_frame.png に保存
save_reference_image(path="C:/data/ref.png")  # → 指定パスに保存

follow_sample_position(duration=60, unit="min")
# reference_path 省略時は __localdata/reference_frame.png を読む

# ── 事前に撮っておいたリファレンスを使う場合 ──────────────────
follow_sample_position(
    duration=60, unit="min",
    reference_path="C:/data/ref_before_compression.png"
)
```

事前撮影は Global Settings の **Sample Positions > Set up sample positions…**
内で行う。ダイアログの **Take a reference image here** は
カメラ画像と停止中の Ch3/4/5 位置を同時に記録し、追従とルビー位置合わせに共通の
参照画像パスを更新する。interactive_camera が開いている場合はフレームを借用し、
閉じている場合はダイアログがカメラを開く。
保存ダイアログの既定名は `xrd_reference_YYYY-MM-DD_HH-MM-SS.png` とし、
同名ファイルが存在するときは `_2`、`_3`…を付けて既存画像を上書きしない。
**Set up sample positions…** に現在の参照画像名とプレビューを表示する。
Global Settings 表面の **Reference Image** パネルと画像ファイルの手動読み込みは置かない。
保存済みの参照画像パスは従来どおり読み込み、必要に応じてセットアップ画面で
現在位置を画像と照合して再登録できる。
シーケンス中の `save_reference_image()` は実行時に新しい参照画像が必要な場合の
別操作として残す。

| 操作名 | DSL シグネチャ | 完了条件 |
|--------|--------------|----------|
| `save_reference_image` | `save_reference_image(path=None, camera_index=0)` | 即時（フレーム取得・保存） |
| `start_following` | 下記参照 | 即時（バックグラウンドで追従開始） |
| `stop_following` | `stop_following()` | 追従スレッド停止を待機して完了 |
| `follow_sample_position` | 下記参照 | `duration_s` 経過後に内部で追従停止（`start_following` + `wait` + `stop_following` の糖衣） |
| `align_to_reference` | 下記参照 | 追従補正を1サイクル（XY 補正＋リトライ → 任意で Ch3 オートフォーカス）同期実行して完了。スレッドは残らない |

```python
# ── バックグラウンド追従（イベント駆動型：開始・停止を明示）──────────
start_following(
    reference_path=None,             # 省略時 → __localdata/reference_frame.png
    interval=5,                      # 補正試行間隔
    interval_unit="min",             # "s" / "min"
    similarity_threshold=0.95,       # 省略時 → scheduler_presets.json
    max_correction_per_step_um=500,  # 1ステップあたりの補正上限（µm単位）。省略時 → scheduler_presets.json
    camera_index=0,
    autofocus_enabled=False,         # True にすると各補正サイクル後に Ch3 オートフォーカスを実行
    autofocus_range_um=20.0,         # ±n µm（片側の範囲）でスキャン
    autofocus_steps=10,              # スキャン点数（2 以上）
)
# ↑ 呼んだ直後に次のステップへ進む。追従はバックグラウンドで継続する。
# 後から stop_following() を呼ぶまで追従し続ける。

stop_following()
# ↑ 追従スレッドに停止信号を送り、完全に終了するまでブロックしてから次へ。

# ── 固定時間追従（シンプルな場合）────────────────────────────────
follow_sample_position(
    duration=60,
    unit="min",
    reference_path=None,
    interval=5,
    interval_unit="min",
    similarity_threshold=0.95,
    max_correction_per_step_um=500,
    camera_index=0,
    autofocus_enabled=False,
    autofocus_range_um=20.0,
    autofocus_steps=10,
)
# ↑ start_following() → wait(duration=...) → stop_following() と等価。ブロッキング。

# ── 1回だけ reference image に合わせる ─────────────────────────────
align_to_reference(
    reference_path=None,
    similarity_threshold=0.95,
    max_correction_per_step_um=500,
    camera_index=0,
    autofocus_enabled=True,
    autofocus_range_um=20.0,
    autofocus_steps=10,
    move_ch4=True,                   # False の軸には移動命令を送らない
    move_ch5=True,
)
# ↑ 追従ループ1周分の補正を即座に実行して次へ（interval 待ちなし）。ブロッキング。
# start_following() ～ stop_following() の間では使用不可（バリデータでエラー）。
```

Visual の **Align to reference > Channels to move** で Ch3（autofocus）、
Ch4、Ch5 を個別選択する。既定は全選択。Ch3 は既存の
`autofocus_enabled`、Ch4/Ch5 は `move_ch4` / `move_ch5`（既定 True）に対応し、
JSON・DSL・Visual 再編集で保持する。旧 JSON は Ch4/Ch5 有効で読み込む。
`autofocus_enabled=False` のとき、このステップ内では Ch3 を一度も動かさない。
Ch4/Ch5 の無効化は軸ごとの補正上限を0にすることで通常補正、再試行、
ガスケット検出失敗時の参照位置への移動・復帰の両方へ適用する。
選択軸の補正は較正行列で求めた元の成分を使い、無効軸の補正を他軸へ転嫁しない。
全解除でも画像の測定・判定を行う。ガスケットの許容範囲と画像全体の類似度の
判定基準は変えず、未選択軸の残差で許容範囲に入らない場合も従来の失敗処理を使う。
この選択は当該ステップにのみ適用し、他のステップやシーケンス終了時の
初期位置復帰には適用しない。

**使い分け：**
- 「N分間追従してから次へ」→ `follow_sample_position(duration=N, unit="min")`
- 「サンプル位置を一度 reference に合わせてから次へ」→ `align_to_reference()`
- 「温度安定後にN分追従」→ `start_following()` → `wait_temperature(...)` → `wait(...)` → `stop_following()`
- 「圧力を上げながら追従し続け、XRD が終わったら止める」→ `start_following()` → … → `stop_following()`

`similarity_threshold` と `max_correction_per_step_um` のデフォルト値は
`apps/exp_scheduler/__localdata/scheduler_presets.json` に保存（スケジューラー設定 UI から編集）：

```json
{
  "follow_sample": {
    "interval_s": 60,
    "similarity_threshold": 0.95,
    "max_correction_per_step_um": 400,
    "camera_index": 0
  }
}
```

### 汎用

| 操作名 | DSL シグネチャ | 完了条件 |
|--------|--------------|----------|
| `wait` | `wait(duration=5, unit="min")` | タイマー |
| `log_message` | `log_message(message="Step done")` | 即時 |
| `start_logging` | `start_logging(devices=["pace5000", "lakeshore"], path="run_001")` | 即時 |
| `stop_logging` | `stop_logging()` | 即時 |

`wait` の `unit` は `"s"` / `"min"` のいずれか。

---

## Action モデル（`actions.py`）

すべての操作は `Action` 基底クラスのサブクラスとして定義する。
操作ごとに個別クラスを定義する（grouped operation class は使わない）。

```python
@dataclass
class Action:
    def describe(self) -> str: ...       # UI 表示用の文字列
    def to_dict(self) -> dict: ...       # JSON シリアライズ
    def to_dsl(self) -> str: ...         # DSL テキストへの逆変換
    @classmethod
    def from_dict(cls, d: dict): ...

# ── 汎用 ─────────────────────────────────────────────────────
WaitAction(duration_s: float)                       # TYPE="wait"
LogAction(message: str)                             # TYPE="log_message"
StartLoggingAction(devices: list[str], path: str)   # TYPE="start_logging"
StopLoggingAction()                                 # TYPE="stop_logging"

# ── Stage（Primitive）──────────────────────────────────────────
# operation: "move_absolute" | "move_relative" | "set_speed" | "normal_stop" | "emergency_stop"
# value は float | str（str = ループ変数名）
StageAction(operation: str, ch: int, value: float | str, speed: str | None)

# ── PACE5000 ─────────────────────────────────────────────────
# pressure は float | str（str = ループ変数名）
# unit: "MPa" | "Bar"（GPa 不可）  rate_unit: "MPa/min" | "Bar/min"
SetPressureAction(pressure: float | str, unit: str, rate: float | None, rate_unit: str | None)
WaitPressureAction(tol: float, unit: str)
SetControlModeAction(enabled: bool)

# ── LakeShore 335 ────────────────────────────────────────────
# value_k は float | str（str = ループ変数名）
SetTemperatureAction(value_k: float | str, ramp_rate: float | None)
WaitTemperatureAction(tol_k: float, channel: str = "B")
SetHeaterAction(range_index: int)    # 0=Off 1=Low 2=Medium 3=High
AllHeatersOffAction()

# ── Rad-icon 2022 ────────────────────────────────────────────
TakeXrdAction(
    exposure_ms: int | None,        # None → GlobalXrdSettings
    save: bool, prefix: str | None, # None → GlobalXrdSettings; saved to <run>/XRD/
    dark_file: str | None, dark_enabled: bool | None,
    defect_file: str | None, defect_enabled: bool | None, defect_kernel: int | None,
    flip_v: bool | None, flip_h: bool | None,
    # Ch11 oscillation (None → GlobalXrdSettings)
    oscillate: bool | None,
    osc_pos_a_deg: float | None, osc_pos_b_deg: float | None,
    osc_dwell_ms: int | None, osc_speed: str | None,
)
TakeDarkAction(exposure_ms: int)

# ── Camera ───────────────────────────────────────────────────
SaveReferenceImageAction(path: str | None, camera_index: int)
StartFollowingAction(
    reference_path: str | None,                # None → __localdata/reference_frame.png
    interval_s: float | None,                  # None → scheduler_presets.json
    similarity_threshold: float | None,         # None → scheduler_presets.json
    max_correction_per_step_um: float | None,   # 1ステップの補正上限（µm）。None → scheduler_presets.json
    camera_index: int,
    autofocus_enabled: bool,                    # True → XY補正後にCh3オートフォーカス実行
    autofocus_range_um: float,                  # ±n µm（片側）のスキャン範囲
    autofocus_steps: int,                       # スキャン点数（2以上）
)
StopFollowingAction()

# ── Compound Actions（to_steps() で primitive のリストに展開）──
MicroscopeOutFpdInAction(
    fpd_in_pos: int | None,          # None → global Positions
    microscope_out_pos: int | None,  # None → global Positions
    speed: str,
)
FpdOutMicroscopeInAction(
    fpd_out_pos: int | None,
    microscope_in_pos: int | None,
    speed: str,
)

# FollowSampleAction は StartFollowingAction + WaitAction + StopFollowingAction の糖衣
FollowSampleAction(
    duration_s: float,
    reference_path: str | None,
    interval_s: float | None,
    similarity_threshold: float | None,
    max_correction_per_step_um: float | None,
    camera_index: int,
    autofocus_enabled: bool,
    autofocus_range_um: float,
    autofocus_steps: int,
)

# ── 制御構造（Mode 2 DSL のみ生成）─────────────────────────────
ForLoopAction(var: str, values: list, body: list[Action])
```

ループ変数参照は JSON では `_var` suffix で表現する
（例：`"pressure_var": "p"` = ループ変数 `p` の値を使う）。

`ForLoopAction` については後述の「for ループの扱い」を参照。

---

## DeviceContext（`device_context.py`）

```python
@dataclass
class DeviceContext:
    controller: PM16CController | PM16CControllerSim | None
    pace5000:   Pace5000Backend | None
    lakeshore:  LakeShore335Backend | None
    radicon:    RadiconBackend | None
    # カメラは FollowSampleAction / SaveReferenceImageAction が必要時に自分で開く。
    # 常時接続ではないので DeviceContext には含めない。
```

`ExperimentalSchedulerWindow` はこの dataclass をひとつ受け取る。
`main.py` の `open_exp_scheduler()` で現接続状態から生成して渡す。

---

## シーケンス実行時のウィンドウ管理（`main.py` に追加）

### 設計方針

シーケンス実行中に他のウィンドウから装置を操作されると干渉するため、
**Interactive Camera 以外のサブウィンドウを閉じ、終了時に復元する**。
Interactive Camera は閲覧専用画面へ切り替え、実行終了後に操作画面へ戻す。
閉じる操作が拒否されたウィンドウがあればシーケンスは開始しない。

### バックエンド所有権モデルとの整合

既存コードは「バックエンドはメインウィンドウ（`ModeSelectorLauncher`）が所有し、
サブウィンドウへ shared で渡す」という設計になっている。
サブウィンドウの `closeEvent` は `_owns_backend = False` のとき切断しない。
よって **サブウィンドウを閉じてもバックエンドは切断されず**、シーケンスは引き続き利用できる。

### カメラ所有権

`ModeSelectorLauncher` は起動時に `CameraSession(0)` を開始し、専用スレッドで
`VideoCapture` を開いて読み続ける。カメラ未接続時はバックグラウンドで再試行し、
撮像を要するシーケンスの事前検証は有効なライブフレームがなければ失敗する。
ES はカメラ 0 を再オープンせず、撮像スレッドがステージ移動後に読み始めた
フレームを待つ。停止・エラー・正常終了時にもこの共有セッションを解放しない。
別のカメラインデックスを明示したシーケンスは従来の専用セッションを使用する。

### 実行前の事前チェック（警告ダイアログ）

以下の状態が検出された場合、操作の終了を求める。

| 状態 | 対処 |
|------|------|
| interactive_camera が録画・追従・オートフォーカス・ステージ移動中 | 操作の終了を求め、終了するまで Run を拒否する |
| PACE5000 が手動ロギング中 | 警告 → OK でロギングを停止してから閉じる（スケジューラーが別途ログを管理） |
| DAC/XRD スキャンが実行中 | 警告 → OK でスキャンを中断してから閉じる |

### 閉じたときに失われる情報と対処

| ウィンドウ | 失われる情報 | 対処 |
|-----------|------------|------|
| stage controller | 設定値 | `stage_settings.json` に保存済み ✓ |
| PACE5000 | 手動ログバッファ末尾 | 停止時に flush 済み（上記チェックで対処）✓ |
| LakeShore | ログバッファ末尾 | 同上 ✓ |

---

## 実行エンジン（`runner.py`）

### スレッドモデル

**QThread** を使用する（メインスレッドの QTimer ポーリングではない）。

理由：
- `capture_triggered()`（Rad-icon）や stage の待機はブロッキング操作
- Rad-icon の撮影・露光設定はバックエンドの取得ロックで直列化する

### シグナル

```python
class SequenceRunner(QThread):
    step_started     = pyqtSignal(int, str)   # (index, description)
    step_completed   = pyqtSignal(int)         # (index)
    step_started_at  = pyqtSignal(int, str)    # (index, local timestamp)
    step_finished_at = pyqtSignal(int, str)    # (index, local timestamp; stop/error も含む)
    file_saved       = pyqtSignal(int, str)    # (index, saved file full path)
    step_remark      = pyqtSignal(int, str)    # (index, measurement summary)
    progress_updated = pyqtSignal(str)         # 監視中の経過メッセージ
    sequence_completed = pyqtSignal()
    sequence_stopped   = pyqtSignal()          # ユーザーの Stop / Emergency stop
    sequence_condition_stopped = pyqtSignal(str)  # ステップ自身の停止条件で終了（例: ルビー圧力到達）。引数は理由
    error_occurred   = pyqtSignal(int, str)   # (index, message)
```

終了シグナルは 1 回の実行につき `sequence_completed` / `sequence_stopped` /
`sequence_condition_stopped` のいずれか、またはエラー時は `error_occurred` のみ。
`runner.user_stop_requested` はユーザーが停止を押したか、`runner.last_error_code` は
最後のエラーの Diagnostic コードを返す。

### 停止制御

`threading.Event` で停止フラグを伝達。各 Action の実行後に `_check_stop()` を呼ぶ。

Stop / Emergency stop は非同期で PM16C に送信し、ランナーの終了処理で停止確認の
Future を待ってから motion lease を解放する。確認失敗時はエラーとして報告する。
待機ループ内でも 200 ms ごとにフラグをチェックする。

### エラーポリシー

**デバイスエラー時は即時停止**し `error_occurred` を発火する。スキップ・継続は不可。

### Slack 通知

`/bl18c` (`status`) と `/bl18c progress` は実行中、シーケンス全体の開始時刻と
現在のステップの開始時刻を装置 PC のローカル時刻で表示する。最初のステップが始まる前は
シーケンス開始時刻のみを表示する。

`/bl18c screenshot` sends the visible scheduler window to the requesting
member's bot DM. The capture runs on the GUI thread, and PNG encoding and Slack
upload run on a separate worker so failures and network delays cannot stop a
sequence. A closed, hidden or minimised window returns an error message.
`/bl18c screenshot steps|microscope|pt|xrd|ruby` captures the currently visible
section only. `steps` shows the current step-table viewport; `pt` combines the
PACE5000 and LakeShore panels, and `xrd` combines the XRD image and profile
when they are visible. Capture does not change tabs, scroll positions, window
geometry or instrument state. A target with no visible panels returns a DM
message; `pt` and `xrd` include whichever of their panels are visible.

`/bl18c xrd rawimg` uploads the latest captured XRD image as a numerical TIFF
to the requesting member's bot DM. A saved TIFF is transferred unchanged; an
unsaved capture is encoded from the corrected frame kept for the monitor.
This command does not query hardware and its upload runs off the GUI and runner
threads. There is no raw-profile command.

`/bl18c lakeshore` and `/bl18c pace5000` report the connected instruments'
cached readings with units. If an instrument is not connected to the launcher,
the command says so. Neither command sends an instrument query.

`/bl18c sample` shows the latest cached LakeShore Ch B sample temperature,
PACE5000 measured gas pressure, and the last valid ruby pressure from the
current run. Each value starts with its own acquisition time. The ruby entry
also includes the raw fitted R1 wavelength and, when temperature correction
was used, the temperature used for that calculation, its source and the
LakeShore poll time when available. Cached temperature and gas readings older
than 10 s are labelled stale. This command only reads caches and the run
snapshot; it never queries an instrument or the spectrometer.

正常終了・停止条件による終了・エラーを Slack の指定チャンネルに通知し、Bot との DM の
スラッシュコマンドで実行状況を返す。開始時とユーザー停止時は通知しない。
実装は `utils/slack_notify/`、詳細と Slack App の設定手順は
[utils/slack_notify/IMPLEMENTATION_DETAILS.md](../../utils/slack_notify/IMPLEMENTATION_DETAILS.md)。

### 並列実行

**許可しない。** すべてのステップは直列に実行する。

### バックグラウンド追従スレッド

`start_following()` / `stop_following()` のみ例外的にバックグラウンドスレッドを使う。
これは「並列ステップ実行」ではなく「SequenceRunner が管理する補助プロセス」であり、
`start_logging()` / `stop_logging()` と同じ位置づけ。

```python
# SequenceRunner 内の状態
self._follow_thread: threading.Thread | None = None
self._follow_stop_event: threading.Event = threading.Event()

# StartFollowingAction 実行時
self._follow_stop_event.clear()
self._follow_thread = threading.Thread(target=self._follow_loop, daemon=True)
self._follow_thread.start()

# StopFollowingAction 実行時
self._follow_stop_event.set()
self._follow_thread.join(timeout=10)
self._follow_thread = None

# シーケンス停止時（_stop_event が立った場合）も必ず follow スレッドを終了させる
```

追従ループ（`_follow_loop`）は `_follow_stop_event` と `_stop_event`（メイン停止フラグ）の
どちらかが立ったら終了する。エラー発生時も同様。

---

## DSL 仕様（`dsl/`）

### 設計方針

- Python のサブセットを文法として採用（独自パーサー不要、`ast.parse()` を利用）
- 安全性：AST ホワイトリスト検証後に制限付き名前空間で実行
- 任意コードの実行を許さない

### 単位の扱い

単位はすべて **文字列の named parameter** として渡す。`*` 演算子による Unit オブジェクトは使わない。

```python
# 正しい書き方
wait(duration=5, unit="min")
set_pressure(pressure=2.0, unit="MPa", rate=0.2, rate_unit="MPa/min")
set_temperature(value=300, unit="K", ramp_rate=5.0)

# 使わない（単位オブジェクトによる乗算）
wait(5 * min)         # ← 採用しない
set_pressure(150 * MPa, ...)  # ← 採用しない
```

理由：`*` がPython本来の乗算と異なる意味で使われることになり、Pythonを知るユーザーにとって逆にわかりにくい。named parameter 方式のほうが意味が明確で LLM も安定して生成できる。

有効な `unit` 文字列の一覧は各関数の docstring に記載する。バリデータが未定義 unit を検出してエラーにする。

### 使える構文

| 構文 | 備考 |
|------|------|
| `for var in list:` | リストは数値リテラルのみ許可 |
| 関数呼び出し | ホワイトリスト内の関数のみ。キーワード引数は各関数の signature に存在するものだけ許可（未知キーワードは compile error） |
| 数値・文字列リテラル | — |
| for ループ変数の bare name 参照 | その呼び出しを囲む `for` で束縛済みの変数名のみ許可。未束縛の bare name は compile error |
| f-string | 変数参照のみ（式不可） |
| リスト・タプルリテラル | 数値のみ |
| 四則演算 | — |

### 禁止構文（ブラックリスト）

`import` / `from ... import` / `class` / `def` / `lambda` / `exec` / `eval` /
`__` を含む属性アクセス / 例外処理 / コンテキストマネージャ / `while` /
`var = value`（変数代入） / `if cond:` / `else:`（条件分岐）

REORGANISATION_PLAN.md Phase 2 より前は `var = value` と `if`/`else` は
このドキュメント上「使える構文」とされていたが、`SequenceBuilder` は実際には
一度もこれらから Action を構築しておらず、常に黙って無視していた
（`if` の場合はその中の関数呼び出しごと消える）。ドキュメントを実装に
合わせ、両方とも明示的な compile error として拒否する。

### `for` ループの扱い

DSL の `for` ループは **展開せず `ForLoopAction` として保持する**。

```python
# DSL:
for p in [1.0, 2.0, 3.0, 4.0]:
    set_pressure(pressure=p, unit="MPa", rate=0.2, rate_unit="MPa/min")
    wait(duration=5, unit="min")
```

**展開方式（採用しない）**：コンパイル時に 4 反復 × 2ステップ = 8 Action に展開する。
問題点：反復数が多いと（例：100点測定）タイムライン UI に数百行が並ぶ。また JSON に保存後に Mode 2 へ逆変換してもループ構造が失われる。

**保持方式（採用する）**：`ForLoopAction(var="p", values=[0.5, 1.0, 1.5, 2.0], body=[...])` として1ノードに保持する。
- UI ではループを折りたたみ可能なグループとして表示（「▶ for p in [0.5, 1.0, ...]」）
- `to_dsl()` で完全にループ構造を再現できる
- ランナーがネスト構造を再帰的に実行する（実装コストは小さい）

### DSL 実行パイプライン

```
DSL テキスト
  → ast.parse()
  → ASTValidator.validate()      # ホワイトリスト検証 + 未定義関数・unit の検出
  → SequenceBuilder.build()      # AST ノード → Action / ForLoopAction に変換
  → Sequence
  → SequenceRunner.run()         # ForLoopAction は再帰的に body を実行
```

### DSL 例

```python
# 昇圧 XRD 測定シーケンス（サンプル追従付き）
start_logging(devices=["pace5000", "lakeshore"], path="run_001")

set_temperature(value=300, unit="K", ramp_rate=5.0)
wait_temperature(tol=1.0, unit="K")

# XRD モードへ移行
microscope_out_and_fpd_in()

# リファレンス画像をここで取得（初期状態を記録）
save_reference_image()

for p in [1.0, 2.0, 3.0, 4.0, 5.0]:
    set_pressure(pressure=p, unit="MPa", rate=0.2, rate_unit="MPa/min")
    wait_pressure(tol=0.01, unit="MPa")
    # 30分間サンプル追従しながら XRD 測定
    follow_sample_position(duration=30, unit="min", interval=5, interval_unit="min")
    take_xrd(exposure_ms=1000, save=True, prefix="xrd")
    log_message(message=f"XRD at {p} MPa done")

# 事前に撮っておいたリファレンスを使う場合（別パターン）
# follow_sample_position(duration=30, unit="min",
#                        reference_path="C:/data/ref_initial.png")

set_pressure(pressure=0.0, unit="MPa", rate=0.5, rate_unit="MPa/min")
fpd_out_and_microscope_in()
all_heaters_off()
stop_logging()
```

### DSL 関数一覧

「装置と操作の一覧」セクションの「DSL シグネチャ」列がそのまま `dsl/api.py` の関数定義となる。

---

## UI 構成（`ui/`）

### ExperimentalSchedulerWindow（メインウィンドウ）

メインウィンドウは上部ツールバー、左パネル（Global Settings）、右パネル（タブ）で構成する。
ツールバー右端にシーケンス開始からの経過時間（`Elapsed: HH:MM:SS`）を表示する。終了・停止・エラー時は最終値を残し、次の実行時にリセットする。
その左に PC の現在時刻（`Time: HH:MM:SS`）を常時表示する。両方とも通常の UI フォントの 1.5 倍の大きさにする。
実行中はツールバー直下に幅いっぱいの大きな帯を表示する。停止要求中も実行が終了するまで帯を残し、完了・停止・エラー時に消す。
Run 開始時に左側の Global Settings の内容全体（Global Limits、Positions、Logging、
XRD、シャッター、Sample Positions、Ruby Fluorescence の各設定と設定用ボタン）を
親 QWidget で無効化する。停止要求中、および終了・エラー通知後も runner の
`finished` まで変更不可とし、シャッター復帰処理があればその完了まで維持する。
開始失敗時は即座に解除する。解除時は子項目の条件付き有効・無効状態を保持する。
設定列のスクロール、Run Monitor、Stop / Emergency Stop はこの無効化の対象に含めない。

```
┌───────────────────────────────────────────────────────────────────────────┐
│ [▶ Run]  [■ Stop]  [Save]  [Load]          Status: Ready                 │
├───────────────────────┬───────────────────────────────────────────────────┤
│ [Limit (mm from start)]│  Visual  │  Script  │  AI Assist (将来)         │
│      −(mm)   +(mm)   │──────────────────────────────────────────────────  │
│ Ch3  [____] [____]   │                                                     │
│ Ch4  [____] [____]   │  (タイムライン or テキストエディタ)                  │
│ Ch5  [____] [____]   │                                                     │
│                       │                                                     │
│ [Sample Positions]    │                                                     │
│ [Reference Image]     │                                                     │
│ [Load…]               │                                                     │
│ Status: ✓  [Preview]  │                                                     │
│ [Set up positions…]   │                                                     │
└───────────────────────┴───────────────────────────────────────────────────┘
```

**Limit パネル（`QGroupBox("Limit (mm from start)")`）：**
- Ch3/Ch4/Ch5 それぞれに − 方向と + 方向の `QDoubleSpinBox` を配置（計 6 入力）
- 単位は mm、デフォルト値 1.0 mm
- 0.0 = そのチャンネル・方向を完全ロック
- 全 6 値が 0 以上の数値として入力されている必要があり、未設定の場合は Run をブロック
- 値は `scheduler_window_settings.json` の `global_limits` キーに保存・復元

**Positions パネル：**
- Global Limits の直下に Ch8 In / Ch8 OUT / Ch9 OUT / Ch9 IN の整数パルス入力を置く。
- スケジューラー設定の `global_positions` から復元し、未保存なら stage controller の
  `stage_settings.json` の最後の値で初期化する。
- 2 種類の compound ステップの未指定位置、事前検証、実行、ステージモード判定で
  同じ値を使う。Validate 後の変更は Run を無効化する。
- シーケンス JSON に `global_positions` を保存する。個別ステップの明示値は優先する。

**`GlobalLimits` データクラス（`scheduler_settings.py` に定義。`runner.py` は
`from . import scheduler_settings` でモジュールごと import し、内部では
`scheduler_settings.GlobalLimits` として参照する — `runner.GlobalLimits`
という属性は存在しない）：**
```python
@dataclass
class GlobalLimits:
    ch3_minus_mm: float | None  # None = not configured（PreValidator がブロック）
    ch3_plus_mm:  float | None
    ch4_minus_mm: float | None
    ch4_plus_mm:  float | None
    ch5_minus_mm: float | None
    ch5_plus_mm:  float | None
```

**Global Limit の動作：**
- シーケンス開始時に Ch3/4/5 の位置をベースラインとして記録
- 通常移動・follow loop の XY 補正・Ch3 オートフォーカスは、位置の読み取り、
  Global limit の事前判定、移動完了までをスケジューラー内で直列化する
- follow loop の XY 補正は各方向の残り移動量に収めてから発行し、移動後も現在位置をチェックする
- オートフォーカス開始前に Ch3 の位置を読めない場合はスキャンせず停止する
- 違反時：`ctrl.normal_stop()`（ASSTP）→ フォロースレッド停止 → `error_occurred` emit → 停止

- **タブ 1 — Visual（Mode 1）**：タイムラインウィジェット＋ステップ追加ボタン
- **タブ 2 — Script（Mode 2）**：テキストエディタ＋「Validate」「Convert to Visual」ボタン＋「Automatically convert to Visual when switching tabs」チェックボックス（デフォルト ON）
- **AI Assist（将来）**：LLM パネルは内部で保持するが、タブには追加せず明示的に非表示にする。ウィンドウ左上の Run ボタン周辺にも表示しない。

Mode 1 → Mode 2：タブ切り替え時に自動反映（`to_dsl()` を使い常時同期）。
Mode 2 → Mode 1：チェックボックスが ON（デフォルト）なら Script タブから離れる際に自動的に
「Convert to Visual」相当の処理（バリデーション→パース→Mode 1 反映）を実行する。OFF の場合は
従来どおり「Convert to Visual」ボタンを手動で押さない限り反映されない。ボタン自体はチェック
状態によらず常に有効。

### TimelineWidget

- `QTreeWidget` ベース（`ForLoopAction` を折りたたみ可能なグループとして表示するため）
- 装置ごとにアイコン色を変える（Stage: 青 / PACE5000: オレンジ / LakeShore: 赤 / XRD: 緑 / 汎用: グレー）
- 実行中ステップをハイライト、完了済みに ✓ マーク
- 編集ビュー（ループ構造のままのツリー）と実行ログビューを `QStackedWidget` で切り替える。
  Run 開始時、`SequenceRunner.run_plan`（`run_plan.py::build_run_plan()` で for ループを
  すべて展開した、ループなしの実行順ステップ列）を実行ログビューに表示し、そのまま
  実行する。runner の `flat_index` は run_plan の行番号そのもの。
- 実行ログビューは # / Step / Started / Finished / Saved file の5列。ループ内のステップは
  反復ごとに別の行になり、Step 列に `[p=1.0 (2/5)]` のようにループ変数の値と反復番号を付記する。
  実行スレッドからの signal で開始時刻、終了時刻、保存ファイル名を随時更新する。1ステップで
  複数ファイルを保存した場合はすべて列挙し、フルパスはツールチップで確認できる。停止・エラー時も
  開始済みステップの終了時刻を記録する。
- ループ変数は展開時に Action へ代入しない。各 RunStep が元の Action とその反復の変数束縛
  （`variables`）を持ち、runner は従来どおり `var_context` として渡して解決する。
- 実行ログは Run 終了後も表示されたまま残り、「Show editor」/「Show run log」ボタンで
  編集ビューと切り替えられる（実行ログ表示中は編集ボタン無効）。次回の Validate / Run、
  またはシーケンス差し替えで消える。Run 開始時は Visual タブに切り替え、実行中の編集を無効にする。
- Run の完了・停止・エラー後、表示中の実行ログ表を本文 6 pt、A4 縦向き・余白 5 mm の複数ページ PDF として
  実行ディレクトリの `log/run_log.pdf` に保存する。PDF 保存失敗は実行結果や装置の
  後片付けに影響せず、GUI に警告を表示する。
- 実行ログ表と PDF は、測定の備考がある場合だけ末尾に **Remarks** 列を追加する。
  XRD 行は接続中の LakeShore Ch B 実測値の撮影前後の算術平均を `Mean TB: 202.00 K`
  のように記載する（どちらかの値が取得不能・非有限なら記載しない）。オシレーション時の
  終了値は既存の XRD master と同じく Ch11 の停止・原点復帰後のキャッシュ値を使う。
  通常のルビー測定行はそのステップで品質基準を通過した有効な圧力すべての算術平均を
  `Mean ruby pressure: 2.000 GPa` のように記載する。再試行の不採用値や無効圧力は除く。
  複数位置は1行にまとめる。ルビーを使う圧力変更ステップ（絶対圧／相対圧の加圧・減圧）は、
  平均せず、最後に品質基準を通過した有効な測定値を `Last ruby pressure: 2.000 GPa` のように記載する。
  保存 OFF でも取得値を記載し、途中停止・エラーでは通常測定は取得済みの有効圧力の平均、
  圧力変更ステップは最後の有効測定値を残す。有効測定値がなければ空欄とする。
  値は runner の Qt signal で GUI に渡し、追加の装置問い合わせは行わない。
  全行に備考がなければ従来の5列構成とし、次の実行で備考を消去する。CSV の形式は変更しない。
- ドラッグ＆ドロップ並び替え対応（ループ body 内の並び替えも Phase 2 で対応済み。詳細は
  「Visual Editor での for ループ編集（Phase 2）」を参照）

### StepEditorDialog

1. 装置を選択（コンボボックス）
2. 操作を選択（装置に応じて動的に変わる）
3. パラメータ入力（操作に応じたフォーム）

Mode 1 から `for` ループを追加・編集できる（Phase 2 で追加。詳細は下記セクション参照）。
ループ本体へのステップ追加・編集や、ループ変数を使うパラメータ入力もここに含まれる。

### DslEditor

- `QPlainTextEdit` ベース（将来的にシンタックスハイライト追加可能）
- 「Validate」ボタン：検証エラーを行番号付きで下部に表示
- 「Convert to Visual」ボタン：バリデーション通過後に Mode 1 タブへ反映
- 「Automatically convert to Visual when switching tabs」チェックボックス（デフォルト ON）：
  ON の間は Script タブから離れるだけで上記の Convert 処理が自動実行される。空スクリプトの
  場合は何もしない（エラー表示なし）。OFF なら従来どおりボタンを押すまで反映されない。

---

## Visual Editor での for ループ編集（Phase 2）

Mode 1（Visual）から `ForLoopAction` の作成・編集、およびループ本体（body）へのステップ
追加・編集・削除・並び替えを可能にする。当初の設計（Task 6/7 時点）では「Mode 1 では
`for` ループは追加できない（DSL 専用）」としていたが、実際の運用（圧力・温度を振りながら
XRD を撮る測定）ではループ変数を使う場面が最も需要が高く、DSL を書かずに GUI だけで組める
必要があると判断し、本セクションで仕様を確定する。

**前提として、バックエンド（`actions.py` / `runner.py` / `validator/pre_validator.py` /
`dsl/`）は本機能に必要な機構をほぼ実装済み**である：

- `StageAction.value` / `SetPressureAction.pressure` / `SetTemperatureAction.value_k` は
  すでに `float | str` で、文字列はループ変数参照として扱われる（JSON では `..._var`
  サフィックスキー）
- `SequenceRunner._execute_actions` は `ForLoopAction` を再帰的に実行し、`var_context` を
  伝搬してループ変数を解決する（`_do_stage` / `_do_set_pressure` / `_do_set_temperature`）
- `PreValidator._check_stage_move_constraints`（現: REORGANISATION_PLAN.md Phase 6 で
  `validator/checks/stage.py::check_stage_move_constraints` へ移設）はループ変数を含む
  `move_absolute` / `move_relative` についても各イテレーションをシミュレートし
  MOVE_CONSTRAINTS を検証する
- `PreValidator._check_unused_loop_vars`（現: Phase 5 で
  `validator/checks/sequence_structure.py::check_unused_loop_vars` へ移設）はループ変数が
  body 内で一度も参照されない場合に警告する
- `TimelineWidget` はすでに `ForLoopAction` を折りたたみ可能なグループとして表示している
  （実行中の `flat_index` 対応は後に実行ログビュー＋`run_plan.py` へ移行。上記 TimelineWidget 節参照）

したがって今回の作業は **UI 層（`ui/step_editor.py`, `ui/timeline_widget.py`）と、
未定義ループ変数参照を検出するバリデータの追加**に限定される。

### スコープ（Phase 2 で対応する範囲）

- **ループの入れ子は Visual からは作成できない。** 1 シーケンス中のどの位置でも、Visual で
  新規作成できる `ForLoopAction` は常に非入れ子（body に `ForLoopAction` を含まない）。
  入れ子は DSL（Mode 2）でのみ作成可能（既存動作のまま）。
  理由：入れ子対応は選択状態の追跡・flat_index 計算・UI 表示のすべてが複雑化するため、
  まず単純ケースを実装し、需要が確認されてから入れ子対応を検討する。
- **ループ変数を選べるフィールドは以下の 4 つに限定する**（Phase 2 時点）：
  `move_absolute.position` / `move_relative.delta` / `set_pressure.pressure` /
  `set_temperature.value_k`。
  `wait.duration` や `take_xrd.exposure_ms`、oscillation の角度パラメータ等は対象外
  （必要になった時点で個別に追加する）。

現行版では `compress_to_target_pressure_using_ruby.target_sample_pressure_gpa` も
ループ変数を選択できる。各反復の値を事前検証し、実行直前にも正の有限値であることを確認する。

### DSL 由来の入れ子ループを Visual で開いた場合の扱い

Script タブで入れ子 `for` を書いて「Convert to Visual」した場合、`ForLoopAction.body` に
別の `ForLoopAction` が含まれうる。この場合 Visual では **その入れ子ループを不透明
（編集不可）なブロックとして 1 行表示する**：

- 表示テキストは `"[Caution] Nested loop — edit via Script tab"` + `action.describe()`
- 選択してもツールバーの Add-into-loop / Edit は無効化される（"Edit" ボタンを押すと
  「入れ子ループは Script タブで編集してください」という案内ダイアログを出す）
- 削除（そのブロックごと丸ごと削除）と、外側ループ内での上下移動は許可する
  （並び替え・削除は木構造を壊さないため安全）
- `TimelineWidget._make_primitive_item` とは別に
  `_make_nested_loop_placeholder_item(action: ForLoopAction)` を新設して実装する

### ツールバー / 操作フロー

- `TimelineWidget` のツールバーに **`+ Add Loop`** ボタンを `+ Add Step` の隣に新設する。
  StepEditorDialog に `"Control"` という疑似デバイスを作って `for_loop` 操作として混在させる
  案は採らない — ループは単一デバイスの操作ではなく「複数ステップを束ねるコンテナ」であり、
  デバイス選択リストに混ぜると概念が一段ずれて分かりにくくなるため。
- `+ Add Loop` → 新規ダイアログ `ForLoopEditorDialog(var=None, values=None, parent=...)` を
  開く。OK 押下で **空 body の `ForLoopAction`** をトップレベルに挿入する（挿入位置は
  既存の `_insert_action` と同じ規則：選択中のトップレベル項目の直後、未選択なら末尾）。
- 既存ループの**ヘッダー行**を選択して「Edit」を押すと、同じ `ForLoopEditorDialog` が
  var/values の編集用に開く（body は編集しない）。
- **ループ本体へのステップ追加は、既存の `+ Add Step` / `Edit` / `Delete` / `▲ Up` /
  `▼ Down` ボタンをコンテキスト対応にする**（ボタンを増やさない）。選択中の項目が
  ループのヘッダー行、またはそのボディの子項目である場合、これらのボタンは
  「そのループの body に対する操作」を意味する：
  - `+ Add Step`：ボディの末尾（子項目選択時はその直後）に追加。`StepEditorDialog` に
    `available_loop_vars=[loop.var]` を渡す
  - `+ Add Step` で追加したステップを選択状態にする。トップレベルでもループ本体でも、
    続けて追加すると直前に追加したステップの直後へ入る
  - `Edit` / `Delete`：選択中のボディ子項目を編集・削除
  - `▲ Up` / `▼ Down`：ボディ内でのみ移動（ループ境界を越えない）
  - トップレベル項目（ループの外）を選択している場合は従来どおりトップレベルに対する操作
  - **曖昧さ回避のため**、ツールバー付近に現在の対象を示すラベル（例：
    `"Adding into loop 'p'"` / 未選択時は非表示）を表示する
- ループヘッダーの `Delete` は body ごと消える破壊的操作のため、**確認ダイアログを必須**と
  する（例："This loop contains 4 step(s). Delete the entire loop?"）。単一ステップの
  Delete には確認ダイアログを出さない（既存動作を変えない）。
- `Copy` / `Paste` はループ境界をまたいで実行できる。ただしコピー元アクションが上記 4
  フィールドのいずれかでループ変数参照（文字列値）を持ち、貼り付け先のスコープにその変数名
  が存在しない場合は、貼り付け時に値を `0`（定数）へ変換したうえで
  `QMessageBox.warning` で通知する（サイレントに壊れた参照を残さない）。
- ツリーは複数選択可（Ctrl/Shift+クリック）。`Copy`（Ctrl+C）は選択中の全ステップを表示順に
  コピーし、ループヘッダーを選ぶとその時点の body を含むループ全体をコピーする。
  `Paste ↓`（Ctrl+V）/ `Paste ↑` はまとめて挿入する。ループを含む内容をループヘッダー選択中に
  貼ると、ヘッダーの前後（トップレベル）に入る。ループ body 内への貼り付けは不可（警告）。
- `Undo`（Ctrl+Z）は各編集（追加・編集・削除・移動・貼り付け・ドラッグ、および内容が変わる
  `set_sequence()` = Load / Clear All / Convert to Visual）の直前のスナップショットに戻す
  （最大 100 段、Redo なし）。`Delete` は選択中の全項目を削除する。

### `ForLoopEditorDialog`（新規、`ui/step_editor.py` または `ui/for_loop_editor.py`）

```python
class ForLoopEditorDialog(QDialog):
    def __init__(self, action: ForLoopAction | None = None, parent=None):
        """action=None なら新規作成、action 指定なら var/values の編集モード"""
    def get_action(self) -> ForLoopAction | None:
        """OK 押下後に呼ぶ。新規作成時は body=[]。編集時は既存の body をそのまま保持する。"""
```

- **`var`**（`QLineEdit`）：バリデーション — 空文字不可、正規の Python 識別子
  （`str.isidentifier()`）であること、`keyword.iskeyword()` でないこと、DSL の
  `ALLOWED_FUNCTIONS`（`dsl/__init__.py`）に含まれる関数名と衝突しないこと。
  違反時は OK ボタンを無効化し、理由をラベル表示する（既存の `_TakeXrdWidget` の
  `validity_changed` パターンを踏襲）。
- **`values`**：カンマ区切りの数値リストを入力する `QLineEdit`
  （例：`1.0, 2.0, 3.0, 4.0, 5.0`）。空／非数値トークンがあれば OK 無効化。
  加えて、点数が多いスキャン（圧力ステップ測定など）を想定し、**「範囲から生成」補助 UI**
  （開始値・終了値・刻み幅 or 点数の `QDoubleSpinBox`／`QSpinBox` ＋ `[Generate]` ボタン）
  を設け、生成結果を上記テキストフィールドへ書き戻す。テキストフィールドが常に正
  （生成 UI はあくまで入力補助であり、別データを保持しない）。
  `dsl/normalizer.py` の `range()` 展開と同じ丸め規則を流用し、**展開後 200 要素超はエラー**
  とする（`Normalizer` の既存上限と揃える）。
  値は内部的に必ず `float` にキャストして保持する（DSL は数値をすべて float として扱うため、
  Visual 作成分と DSL 作成分で `to_dsl()` の出力が食い違わないようにする）。
- **ループ変数のリネーム（cascade rename）**：既存ループを編集して `var` を変更した場合、
  body 内の全参照を自動的に新しい変数名へ書き換える。対象は
  `StageAction.value` / `SetPressureAction.pressure` / `SetTemperatureAction.value_k` が
  旧変数名と完全一致する場合と、他の文字列フィールドに旧変数名の f-string プレースホルダ
  `"{oldvar}"` が含まれる場合（`log_message` 等）。この置換ロジックは
  `validator/pre_validator.py` の `_action_uses_loop_var` / `_loop_body_uses_var` と
  同じ「アクションのどのフィールドがループ変数を保持しうるか」の知識を共有する必要が
  あるため、両者から呼べる共通ユーティリティとして実装する（例：`actions.py` に
  `rename_loop_var_refs(body: list[Action], old: str, new: str) -> None` を追加し、
  pre_validator 側は同じフィールド一覧を参照する形にリファクタする）。

### `StepEditorDialog` の拡張

```python
class StepEditorDialog(QDialog):
    def __init__(
        self,
        action: Action | None = None,
        parent=None,
        available_loop_vars: tuple[str, ...] = (),
    ):
        ...
```

- `available_loop_vars` が空（トップレベルでの追加・編集）の場合、UI は現行のまま
  （定数入力のみ）。空でない場合のみ、対象 4 フィールドに「定数 / ループ変数」切り替え
  UI を表示する。
- 切り替え UI は既存の `_opt_float` / `_opt_speed` 等と同じ「行にまとめる」パターンで
  新規ヘルパー `_val_or_var(lo, hi, v, dec, available_vars)` を追加する：
  ラジオボタン `"Constant"` / `"Loop variable"` の 2 択 ＋ `QDoubleSpinBox`（定数用）＋
  `QComboBox`（`available_vars` を列挙、変数用）を横並びにし、ラジオボタンでどちらかを
  有効化する。`build()` は "Constant" 選択時は `float`、"Loop variable" 選択時は
  `QComboBox.currentText()`（`str`）を該当フィールドにセットする。
  `fill()` は既存アクションの値が `str` なら "Loop variable" 側を選択・復元する。
- Phase 1 では `available_loop_vars` は常に要素 0 または 1（入れ子非対応のため）。
  ただし `QComboBox` を使う実装にしておくことで、将来ループの入れ子を許可した際に
  複数変数を選べるよう拡張しやすくする。

### `TimelineWidget` の変更

- `get_sequence()`：ループのトップレベル項目について、キャッシュされた元の `ForLoopAction`
  オブジェクトをそのまま返すのではなく、**現在の子項目（body）から
  `ForLoopAction(var=.., values=.., body=[子項目から取得した Action のリスト])` を
  都度再構築する**方式に変更する（子項目が入れ子プレースホルダの場合はそのまま
  元の `ForLoopAction` を返す）。
- 選択項目の種別判定を `_current_top_level()` から拡張し、
  `_current_selection_kind() -> Literal["top_level", "loop_header", "loop_body_child", "nested_loop_placeholder", "none"]`
  を新設する。ツールバーの各ボタンの有効・無効とラベル表示はこれに基づいて切り替える。
- `_rebuild_flat_map()` / `highlight_step()` / `mark_step_done()` の既存ロジックは
  変更不要（すでにループ本体の子項目を反復回数分だけ `flat_map` に積む実装になっており、
  body の中身が変わっても構造は同じため、追加・削除・並び替え後に呼び直せば整合する）。

### `validator/pre_validator.py` の追加チェック

- **`_check_undefined_loop_vars`（新規）**：各アクションの対象フィールドが文字列値を
  持つ場合、その文字列がその位置で有効な（enclosing `ForLoopAction` の）変数名の
  いずれかと一致するかを、シーケンスを `var_context` を積みながら再帰的に走査して検証する。
  一致しなければエラー："ループ変数 `'x'` はこの位置では未定義です"。
  実装は `_check_stage_move_constraints._walk`（現:
  `validator/checks/stage.py::check_stage_move_constraints`内の同名ローカル関数）と同じ
  「スコープを追いながら木を歩く」パターンを一般化し、`_action_uses_loop_var` が知っている
  「フィールド一覧」を再利用する（`rename_loop_var_refs` 用に追加する共通ユーティリティと
  同じ情報源を使う）。
  - この新チェックは Visual Editor の機能追加のためだけでなく、**既存の潜在バグを
    塞ぐ**：`_check_stage_move_constraints._apply` はすでに
    `# unresolved loop variable; already flagged elsewhere` というコメント付きで
    未解決の変数参照を黙ってスキップしている。現状ではその「elsewhere」が実は存在せず、
    誤って別スコープの変数名を使った `move_absolute` 等が MOVE_CONSTRAINTS
    チェックを素通りしてしまう。本チェックの追加によりこの穴を塞ぐ。
- **空ループ本体のチェック（新規）**：`ForLoopAction.body` が空の場合はエラー
  （実行不可）。`+ Add Loop` で作成した直後の空ループのまま Run しようとするケースを
  防ぐ。あわせて `TimelineWidget` はループヘッダーの body が空の間、警告アイコン
  （例："[Caution] empty"）をヘッダーテキストに付与して視覚的に気づけるようにする。

### 決定済み事項（追加分）

| 事項 | 決定内容 |
|------|----------|
| Visual からの for ループ作成・編集 | Phase 2 で対応。`+ Add Loop` ボタン＋ `ForLoopEditorDialog` |
| ループの入れ子（Visual 作成） | Phase 2 では非対応。DSL 由来の入れ子は Visual 上で不透明ブロック表示 |
| ループ変数を選べるフィールド | Phase 2 時点の 4 フィールドに加え、現行版は `compress_to_target_pressure_using_ruby.target_sample_pressure_gpa` に対応 |
| ループ本体へのステップ追加 UI | 専用ボタンを増やさず、既存ボタンをコンテキスト対応にする（対象ラベルを表示） |
| ループヘッダーの Delete | body ごと消えるため確認ダイアログ必須 |
| ループ境界をまたぐ Copy/Paste | 許可。ただし変数スコープ外になる場合は値を定数化し警告 |
| ループ変数のリネーム | cascade rename（body 内の全参照を自動置換）。共通ユーティリティを validator と共有 |
| 未定義ループ変数参照の検出 | `PreValidator._check_undefined_loop_vars` を新設（既存の潜在バグの修正も兼ねる。現: Phase 5 で `validator/checks/sequence_structure.py::check_undefined_loop_vars` へ移設） |
| 空ループ本体 | `PreValidator` がエラーとしてブロックする |

---

## Sequence シリアライズ（`sequence.py`）

JSON 形式で保存・読み込み。

```json
{
  "version": 1,
  "schema": "exp_scheduler",
  "actions": [
    {"type": "start_logging", "devices": ["pace5000", "lakeshore"], "path": "run_001"},
    {"type": "set_temperature", "value_k": 300.0, "ramp_rate": 5.0},
    {"type": "wait_temperature", "tol_k": 1.0},
    {
      "type": "for_loop",
      "var": "p",
      "values": [1.0, 2.0, 3.0, 4.0, 5.0],
      "body": [
        {"type": "set_pressure", "pressure_var": "p", "unit": "MPa",
         "rate": 0.2, "rate_unit": "MPa/min"},
        {"type": "wait_pressure", "tol": 0.01, "unit": "MPa"},
        {"type": "wait", "duration_s": 300.0},
        {"type": "take_xrd", "exposure_ms": 1000, "save": true, "prefix": "xrd"}
      ]
    },
    {"type": "all_heaters_off"},
    {"type": "stop_logging"}
  ]
}
```

`pressure_var` / `value_var` のように `_var` suffix がついているフィールドはループ変数参照を示す。

---

## Mode 1 ↔ Mode 2 双方向変換

| 方向 | 方法 |
|------|------|
| Mode 1 → Mode 2 | 各 Action の `to_dsl()` を改行で連結。`ForLoopAction` はインデント付きのループブロックを生成 |
| Mode 2 → Mode 1 | DSL パース → Sequence → タイムラインに反映。`ForLoopAction` は折りたたみグループとして表示 |

---

## LLM 連携（`llm/` + `ui/llm_panel.py`）

### 設計方針

- バックエンド：Ollama HTTP API（`/api/chat`、非ストリーミング）
- 推奨モデル：`qwen3-coder:14b` → `qwen3-coder:8b` → `qwen2.5-coder:7b`（UI で変更可）
- 生成パラメータ：`temperature=0.1, top_p=0.8`（創造性より再現性を優先）
- 「LLM が生成したコードを直接実行しない」原則を厳守

### ファイル構成

```
apps/exp_scheduler/
├── dsl/
│   ├── _registry.py       # @dsl_command デコレーター + registry
│   ├── normalizer.py      # AST 正規化（range展開、int→float）
│   └── api.py             # @dsl_command + NumPy スタイル docstring
└── llm/
    ├── __init__.py
    ├── client.py          # OllamaChatWorker / OllamaConnectionWorker (QThread)
    ├── prompts.py         # PromptTemplate dataclass + 共有テキスト
    ├── prompt_builder.py  # api.py から自動生成
    └── session.py         # 会話管理・DSL抽出・self-fix・履歴圧縮
ui/
└── llm_panel.py           # AI Assist タブ + ExplainDialog
```

### System Prompt の自動生成（Single Source of Truth）

`prompt_builder.py` が `dsl/api.py` を `inspect` でスキャンし、
関数シグネチャ・型アノテーション・docstring から System Prompt を自動生成する。

新しい DSL 関数を追加する手順：
1. `dsl/api.py` に `@dsl_command(category="...", example="...")` デコレーター付きで関数を追加し、docstring を LLM 仕様書として丁寧に書く
2. `dsl/__init__.py` の `ALLOWED_FUNCTIONS` に追加

**これだけで LLM の System Prompt が自動更新される。`llm/` 以下のコード変更は不要。**

### PromptTemplate — テンプレート分離

```python
@dataclass
class PromptTemplate:
    header: str     # 用途別（generate / selffix / explain）
    grammar: str    # 共有（DSL文法）
    commands: str   # 自動生成（カテゴリ別関数仕様）
    examples: str   # 自動生成（@dsl_command(example=...) から）
    footer: str     # 用途別

    def render(self) -> str: ...
```

`GRAMMAR` セクションは DSL 文法が変わるまで共有。ヘッダー・フッターだけ用途別。

### DSL 生成パイプライン

```
ユーザー入力
  → LlmSession.build_messages()
  → Ollama /api/chat（OllamaChatWorker, QThread）
  → LlmSession.try_extract_and_validate()
      → _extract_dsl()           # 多段フォールバック抽出
      → normalize()              # range展開・int→float
      → ASTValidator.validate()  # ホワイトリスト検証
  → 失敗時: build_selffix_messages() → 再生成（最大3回）
  → 成功時: LlmPanel 右ペインに表示、[Apply to Timeline] 有効化
  → Apply → SequenceBuilder.build() → sequence_applied シグナル
  → TimelineWidget + DslEditor 同時更新
```

### DSL Version

`dsl/__init__.py` に `DSL_VERSION = "1.0.0"` を定義。
System Prompt の冒頭に埋め込まれ、仕様変更時にバージョンを上げることで
LLM が古い知識と混同しないようにする。

### `@dsl_command` デコレーター

```python
# dsl/_registry.py
def dsl_command(category: str, example: str = "") -> Callable:
    """DSL コマンドメタデータを registry に登録するデコレーター。"""

# 使用例（dsl/api.py）
@dsl_command(
    category="Temperature",
    example='set_temperature(value=300.0, unit="K", ramp_rate=5.0)\nwait_temperature(tol=1.0, unit="K")'
)
def set_temperature(value: float, *, unit: str = "K", ramp_rate: float) -> None:
    """Set the LakeShore 335 target temperature. Does NOT wait...
    ...
    """
```

### 会話履歴の管理

- 最大 10 メッセージ（system 除く）を保持
- DSL 生成成功後に履歴をルールベース要約に圧縮（LLM 再呼び出し不要）
- 圧縮後は直前の成功コンテキストのみを保持

### Normalizer（`dsl/normalizer.py`）

| 変換 | 内容 |
|------|------|
| `range(1, 6)` → `[1.0, 2.0, 3.0, 4.0, 5.0]` | ASTValidator 前に展開。展開後 200 要素超でエラー |
| `int` リテラル → `float` | `1` → `1.0`（DSL は数値をすべて float として扱う）|

### Explain モード（`_ExplainDialog`）

`[Explain Current DSL]` ボタンがモーダルダイアログを開き、LLM に日本語での説明を要求する。
チャット履歴とは完全分離（専用 System Prompt `EXPLAIN_HEADER`）。
対象 DSL は AI Assist タブのプレビュー、または Script タブのテキストをフォールバックで使用。

### 依存関係

`requests` パッケージが必要（`pip install requests`）。
`requests` が未インストールの場合、接続テスト・生成ともにエラーメッセージを表示する（クラッシュしない）。

---

## 既存バックエンドへの変更

基本的に**変更しない**。スケジューラ層がアダプターとして完了条件の判定を担う。

推奨追加（任意）：
- `LakeShore335Backend.get_current_temperature() -> float`：`get_data()[-1].temp_a_k` のショートカット

---

## 決定済み事項

| 事項 | 決定内容 |
|------|----------|
| 単位の表現方法 | named parameter（`unit="MPa"` など）を使う。Unit オブジェクト乗算は採用しない |
| 並列実行 | 許可しない。すべて直列 |
| エラーポリシー | デバイスエラー時は即時停止。将来的にメール通知などを追加 |
| for ループ内部表現 | `ForLoopAction` として保持（展開しない） |
| タイムライン UI の基底 | `QTreeWidget`（ループのネスト表示のため） |
| ステージ compound のプリセット読み出し元 | global Positions。初期値は `stage_settings.json` から取得する |
| follow パラメータのプリセット読み出し元 | `apps/exp_scheduler/__localdata/scheduler_presets.json`（新規） |
| リファレンス画像の統一方式 | 画像ファイルパス。デフォルト `__localdata/reference_frame.png` |
| シーケンス実行中のウィンドウ排他 | 開始時に全サブウィンドウを close()、終了時に復元 |
| カメラの DeviceContext への含有 | 含めない。各 Action が必要時に自分で `VideoCapture` を開く |
| `follow_sample_position` の終了条件 | `start_following()` / `stop_following()` ペアで任意のタイミングに対応。`follow_sample_position(duration=...)` は固定時間の糖衣構文として残す |
| 追従バックグラウンドスレッド | `SequenceRunner` が `_follow_thread` として管理。`start_logging` / `stop_logging` と同じ位置づけ（並列ステップ実行ではない）|

---

## 実行前検証（`validator/pre_validator.py`）

シーケンス実行ボタンを押したとき、**Runner を起動する前に** シーケンス全体を静的解析し、
予測可能なエラーをまとめてユーザーに提示する。
エラーが1件でもあれば実行を拒否する（警告のみのものは確認ダイアログ）。
Run 時の警告確認ダイアログも Validate の結果表示と同じ基準で、ループ反復間の
同一警告を1行にまとめ、発生件数と対象ステップ番号（最大5件、以降は省略）を表示する。
診断コード・検証段階・ソース行・アクション位置・本文が異なる警告は別々に表示する。

`validator/pre_validator.py` に検証項目を追加したときは、`validator/VALIDATOR.md` にも追加する。
記述は簡潔な日本語とし、主としてチェック対象となる装置ごとにまとめ、Markdown の番号付き箇条書きはすべて `1.` で始める。

### 検証の種類

| 種別 | 内容 | 結果 |
|------|------|------|
| **接続チェック** | 使用するデバイスが接続されているか | エラー（実行不可） |
| **準備状態チェック** | デバイスが操作可能な状態か | エラー（実行不可） |
| **設定ファイルチェック** | 必要な JSON / 画像ファイルが存在するか | エラー（実行不可） |
| **構造チェック** | start/stop の対応など論理的整合性 | エラー（実行不可） |
| **警告** | 推奨されないが実行は可能な状態 | 警告ダイアログ（続行可） |

### 操作別チェック一覧

#### Stage（Primitive）

| 操作 | チェック内容 | 種別 |
|------|------------|------|
| 全ステージ操作 | `controller is not None` | 接続 |
| 全ステージ操作 | `isinstance(controller, PM16CControllerSim)` であれば「シミュレーションモードで実行中」と警告 | 警告 |
| `move_absolute` / `move_relative` | シーケンス開始前にステージが停止中（`get_is_moving() == False`） | 準備状態 |

#### Stage Compound

| 操作 | チェック内容 | 種別 |
|------|------------|------|
| `microscope_out_and_fpd_in` | global Positions の Ch8 OUT / Ch9 IN を展開し、移動制約を検証する | 共通設定 |
| `fpd_out_and_microscope_in` | global Positions の Ch9 OUT / Ch8 In を展開し、移動制約を検証する | 共通設定 |

#### PACE5000

| 操作 | チェック内容 | 種別 |
|------|------------|------|
| 全 PACE5000 操作 | `pace5000_backend is not None and pace5000_backend._is_connected` | 接続 |

#### LakeShore 335

| 操作 | チェック内容 | 種別 |
|------|------------|------|
| 全 LakeShore 操作 | `lakeshore_backend is not None and lakeshore_backend.is_connected` | 接続 |
| `wait_temperature` | `lakeshore_backend.get_data()` が空でないか（最低1回の読み取りが済んでいるか） | 準備状態 |

#### Rad-icon 2022

| 操作 | チェック内容 | 種別 |
|------|------------|------|
| `take_xrd` / `take_dark` | `radicon_backend is not None` | 接続 |

#### Camera / Follow

| 操作 | チェック内容 | 種別 |
|------|------------|------|
| `save_reference_image` / `start_following` / `follow_sample_position` | カメラインデックス `camera_index` で `cv2.VideoCapture(idx).isOpened()` → 接続確認して即 release | 接続 |
| `start_following` / `follow_sample_position` | `apps/interactive_camera/calibration.json` が存在し、`matrix_inv` キーを持つか | 設定ファイル |
| `start_following` / `follow_sample_position` | `reference_path` が指定されていればその画像ファイルが存在するか；省略時は `__localdata/reference_frame.png` が存在するか | 設定ファイル |

#### 構造チェック（シーケンス全体を走査）

| チェック内容 | 種別 |
|------------|------|
| `stop_following` がシーケンス内で `start_following` よりも前に現れていないか | 構造 |
| `start_following` が連続して2回呼ばれていないか（unpaired） | 構造 |
| `start_following` に対応する `stop_following` が存在するか（なければ警告：シーケンス終了後も追従が残る） | 警告 |
| `start_logging` が連続して2回呼ばれていないか | 構造 |
| `stop_logging` が `start_logging` より前に呼ばれていないか | 構造 |

#### 汎用

| 操作 | チェック内容 | 種別 |
|------|------------|------|
| `start_logging(devices=[...])` | リスト内の各デバイス名に対応するバックエンドが接続済みか（`"pace5000"`, `"lakeshore"` など） | 接続 |
| `wait` / `log_message` / `stop_logging` / `stop_following` | チェック不要 | — |

### 実装メモ

```python
@dataclass
class PreCheckResult:
    errors:   list[str]   # 実行を阻止するエラー
    warnings: list[str]   # 警告（確認後続行可）

class PreValidator:
    def validate(self, sequence: Sequence, ctx: DeviceContext) -> PreCheckResult:
        errors, warnings = [], []
        used_actions = self._collect_all_actions(sequence)  # ForLoopAction を再帰展開

        # 接続チェック
        if any(isinstance(a, StageAction | MicroscopeOutFpdInAction | ...)
               for a in used_actions):
            if ctx.controller is None:
                errors.append("Stage controller not connected")
            elif isinstance(ctx.controller, PM16CControllerSim):
                warnings.append("Stage is in simulation mode")
        # ... 以下同様 ...

        # 設定ファイルチェック
        for a in used_actions:
            if isinstance(a, StartFollowingAction | FollowSampleAction):
                cal_path = Path("apps/interactive_camera/calibration.json")
                if not cal_path.exists():
                    errors.append("calibration.json not found")
                else:
                    data = json.loads(cal_path.read_text())
                    if "matrix_inv" not in data:
                        errors.append("calibration.json has no 'matrix_inv' key")
                # reference image
                ref = a.reference_path or "__localdata/reference_frame.png"
                if not Path(ref).exists():
                    errors.append(f"Reference image not found: {ref}")

        # 構造チェック
        errors.extend(self._check_follow_pairing(sequence))
        errors.extend(self._check_logging_pairing(sequence))

        return PreCheckResult(errors=errors, warnings=warnings)
```

- 全エラーを収集してから一括表示する（最初のエラーで止めない）
- `ForLoopAction` の body も再帰的に走査する
- 検証は必ず Runner 起動前に実行し、エラーがあれば Runner を起動しない

---

## 実装順序（推奨）

1. `device_context.py` + `actions.py` + `sequence.py`（データ層）
2. `runner.py`（実行エンジン）
3. `validator/pre_validator.py`（実行前検証）
4. `main.py` への統合（`_btn_to_open_fn` / `close_all_sub_windows` / `restore_sub_windows` 追加）
5. `ui/scheduler_window.py` + `ui/timeline_widget.py` + `ui/step_editor.py`（Mode 1 UI）
   - Sample Positions パネルと参照画像を撮影する小ウィンドウはこの段階で実装
6. `dsl/`（Mode 2 パーサー・バリデータ・API）
7. `ui/dsl_editor.py`（Mode 2 UI）
8. Compound Actions（`MicroscopeOutFpdInAction` / `FpdOutMicroscopeInAction` / `SaveReferenceImageAction` / `FollowSampleAction`）
9. `ui/llm_panel.py`（LLM スタブ → 将来実装）
10. Visual Editor での for ループ編集（Phase 2、上記セクション参照）：
    `ui/step_editor.py`（`available_loop_vars` 対応・`_val_or_var`）→
    `ui/for_loop_editor.py`（`ForLoopEditorDialog` 新規）→
    `ui/timeline_widget.py`（`+ Add Loop` / コンテキスト対応ボタン / `get_sequence()` 再構築）→
    `validator/pre_validator.py`（`_check_undefined_loop_vars` / 空ループ本体チェック）

## XRD データのマスター CSV

`take_xrd(save=True)` で TIFF を保存できたとき、その TIFF と同じディレクトリの
`<Run name>_xrd_master.csv` に 1 画像につき 1 行を追記する。既存ファイルは同じ列構成なら
追記し、異なる列構成なら撮影ステップをエラーにして既存データを変更しない。
`save=False`、撮影失敗、TIFF 保存失敗の場合は行を追加しない。

列は `start_time`, `end_time`, `xrd_file`, `Ch3_pulse`, `Ch4_pulse`,
`Ch5_pulse`, `Ch7_pulse`, `Ch9_pulse`, `pressure_start_MPa`,
`pressure_end_MPa`, `temperature_a_start_K`, `temperature_b_start_K`,
`temperature_a_end_K`, `temperature_b_end_K`, `temperature_a_mean_K`,
`temperature_b_mean_K`。時刻はローカル時刻の ISO 8601 形式（ミリ秒精度）。
Ch の値は撮影開始前のパルス位置。PACE5000 と LakeShore335 の値は接続中の
バックエンドが保持する最新の読み値を使い、未接続または読み値がない場合は
空欄にする。平均温度は各チャンネルの開始値と終了値の算術平均とし、どちらか
一方でも欠けた場合は空欄とする。オシレーション撮影では、終了時の計測器値を
Ch11 の安全な停止・原点復帰の後に読むため、`end_time` より後の最新値になる
ことがある。

## IPAnalyzer 一括解析マクロ（`ipa_macro.py`）

`<Run name>_xrd_master.csv` に行を追記した直後に、同じ `XRD/` ディレクトリへ
`<Run name>_IPAnalyzer_analysis_macro.mcr` を丸ごと書き直す（一時ファイル
経由で置換、CRLF、UTF-8）。生成に失敗しても `<Run name>_ops.log` に記録するだけで撮影は止めない。

ファイル名は suffix 規則から組み立て直さず、`<Run name>_xrd_master.csv` の `xrd_file` を撮影順に
文字列リスト `FILES` として埋め込む（現存する画像のみ。各行末に時刻・P・T のコメント）。
2 行目は `# Developer: Hiroki Kobayashi (UTokyo, 2026)`。`FILES` が長くなっても
編集箇所が上に残るよう、セクション順は settings → processing → images → run とする。
settings は `SAVE_PROFILE` / `PROFILE_FORMAT`（GSAS・CSV・TSV・PDI）/ `ASK_OUTPUT_DIR` /
`SEND_TO_PDINDEXER` / `FIND_CENTER` / `FIND_SPOTS`（IPA の
`Profile.MaskSpotsBeforeGetProfile`。旧名 `FindSpotsBeforeGetProfile` は現行 IPA に無い）/
`READ_MASK`（`IntegralProperty.ReadMask` を各画像の読込後に適用）。画像フォルダは
実行時にダイアログで選ぶので、解析用 PC へコピーしてもそのまま使える。
既存の run には `python -m apps.exp_scheduler.ipa_macro <run>/XRD` で生成できる。

## データ保存・ログ仕様（`log_manager.py`）

すべての実行成果物（XRD・ルビースペクトル・写真・Instant 1D・集計CSV・
IPAnalyzerマクロ・ログJSON/CSV/log・実行表PDF）は Run name を先頭に付ける。
例: `sample_XRD_<suffix>_2x2.tif`, `sample_spectrum_<Ruby name>_<suffix>_attempt_01.npz`,
`sample_snapshot_<日時>.png`, `sample_xrd_master.csv`, `sample_ops.log`。
フォルダーに付加する日時はprefixに含めない。既存suffix・連番の選択と算出・
binning・attempt・重複回避の規則は維持する。追跡用参照画像は対象外。
Run name は前後空白を除去し空欄なら `run`。ドットやUnicodeは維持する。
Windows禁止文字・予約名・末尾ドット・UTF-16で80単位を超える名前は装置操作前に拒否する。
`log/metadata` のJSONに `run_name` を記録する。マクロ再生成は新CSV名と旧固定名に対応する。


1 回のシーケンス実行で保存されるデータはすべて、単一の **実行ディレクトリ**
`<Data directory>/<Run name>_<YYYYMMDD_HHMMSS>/` の下に置き、実行ごとに
データが散逸しないようにする。Data directory は Logging パネルで指定し、空欄なら
`apps/exp_scheduler/__localdata/runs/` を使う。実行ディレクトリの下にデータの
種類ごとのサブディレクトリを置く（`log/` は開始時に作成し、他は最初に保存する
ときに作成する）。

```
<Data directory>/run_001_<YYYYMMDD_HHMMSS>/
├── XRD/              # take_xrd の TIFF、xrd_master.csv、IPAnalyzer マクロ、Instant 1D の自動保存
├── spectrum/         # take_spectrum の .npz / .csv / .png、ruby_master_all_files.csv、ruby_master_summary.csv
├── photo/            # save_snapshot の PNG
└── log/
    ├── <Run name>_sequence.json     # Save Sequence と同じ形式。開始時の設定を含み、そのまま Load Sequence で読み込める
    ├── <Run name>_metadata.json     # 実行シーケンスJSON・GlobalLimits・デバイスリスト（一度だけ書き込み）
    ├── <Run name>_conditions.csv    # 科学データ：T/P/ステージポジション/XRDファイル名の時系列
    ├── <Run name>_ops.log           # 操作監査ログ：全コマンドとイベントのテキスト記録
    └── <Run name>_run_log.pdf       # 実行ログ表の印刷用 PDF（終了時に GUI から保存）
```

保存先をステップ単位や Global Settings で個別に指定する機能（旧 `save_dir`、
`snapshot_save_dir`）は廃止した。DSL で `save_dir=` を書くと
`dsl.unknown_argument` になる。旧形式のシーケンス JSON に `save_dir` が
含まれていても読み込みは可能で、その値は無視される。`save_reference_image` の
`path` は追跡用参照画像の保存先であり、実行データではないため対象外。

シーケンス開始時、装置操作より前に `log/<Run name>_sequence.json` を保存する。保存できない場合は
実行を開始せず、エラーを表示する。同じ秒に複数回開始した場合は実行ディレクトリ名に
連番を付け、前回のファイルを上書きしない。

### `<Run name>_conditions.csv` の列

| 列 | 内容 |
|----|------|
| `timestamp` | ISO 8601（ミリ秒精度） |
| `elapsed_s` | シーケンス開始からの経過秒 |
| `event_type` | `start` / `periodic` / `xrd_taken` / `pressure_reached` / `temperature_reached` / `user_log` / `error` / `stop` / `logging_stopped` |
| `step_index` | ステップ番号（フラットインデックス） |
| `Tset_K` | LakeShore 目標設定温度（K、ランプ前の最終値）、未接続または `devices` 外なら空欄 |
| `TA_K` | LakeShore Ch A 温度（K）、同上 |
| `TB_K` | LakeShore Ch B 温度（K）、同上 |
| `P_MPa` | PACE5000 圧力（MPa）、同上 |
| `Ch3_pulse` … `Ch9_pulse` | ステージ現在位置（パルス）。Ch3/4/5（試料 XYZ）、Ch6/7（顕微鏡位置）、Ch8（顕微鏡）、Ch9（検出器） |
| `xrd_file` | 保存した XRD ファイル名（`take_xrd()` 時のみ） |
| `note` | 補足テキスト |

書き込みタイミング：バックグラウンドスレッドが N 秒ごとに `periodic` 行を書く（デフォルト 30 s。`scheduler_presets.json` の `logging.science_poll_interval_s` で変更可）。加えて、各イベント（XRD 撮影・T/P 安定完了・`log_message()` 等）の発生時に即時書き込みされる。

### `<Run name>_ops.log` の書式

```
2026-07-02 10:30:00.123 [SEQ:START] run_001_20260702_103000
2026-07-02 10:30:00.124 [STEP #0000 START] Set temperature 300.0 K ramp 5.0 K/min
2026-07-02 10:30:00.125 [LAKESHORE] set_ramp_parameter(rate=5.0000 K/min, enable=True)
2026-07-02 10:30:00.326 [LAKESHORE] ramp rate verified → 5.0000 K/min
2026-07-02 10:30:00.327 [LAKESHORE] set_setpoint(300.00 K)
2026-07-02 10:30:00.328 [STEP #0000 DONE ] 0.20 s
...
2026-07-02 10:35:28.502 [STEP #0003 START] XRD 1000 ms save→scan
2026-07-02 10:35:28.503 [RADICON] capture_triggered(1000 ms)
2026-07-02 10:35:29.850 [RADICON] saved → scan_20260702_103528_2x2.tif
2026-07-02 10:35:29.851 [STEP #0003 DONE ] 1.35 s
...
2026-07-02 10:45:00.000 [LIMIT ERROR] Global limit exceeded on Ch4: +1.050 mm (limit +1.000 mm)
2026-07-02 10:45:00.001 [STAGE] normal_stop() ASSTP — global limit violation
2026-07-02 10:45:00.002 [SEQ:ABORT] Sequence aborted due to error
```

### 実装クラス

- `RunLogger`（`log_manager.py`）：3ファイルの開閉、バックグラウンドポーリングスレッド管理、`log_science()` / `log_ops()` を提供
- `SequenceRunner`（`runner.py`）：`self._logger = RunLogger(ctx)` として保持。`StartLoggingAction` で `start()`、`StopLoggingAction` または `run()` の `finally` で `stop()`

---

## 要確認事項

- Ch8およびCh9に関するソフトウェアリミッターは正しく効いているのか？
- ログの取り方についての検討
- XRDデータの保存先、補正の設定方法
- ✅ Ch3,4,5のglobal limitterを設定する（`GlobalLimits` dataclass、Limit パネル UI、`_check_global_limits()` 実装済み）
- ✅ ログの取り方についての検討（`log_manager.py` の `RunLogger` で実装済み。詳細は下記「ログ仕様」セクションを参照）
- LLMを用いたDSLの自動生成
- ✅ DAC oscillationの組み込み（`take_xrd` の `oscillate` オプションとして実装済み。詳細は「Rad-icon 2022」セクションを参照）
- シーケンス自体の保存と読み出し
- Follow sample positionのデフォルト値
- LimitのUIデザインの崩れ
- validateされていないとrunできないように。またvisual editingにもvalidatorをつける
- validatorのbug
- visual とDSLの即時反映
- ✅ Visual Editor から for ループ（変数利用ループ含む）を作成・編集できるようにする。
  仕様確定・実装済み（2026-07-15）：「Visual Editor での for ループ編集（Phase 2）」セクション参照。
  `ui/for_loop_editor.py`（新規）/ `ui/step_editor.py` の `_val_or_var` / `ui/timeline_widget.py` の
  `+ Add Loop` とコンテキスト対応ボタン / `actions.py` の `rename_loop_var_refs` /
  `validator/pre_validator.py` の `_check_undefined_loop_vars`・`_check_empty_loop_body`

### Interactive Camera Save Snapshot Addendum

- `save_snapshot()` waits for a new USB camera frame and saves it as `<run directory>/photo/snapshot_YYYYMMDD_HHMMSS_mmm.png`. It takes no arguments.
- With the launcher, `SequenceRunner` uses its already-running shared camera session; cleanup leaves that session open. Standalone scheduler use retains its local capture lifecycle.
- `GlobalCameraSettings` currently has no fields; a `global_camera` key in an older sequence JSON is ignored.

### Run Monitor panel (`ui/monitor_panel.py`)

The rightmost column of the scheduler window (separated from the Visual/Script tabs by a `QSplitter`) monitors a run:

- **Microscope** — live image with the Interactive Camera marks (`apps/interactive_camera/__localdata/shapes.json` and `laser_spot.json`, drawn by the shared `apps/interactive_camera/marks.py`). With the launcher, it reads the shared camera session before, during and after a run (unless a sequence explicitly selects another camera index). Standalone scheduler use retains these fallback sources:
  - idle: the open Interactive Camera window's `current_frame` and live marks; otherwise a placeholder. The panel never opens the camera while idle, so validation probes, the sample-positions dialog and Interactive Camera keep exclusive access;
  - running a sequence that uses the camera (camera steps or `take_spectrum`): `SequenceRunner.latest_camera_frame()`;
  - running a sequence without camera use: the panel opens camera 0 after `runner.started`, and `_on_runner_finished()` releases it (`run_finished()`) before restoring the sub-windows closed at run start. "Show live image" disables this.
- **X-ray shutter** — a one-line row under Microscope. Idle: a grey, dashed "not monitored (no sequence running)" placeholder that is never a position. During a run it shows IN (green) / OUT (red) / Unknown (amber), as in `tools/shutter_tool.py`, from `ctx.shutter` status-listener updates. When the runner manages the shutter (`only_open_during_xrd`) the panel only listens, since the runner queries it at once (a parallel first `get_status()` could race `ShutterController.connect()`); otherwise the panel queries once at run start (subscribing to STARS change events) and closes that connection in `run_finished()`.
- **PACE5000** — shown while `ctx.pace5000` is connected: current pressure, target/slew, pressure-vs-time plot (MPa; history kept by the panel, 1 h).
- **LakeShore 335** — shown while `ctx.lakeshore` is connected: Ch A/B, setpoint/heater/output, temperature plot from the backend's own buffer. "Clear Graph" only hides earlier points locally; it never clears the shared backend buffer.
- Both time plots use `_RectZoomViewBox`: the mouse wheel never zooms (it scrolls the panel), and a right-button drag zooms to the dragged rectangle. The zoom is held while new readings arrive (the PACE plot stops re-ranging itself) until the right-click menu's "View All" or "Clear Graph".
- **Sample pressure** — below the XRD row when Ruby Fluorescence Settings > Pressure Calculation is on. The plot selector offers **Time vs Sample P** (time on X, GPa on Y); while LakeShore 335 is connected it also offers **Sample P vs Sample T** (measured Ch B in K on X, GPa on Y). **Sample P vs Gas P** is always available (cached measured PACE5000 gas pressure in MPa on X, sample pressure in GPa on Y). Gas coordinates are captured after each ruby acquisition without device I/O; missing, disconnected or non-finite readings are omitted only from the gas plot. Multi-ruby points use the mean gas pressure when all contributing readings are available. Only accepted, valid ruby pressures are plotted. A `take_spectrum(all_positions=True)` step contributes one point: the arithmetic mean of its valid ruby pressures, using the last acquisition time; its temperature coordinate is the mean of the corresponding fresh Ch B readings when all contributing readings are available. Each ruby-guided compression measurement contributes a point. A new run clears the plot. The wheel is disabled, rectangle dragging zooms in, and the right-click menu offers Zoom Out and View All.

### FluoRaPressee spectrum acquisition

`take_spectrum(position_name="Default", all_positions=False, exposure_time_s=None,
save=True, prefix="spectrum", search_best_position_nearby=False,
search_when="always")` measures ruby fluorescence and saves quality-passed
acquired 1-D spectra from FluoRaPressée. `position_name` selects one of the
registered offsets. `exposure_time_s` defaults to Global Settings
when omitted; the global exposure default is 0.1 s. Each exposure must be
0.01–5 s inclusive. Saved spectra go to `<run directory>/spectrum/`.
Ruby Fluorescence Settings の File name suffix では、保存名に付ける Pgas / Tset /
TB / `YYYY-MM-DD-HH-MM-SS` / `HH-MM-SS` をチェックボックスで複数選択できる。
`GlobalSpectrumSettings.filename_suffixes` に保存し、ステップ単位の上書きはない。
順序と計測器値の取得条件は XRD と同じで、index は選択肢に含めない。既定値は
`YYYY-MM-DD-HH-MM-SS` のみ。NPZ / CSV / PNG は同じ stem を使い、
`<Run name>_spectrum_<Ruby name>[_<suffix>...]_attempt_<NN>` とする。同名のファイルが存在するときは
`_2`, `_3`…を付けて上書きを防ぐ。
計測器値の suffix は XRD と同じ桁数を使う。


ルビー名には **Set up sample positions…** で登録した位置の名前を使います。
全位置測定・自動加減圧でも各測定のルビー名が入ります。ファイル名内では
Windows禁止文字を `_` に置換し、前後の空白・ドットを除き、UTF-16で40単位までに
短縮します。空になる場合は `ruby` を使います。置換・短縮で同名になっても既存の
重複回避処理で上書きを防ぎます。NPZ・CSV・マスターCSVには元のルビー名を保持します。

### ルビー測定のマスター CSV

`take_spectrum` で NPZ とスペクトル CSV を保存できた試行ごとに、
同じ `spectrum/` ディレクトリの `<Run name>_ruby_master_all_files.csv` に 1 行追記する。
再試行で保存された低品質・飽和・フィット失敗の試行も記録し、`quality_outcome`
で区別する。`save=False` のときは品質基準を満たした試行だけを保存・記録する。
保存前に取得が失敗した場合は行を追加しない。
既存ファイルの列が異なる場合は追記せず、測定ステップをエラーにする。

XRD マスターの時刻、Ch3/4/5/7/9 パルス、開始・終了ガス圧、開始・終了・平均温度と
同じ列を持つ（`xrd_file` は `spectrum_file` に置き換える）。加えて `ruby_name`,
`attempt`, `quality_outcome`, `fit_r_squared`, `peak1_nm`, `peak1_error_nm`,
`peak2_nm`, `peak2_error_nm` を記録する。Peak1 は長波長側の R1 で、
波長・誤差はフィット結果が得られた場合のみ埋める。圧力計算が有効な場合は
`pressure_status`, `pressure_scale`, `pressure_GPa`, `pressure_error_GPa`,
`pressure_error_peak_GPa`, `pressure_error_scale_GPa`,
`lambda_0_nm`、さらに温度補正が有効な場合は `temperature_scale`,
`temperature_source`, `temperature_used_K`, `t0_K`, `lambda_0_corrected_nm`
を記録する。取得できなかった値は空欄にする。無効な圧力は数値が
返っていても測定値として扱わず、`pressure_status` で有効性を判定する。
時刻は各試行の取得開始・終了時刻とする。

`pressure_error_GPa` は FRP の `pressure_err_gpa`、`pressure_error_peak_GPa` と
`pressure_error_scale_GPa` は FRP が返す内訳 `pressure_err_peak_gpa`
（ピーク位置の誤差に由来。ルビーごとに独立）と `pressure_err_scale_gpa`
（圧力スケール係数の誤差に由来。同じスケールの全ルビーで共通）で、
`pressure_error_GPa` は両者の二乗和の平方根である。内訳を返さない FRP、
または一方でも有限な非負の数値でない場合は、内訳の 2 列をともに空欄にする
（圧力の有効性には影響しない）。

同じディレクトリの `<Run name>_ruby_master_summary.csv` は `take_spectrum`
の実行 1 回につき 1 行を記録する。`all_positions=True` の複数ルビーも 1 行に
まとめ、各ルビーについて品質判定 `passed`（飽和・フィット・R² 基準を通過）
となった最終試行のみを掲載する。`save=True` のときは再試行を含む全試行を
`<Run name>_ruby_master_all_files.csv` と各スペクトルファイルに残す。
取得試行のマスター行が 1 行も追加される前に失敗した実行には行を追加しない。

列順は共通情報・平均・ルビー別データとする。共通情報は
`sequence_start_time`, `sequence_end_time`, `step_index`,
`sequence_status` (`completed` / `failed` / `stopped`), `ruby_count`（採用した
ルビー数）。平均欄は `pressure_valid_count`, `pressure_mean_GPa`,
`pressure_mean_error_GPa`, `pressure_mean_error_peak_GPa`,
`pressure_mean_error_scale_GPa`,
`pressure_sd_GPa`（標本標準偏差。2 点未満なら空欄）, `peak1_mean_nm`,
`peak2_mean_nm`, `temperature_used_mean_K`。圧力平均・その不確かさ・標準偏差には
`pressure_status=valid` の有限値だけを用い、他の平均には採用試行の有限値だけを
用いる。値がなければ空欄とする。

平均圧力の不確かさは、各ルビーの誤差の内訳を伝播させて求める
（[utils/pressure_mean.py](../../utils/pressure_mean.py)）。n 個の有効なルビーについて
P̄ = ΣPᵢ / n、ピーク由来はルビー間で独立として
`pressure_mean_error_peak_GPa` = √(Σσ_peak,i²) / n、スケール由来は同じ圧力スケール内で
完全相関として `pressure_mean_error_scale_GPa` = √(Σ_g (Σ_{i∈g} σ_scale,i)²) / n
（g は `pressure_scale` が同じルビーの組。1 回の実行では全ルビーが同じスケールなので
Σσ_scale,i / n）、`pressure_mean_error_GPa` は両者の二乗和の平方根とする。完全相関の
扱いは係数 1 つのスケールでは厳密、係数が複数のスケールでは上限である。λ₀ と温度補正の
不確かさ、ルビー間のばらつき（標準偏差として別欄）は含めない。有効なルビーのうち
1 つでも内訳が空欄なら、不確かさの 3 列をすべて空欄にする。各ルビー欄は `ruby_01_`, `ruby_02_`…を
`<Run name>_ruby_master_all_files.csv` の全列に付けたもので、名前列だけ
`ruby_01_name` 等とする。登録済みルビーを名前順に並べ、同じ run directory 内では
列数と割当を固定する。単一位置の測定では他のルビーの測定欄を空欄にする。
途中終了時も取得試行が記録済みなら 1 行を書き、未採用位置の測定欄を
空欄にする。既存ファイルの列が異なる場合は追記せずエラーにする。

Global Settings の左側に常設の **Sample Positions** パネルを置き、位置追跡方式と位置登録用の小ウィンドウを提供する。参照画像の撮影・画像名の表示・プレビューは小ウィンドウ内で行う。
Follow Settings は Sample Positions の既存項目に続く内側のパネルに追跡・位置合わせ条件のみを表示し、Ruby Fluorescence Settings は測定条件の独立したパネルとする。
ルビー測定だけのシーケンスでも画像位置合わせの Ch4/Ch5 補正上限を設定できるよう、Follow Settings を表示する。
小ウィンドウは顕微鏡のライブ画像を表示し、次の手順で登録する。

ライブ画像には Interactive Camera で登録したレーザー位置を同じ白い円で表示する。
両方の追跡方式で `MarksFileCache` と `draw_laser_spot` を使用し、保存位置の変更は
次のフレームで反映する。描画は表示用コピーだけに行い、参照写真・画像解析には含めない。

1. コントローラ本体を手動操作して XRD 位置へ移動し、停止後に **Take a reference image here** を選ぶ。Ch3/4/5 の位置をその場で照会し、写真を保存して
   以後の画像認識・sample following の基準画像にする。保存済みの基準画像を
   再利用する場合は、その画像とライブ画像の一致（各軸 2 pixel 以内）を確認し、
   現在の Ch3/4/5 を XRD 位置として読み取る。この操作では写真とルビー差分を保持する。
2. コントローラ本体を手動操作してルビー位置へ移動する。
3. 位置名を入力して **Record current as ruby position** を押す。位置は画像として
   保存せず、XRD 基準との差分を Ch3/4/5 の整数パルスで記録する。同じ XRD 基準で
   複数の名前付きルビー位置を追加・削除できる。

小ウィンドウの **Manual sample movement** は IC と共通の
`apps/interactive_camera/manual_stage_moves.py` を使う。
Ch3/4/5 の整数パルス入力と ± ボタンによる相対移動、L/M/H 速度（既定 M）、
**Stop movement** を備える。クリック移動は画像上の右クリックメニュー
**Move here to:** から **Laser position**・**X-ray centre**・**Image centre** を選ぶ。
未登録のレーザー・X 線位置は選べず、左クリック・余白クリックやライブ画像のない状態では移動しない。
参照撮影ボタンは両方式で **Take a reference image here** とし、
類似度方式では保存済み画像との確認ボタンより先に表示する。
クリック移動には較正を要し、X 線位置へは登録時の画像寸法と Ch6/8 が一致する場合のみ動かす。Ch7 の変更は許可する。
移動はワーカーで motion lease を取得し、既存の移動制約・soft limit を適用する。
停止確認・LOC 復帰後に操作権を解放し、途中エラーは通常停止と停止確認を行う。
停止確認失敗時はコントローラの recovery-required 状態で新規移動を防ぐ。
移動中は撮影・位置登録・輪郭設定・Done を無効化し、終了要求は停止を要求して終了を拒否する。
停止後に再度閉じる。手動操作はシーケンスの Global Limits の対象外で、
コントローラ本体の LOCAL 操作と同じく位置登録の準備に使う。
位置照会は LOCAL モードでも可能である。
登録時はステージ停止を確認し、Ch3/4/5 をキャッシュではなく直接照会する。
小ウィンドウで新しい XRD 写真を撮ったときは旧ルビー差分を消去する。保存済み画像を
再確認した場合は、同じ基準画像のルビー差分を保持する。保存済み画像だけでは
撮影時の座標を推定できないため、ルビー登録前に画像照合または現在位置を XRD として
写真保存する操作を要求する。Ruby Finder は任意の補助ツールとする。

`global_spectrum.ruby_positions` は名前から `{ch3, ch4, ch5}` 差分への辞書。
`take_spectrum(position_name="Ruby A")` が測定位置を指定する。省略時は `Default`。
旧 `offset_ch4_pulse` / `offset_ch5_pulse` の単一位置設定は、Ch3 差分 0 の
`Default` として読み込む。旧 GUI の単一位置登録は廃止するが、保存済みの `Default` 位置は読み込める。

Visual Editor の Ruby position は登録済みの名前だけを選べるプルダウンとし、自由入力はできない。
登録位置がない場合はステップを追加できない。**Measure all registered ruby positions** は Add Step で
既定でチェック済みとし、ユーザーが明示的に外して単一位置を選ばない限り全ルビーを測定する。チェック時は
`take_spectrum(all_positions=True)` として保存し、実行開始時の登録位置を名前の昇順で測定する。
旧形式の `Default` も登録位置として含める。画像照合は最初の位置への移動前に一度だけ行い、
補正後の XRD 位置とガスケット中心補正を、最初のルビーへ移動する前の基準として保持する。
ガスケット方式では2個目以降の各ルビーへ移動する前に、現在位置で新しい画像による平均検出を行う。
検出に成功したら、現在の Ch4/Ch5 と検出中心からガスケット中心基準の次の絶対移動先を再計算する。
意図したルビー移動による画像変位を予測検索位置に反映し、検出から推定したドリフトには
Follow Settings の1回あたりの補正上限を適用する。基準位置へ戻す補正移動や追加 AF は行わない。
検出失敗（`runtime.gasket_detection_failed`）の場合のみ、最初の基準から次のルビー位置を計算する。
途中で検出に成功しても、この予備の基準は更新しない。ビーム位置・カメラ・通信・較正・停止などの
異常は代替計算で隠さず、従来の停止・エラー処理へ進む。最初の画像位置合わせに失敗した場合も従来どおり停止する。
Ch3 は各ルビーとも最初の XRD 合焦位置からの差分を使う。類似度方式とシミュレーションでは共通基準を使う。
各測定後は次のルビーへ直接移動し、全位置の測定後に一度だけ画像補正前の開始位置へ復帰する。
近傍探索による移動量を次のルビーの基準へ累積させない。各保存ファイルの `xrd_chN_pulse` と
`aligned_xrd_chN_pulse` は共通の開始位置と最初の補正後位置を保持し、`spectrum_chN_pulse` は実際の測定位置とする。
各移動先の計算に検出位置と最初の基準のどちらを使ったかは操作ログへ記録する。
次の位置への移動前と最後の復帰前に停止要求を確認する。追跡が動作中なら全位置の測定中は停止し、
全ての測定と復帰が成功してから再開する。途中の通常エラーでは移動済みなら共通の補正後 XRD 位置への
復帰を試みる。画像位置合わせの失敗、Stop/E-stop、ルビー圧の停止条件成立時は自動復帰しない。
事前検証では全位置のオフセット、移動制約、ソフトリミット、Global Limits を確認する。

The recorded XRD image is also used at execution time. The runner preserves
the current Ch3 position, including the result of any preceding autofocus,
matches the live camera frame against the image, and corrects Ch4/Ch5 through
the stored calibration. It does not restore the recorded reference Ch3 or run
an additional autofocus, including during gasket-detection recovery.
It rejects a low-confidence match, excessive correction or failure to
converge. The runner separately records the actual Ch3/4/5 XRD positions
before this alignment for the successful return. The corrected live
Ch3/4/5 position is the base for the ruby offset. A zero Ch3 offset preserves
the current focus; a non-zero Ch3 offset is added to that current position:

```
spectrum target = live XRD departure position + recorded offset
```

Validation and the Run gate check FRP status, EM Gain, 1-D mode and the
instrument-state token, then perform one real `POST /acquire` using the first
ruby step's exposure override and one accumulation. This can change FRP's
exposure setting; no stage motion or EM Gain write is made. The test reports
busy/409 conflicts before the sequence moves the stage. A second `GET /status`
after the EM Gain read confirms the state has stayed stable; a change between
the two status reads temporarily produces a warning and skips the test
acquisition. An HTTP 409 `state_token_mismatch` from the test acquisition
also temporarily produces a warning; other failures still block validation.
Before Run, the UI repeats these checks and asks for confirmation on warnings.
Successful test and runner acquisitions still require a fresh token in the
response. Runtime token checks remain enforced.
Simulation makes no FRP request.

The runner checks microscope mode and `GET /status`, then suspends an active
sample-follow session before motion. The sequence must put the stage in microscope mode with an
explicit `fpd_out_and_microscope_in()` step if it starts in XRD mode. A ruby
step in XRD or unrecognised optical mode is rejected before image alignment.
After image alignment the runner moves to the selected ruby offset. The stage
speed in Ruby Fluorescence Settings defaults to M and can be set to H or L. Nearby
search points use `POST /acquire`; the final measurement uses FRP
`POST /acquire/fit` with two peaks, descending x order and the entire
acquired range. Global Settings selects Moffat (default), Pseudo Voigt,
Gauss or Lorentz and a fit background of constant, linear (default),
quadratic or auto polynomial. The same background is sent to
`POST /acquire/pressure` when pressure calculation is enabled. Every request carries the instrument-state
token from the preceding successful response, the current exposure and the
accumulation count. A 409 state conflict ends the sequence as an error.

FRP's `saturated` response flag has priority. On saturation the runner halves
exposure and starts again with one accumulation, up to three halvings and not
below 0.01 s. For an unsaturated spectrum, the runner retries a failed fit or
a reported fit R² below the configurable global minimum (default 0.95). It
first doubles the detector's EM Gain, snapping to its supported increment and
stopping at the Global Settings maximum (default 10), or the per-step Maximum
EM Gain override when supplied. The current gain is read
before stage motion; a gain already above the configured maximum is rejected.
If EM Gain is unavailable, or the maximum has been reached, the runner
increments accumulations by one and repeats the final acquisition, increasing
total acquisition time without changing the exposure per accumulation. The global
maximum accumulation count defaults to four and the UI permits 1–10. Reaching
both retry limits without a successful fit meeting the R² threshold ends the sequence
with a visible error; there is no mid-sequence resume. The runner reads `GET
/hardware/camera/em-gain` and uses `PUT /hardware/camera/em-gain` to change
the setting. FRP must confirm the applied gain and return an updated
instrument-state token before the next acquisition. The last applied gain
remains set in FRP after the sequence. Saturation still takes priority and
halves exposure.

Each final acquisition attempt, including failures, saves `x`, `y_raw`,
`y`, fit metadata, quality outcome, R², EM Gain, exposure, accumulation count and
both stage positions to a distinct compressed NPZ file when `save=True`.
With `save=False`, only quality-passed attempts are saved; failures are still
logged. Nearby-search spectra are never saved. On success the runner
returns Ch3/4/5 to the absolute positions captured immediately before ruby
image alignment, verifies all three position readbacks, then resumes following.
An all-position measurement moves directly between rubies and returns only
after its final acquisition. In gasket mode, later ruby targets use a fresh
averaged detection at the current position, falling back only on detection
failure to the origin established before the first ruby. Ch3 and the saved
XRD departure positions retain the initial basis throughout the batch.
If a readback differs, the sequence ends with an error. The NPZ records those positions as
`xrd_chN_pulse` and the post-alignment positions as `aligned_xrd_chN_pulse`.
On ordinary acquisition failure the existing best-effort return to the
post-alignment position remains; an alignment failure before the ruby
excursion is terminal without an added return. Stop/E-stop never starts
automatic return motion. ROI and calibration are unchanged.

With `search_best_position_nearby=True`, `search_when="always"` scans around
the named ruby position before the final fitted exposure. This is also the
meaning of existing saved sequences that only contain the search boolean.
Ruby Fluorescence Settings contains five groups: **Exposure and saving**
(exposure, filename suffixes, EM Gain and accumulation limits), **Fitting and
quality** (fit function, background and minimum R²), **Nearby search**,
**Stage movement** (speed, default M, and settle time), and **Pressure Calculation**.
Global nearby search defaults to enabled with `search_when="on_low_quality"`.
When disabled, its timing, axis selections, ranges and step inputs are greyed
out without clearing their values. Saved explicit settings are restored.
Ruby Fluorescence Settings also stores default nearby-search enablement,
timing, axes, full ranges and per-channel steps. `use_global_search=True` in either ruby step
uses those defaults; otherwise the step's own search fields apply. Old saved
steps load with `use_global_search=False` and retain their original search
behaviour. The Visual Add Step form exposes the same choice for ordinary ruby
measurement and ruby-guided compression. New ordinary ruby steps and all four
ruby-guided pressure steps default to
`use_global_search=True`; editing a saved step keeps its stored choice.
With `search_when="on_low_quality"`, the step first acquires a fitted
spectrum at the registered ruby position. If the fit fails or its R² is below the
global threshold, it scans once, moves to the strongest point and starts
quality-controlled final acquisitions there with one accumulation. If the
initial spectrum passes, it is the final result and no grid scan is made.
Saturation is handled by exposure halving before this quality decision.
After the one grid scan, further fit failures use the bounded EM Gain and
accumulation retries without repeating the grid. The initial spectrum and
subsequent final attempts are saved separately when `save=True`; with
`save=False`, only the quality-passed attempt is saved.
`search_channels=(4, 5)` is the
default; any nonempty subset of Ch3/Ch4/Ch5 can be selected. Each channel has
its own full-width `search_range_chN_um` (default 10 µm, ±5 µm) and
`search_step_chN_um` (default 2 µm in legacy steps; the UI uses 1.98 µm,
18 pulses, for Ch5). Add Step and Ruby Fluorescence Settings edit each step
as an integer pulse count and show the corresponding width in µm: Ch3/Ch4
use 2 µm/pulse and Ch5 uses 0.11 µm/pulse. Existing saved values that are
not pulse multiples snap to the nearest pulse when edited in the UI.
The runner rounds grid points to whole motor pulses and
removes duplicates, includes the nominal position, and limits the Cartesian
grid to 512 acquisitions. At each point it sums the processed spectrum `y`,
moves to the largest-intensity point (nearest the nominal position on ties),
then makes a separate final acquisition there. The compressed NPZ contains
the grid pulse positions, intensities, nominal and selected positions.

After a nearby search, an accepted final spectrum updates a runner-owned
Ch3/Ch4/Ch5 offset for that ruby name: `new_offset = used_offset + best_target
- nominal_target`. All later ruby measurements in the same run share it,
including all-position measurements, loop iterations and ruby-guided
compression/decompression. Later searches centre on this updated position;
steps with search disabled also use it. The original offset origin is
preserved, so fresh image alignment and gasket-centre shifts still apply.
Failed or interrupted acquisitions do not update it. Invalid pressure
results do not update it; an accepted spectrum with a temperature-range
warning can still update the position. Every updated target and search grid
passes the existing runtime movement and global-limit checks before ruby
motion. Preflight still uses the registered offsets because future search
results are unknown. Offset changes are recorded in `<Run name>_ops.log`, remain local
to the runner thread, and are cleared at the start of each run. Registered
positions, GUI settings and sequence JSON are not changed.

Each saved attempt writes three files with the same stem
(`{prefix}_{stamp}_attempt_NN`), built by `spectrum_export.py`:
`.csv` (primary spectrum file; `#` header lines carry the acquisition
conditions, R² and FRP's fitted `PeakN`/`WidthN` values, followed by columns
`x, y_raw, y, x_fit, y_fit, y_baseline`, where the fit columns are padded when
FRP's fit grid is shorter), `.png` (matplotlib Agg plot of the spectrum, fit,
baseline and peak positions, with the fit summary) and `.npz` (full archive,
kept for compatibility). The timeline shows the CSV path. A PNG plotting
failure is logged and does not stop the sequence; CSV/NPZ write failures do. Runtime
stage moves obey the same motion lease, inter-channel constraints, soft
limits, per-command movement constraints and global Ch3/4/5 limits as other
stage operations. The runner checks every target against soft limits before
the first ruby move. Preflight validates the grid parameters and the extent of
each selected axis.

The FluoRaPressee PC's IP address and API key are configured app-wide under
Settings > Online spectrometer (HTTP port 8765) and shared with Ruby Finder.
They are stored in the ignored local settings directory. The API key is never
copied into scheduler settings, sequence JSON, spectrum files or logs.
In simulation mode no network request or camera alignment is made, but the
Ch3/Ch4/Ch5 excursion and return still run against `PM16CControllerSim`.

#### Ruby pressure calculation (optional)

**Ruby Fluorescence Settings > Pressure Calculation** turns it on. When it is
on, the final fitted acquisition (every attempt of the R²/saturation/EM-gain
retry loop) uses FRP `POST /acquire/pressure` instead of `/acquire/fit`, and
FRP calculates the pressure. The nearby search still uses `POST /acquire`.
Logic lives in `ruby_pressure.py` (Qt-free); the scale keys there mirror
FRP's `PressureCalculator.PRESSURE_SCALES["ruby"]` / `TEMPERATURE_SCALES["ruby"]`
and must be updated when FRP adds a scale (FRP returns `pressure_gpa: null`
for an unknown key rather than an error).

Settings stored in `global_spectrum` (sequence JSON and window preferences):

| key | meaning |
|---|---|
| `pressure_enabled` | default false; old files load as off |
| `pressure_scale` | FRP pressure-scale key. No default: empty blocks validation |
| `temperature_correction_enabled` | λ₀ temperature correction on/off |
| `temperature_scale` | FRP temperature-scale key (required when correction is on) |
| `temperature_source` | `lakeshore_b` (measured Ch B) or `manual` |
| `manual_temperature_k` | used only with `manual` |
| `temperature_max_age_s` | maximum age of the LakeShore Ch B poll (default 10 s) |
| `ruby_references` | `{name: {lambda_0_nm, t0_k}}`, keyed like `ruby_positions` |

Each named ruby has its own zero-pressure λ₀ and the temperature T₀ at which
it was measured, entered in **Zero-pressure references (λ₀, T₀)…**. There is
no fallback to another ruby's λ₀. References are dropped when their ruby
position is removed or the positions are cleared. A sequence without λ₀ still
runs `take_spectrum`; only a pressure-enabled run is stopped
(`static.spectrum.pressure_reference_missing`). With correction off the
temperature widgets are disabled and T₀ is not required.

Request fields: `sensor="ruby"`, `pressure_scale`, `zero_pressure_peak=λ₀`,
`pressure_peak_index=1` (with `peak_sort_order="x_desc"` Peak1 is R1), and with
correction `temperature_correction={enabled, scale, current_t, t0=T₀,
zero_pressure_peak_at_t0=λ₀}`. `current_t` is the LakeShore Ch B reading taken
immediately before each final acquisition; it must be connected, finite and
no older than `temperature_max_age_s`. The setpoint is never used. With
correction off the Ch B reading is still recorded when available.

Checks before stage motion: settings and references (also in PreValidator),
the temperature reading when correction is on, and FRP `GET /status` (1-D ROI
mode, calibration applied, wavelength unit), because `/acquire/pressure`
rejects an uncalibrated axis only after the acquisition. After a spectrum
passes the existing quality checks the response must also have
`x_axis.unit == "nm"`, a finite `pressure_gpa`, a finite Peak1 inside the
acquired range that is the longer-wavelength line of the doublet, and a
corrected λ₀ within 5 nm of the registered λ₀. Any failure saves the attempt and
ends the step (`runtime.spectrum_pressure_invalid`); the stage then returns to the
XRD position under the usual rules (no new motion after Stop). A non-null
`temperature_warning` (outside the correction model's range) is not a
failure of the step, but the result is `temperature_out_of_range`: the
spectrum and the returned number are kept, a warning is logged, and the value
is not reported as a measured pressure.

Saved per final attempt: NPZ fields `pressure_*`/`temperature_*`
(`pressure_status`, `pressure_lambda_0_nm`, `pressure_t0_k`,
`pressure_measured_temperature_k`/`_timestamp`/`_age_s`, `pressure_scale`,
`temperature_scale`, `pressure_peak_nm`, `pressure_gpa`, `pressure_err_gpa`,
`pressure_err_peak_gpa`, `pressure_err_scale_gpa`,
`pressure_zero_pressure_peak_at_current_t_nm`, `temperature_warning`, …) plus
`pressure_json` and `pressure_request_json`; the same values as
`pressure.*` CSV header lines; a footer below the PNG plot with pressure,
pressure scale, temperature used, correction scale and λ₀(T₀) → λ₀(T); an
`<Run name>_ops.log` JSON line per attempt; and `key=value` pairs in the conditions.csv
note of `spectrum_taken`. The API key is never written.

#### Optional sequence stop at a ruby-pressure target

`take_spectrum(stop_pressure_target_gpa=1.0, stop_pressure_tolerance_gpa=0.1)`
stops a rising-pressure sequence when the first valid ruby result is at least
`target - tolerance` (0.9 GPa in this example). A result above the upper edge
also stops the sequence. The option is off for old steps and requires ruby
pressure calculation and a valid per-position reference. Only a quality-passed
result with `pressure_status=valid` can trigger it. The target must be finite
and positive; tolerance must be finite, non-negative and below the target.

This is intended for a stepwise PACE5000 loop with `wait_pressure()` before
each ruby measurement. On a match the runner records the spectrum and reason,
then ends the sequence at the ruby position without starting an XRD-position
return, another ruby position, sample following or any later loop iteration.
PACE5000 stays in Control mode at the last commanded gas-pressure setpoint;
the scheduler sends no further PACE5000 command. The user is responsible for
the subsequent pressure state. Because ruby measurements are discrete, this
condition is not a continuous pressure limit and cannot guarantee stopping
at the exact threshold.

The ordinary `take_spectrum` Add/Edit Step form has two groups, in order:
**Ruby measurement settings** (file saving, ruby selection, all-position
measurement, exposure, maximum EM Gain and nearby search) and
**Pressure-based sequence stop** (stop enablement, target pressure, tolerance
and its explanatory note). This grouping preserves values, validation and
execution.

#### Compress to target pressure using ruby

The Add/Edit Step forms for all four ruby-guided pressure actions group
their fields, in order, into **Target sample pressure** (target, or relative
change and sample-pressure limit), **PACE5000 settings** (gas increment,
unit, stabilisation duration, gas-pressure limit, slew rate and arrival
tolerance), and **ruby measurement settings** (file saving, ruby position,
exposure, maximum EM Gain and nearby search). Grouping changes only the
layout; values, validation and execution are unchanged.

ルビーを用いた圧力制御4コマンド（絶対圧／相対圧の加圧・減圧）では、品質基準
（フィット成功・飽和なし・R²）を満たしたスペクトルのNPZ・CSV・PNGを常に保存します。
**Save spectra that fail quality checks too**（DSLの `save=True`）をONにすると、
基準未達の試行も保存します。近傍探索の各点のスペクトルは保存しません。
マスターCSVには保存した試行を記録します。チェックの既定値は圧力制御ではOFF、
通常の `take_spectrum()` ではONです。JSON・DSLの `save` の名前と真偽値は維持し、
保存済みの `save=False` も「基準を満たしたスペクトルのみ保存」の意味になります。


Visual Editor > Add Step > PACE5000 offers **Compress to target pressure using
ruby**. It requires microscope mode, PACE5000 Control mode, Ruby Fluorescence
Pressure Calculation, and one selected registered ruby position. The ruby
controls in Add Step are shared with `take_spectrum`: file saving, exposure
(global or per-step), maximum EM Gain (global or per-step), nearby search,
search timing, axes and ranges. Its own fields are target sample pressure
(GPa), gas pressure increment and maximum allowed gas pressure (MPa or Bar;
Add Step defaults to 5.5 MPa for absolute and relative compression),
stabilisation duration (s), optional slew-rate override, and arrival
tolerance. With no rate override, the current PACE5000 slew rate is read and
reapplied through `set_pressure_with_ramp()`; an override uses the same
verified rate-then-setpoint command path as `set_pressure`.
Inside a Visual Editor `for` loop, Target sample pressure can use the loop
variable. Sequence JSON stores it as `target_sample_pressure_gpa_var`; DSL
renders a bare variable name. Preflight checks every iteration's target, and
the runner resolves and checks the value before accessing PACE5000.

The runner first measures the selected ruby with the existing image
alignment, search, fit, quality, gain, and pressure-calculation logic. The
accepted exposure is reused for later measurements; the applied FRP EM Gain
remains in FRP. If pressure already reaches the target, no gas command is
sent. That compression step completes normally and the scheduler proceeds to
the following step, including an XRD measurement or a later compression with
a higher sample-pressure target. Otherwise each iteration caps the next
setpoint at the configured gas maximum, issues one pressure increment, waits
for PACE5000 to report stable
arrival at that setpoint, then waits the requested stabilisation duration.
Before the first ruby measurement, the runner also waits for stable arrival at
the existing PACE5000 setpoint. Preflight rejects a zero starting gas setpoint
for all four ruby-guided pressure actions, including a zero setpoint from a
preceding action or loop iteration, even after an explicit arrival wait.
Residual gas pressure can make zero unreachable. Keep initial ruby/XRD
measurements in Measure mode, then set a reachable positive gas pressure,
enable Control mode and wait for arrival before ruby-guided pressure changes.
No hardware-specific minimum positive pressure is assumed.
Arrival waits have no timeout and continue
until the operator stops the sequence. Preflight checks the selected ruby
settings, microscope and Control modes, the current and preceding setpoints,
measured gas pressure, slew rate, and that the allowed gas maximum is strictly
below the current positive source pressure. A plan needing more than 1000
increments to reach the gas limit triggers a warning.

For all four absolute/relative ruby-guided compression/decompression actions,
an unknown final gas setpoint from a preceding ruby-guided action does not
itself trigger a warning when the gas-pressure limit is valid. This includes
repeated actions and loop iterations. Each action's live starting setpoint
is still checked against its own gas-pressure limit at runtime.

The runner reads back
the PACE5000 mode, unit, setpoint, measured pressure and source pressure before
and after pressure changes and ruby measurements; an unexpected change ends
the sequence with an error.
The stage remains at ruby during gas changes. Before the next acquisition it
returns to the recorded XRD departure position, repeats the existing XRD
image alignment and ruby offset move, then measures the same ruby. On a
quality-passed, valid ruby pressure at or above the target, it returns to
the recorded XRD position and completes. If the gas maximum is reached
without meeting the sample target, it makes the same best-effort XRD return
as an ordinary ruby acquisition failure and ends the sequence with an error.
On successful completion, `<Run name>_conditions.csv` records one `compression_reached`
event. Its `note` contains `gas_setpoint_mpa`, `sample_pressure_gpa` and
`target_sample_pressure_gpa`, including when the initial ruby measurement
already exceeds the target and no increment is made. JSON and DSL input
reject Boolean values in numeric compression fields before conversion.
Operator Stop/E-stop starts no return motion. PACE5000 stays in Control mode
at its last commanded setpoint on success or failure.

#### Decompress to target pressure using ruby

Visual Editor > Add Step > PACE5000 also offers **Decompress to target pressure
using ruby**. It shares the ruby selection, image alignment, acquisition,
pressure calculation, PACE5000 arrival wait, stabilisation wait and stage
return behaviour of compression. Its gas limit is a **minimum allowed gas
pressure** (MPa or Bar); zero is permitted. The gas setpoint is reduced by
the configured positive increment, with the final decrement capped at that
minimum. A valid ruby result at or below the target sample pressure completes
the step, including when the initial measurement already meets the target.
If the minimum gas pressure is reached without meeting the ruby target, the
step errors after a best-effort return to the XRD position. Stop/E-stop never
starts return motion. PACE5000 remains in Control mode at its last setpoint.
The same Control mode, slew rate, source pressure, setpoint, measured pressure,
unit and ruby validity checks apply, with the gas-limit comparisons reversed.
Successful completion records `decompression_reached` in `<Run name>_conditions.csv`.
The JSON action type and DSL function are
`decompress_to_target_pressure_using_ruby`; the gas-limit field is
`min_allowed_gas_pressure`. A Visual Editor `for` loop may supply the target
sample pressure through its loop variable.

#### Compress / decompress by relative pressure using ruby

Visual Editor > Add Step > PACE5000 also offers **Compress by relative
pressure using ruby** and **Decompress by relative pressure using ruby**
(`compress_by_relative_pressure_using_ruby` /
`decompress_by_relative_pressure_using_ruby`). They behave exactly like the
target-pressure steps above — same prerequisites, ruby controls, gas
increments, arrival and stabilisation waits, stage returns, runtime
PACE5000 re-checks and preflight checks — except for how the step ends.

Instead of a target sample pressure, the step takes a positive **sample
pressure change** ΔP (GPa) and an absolute **maximum allowed sample
pressure** (compression; positive) or **minimum allowed sample pressure**
(decompression; zero permitted). The first ruby reading P₀ fixes the target
once: P₀ + ΔP (compression) or P₀ − ΔP (decompression). Later readings are
compared with that fixed target and never re-based. A valid ruby result at
or above (compression) / at or below (decompression) the target completes
the step after the usual return to the XRD position. There is no
sample-pressure tolerance and no overshoot check.

After every ruby reading, including P₀, a pressure strictly above the
maximum (compression) or strictly below the minimum (decompression) allowed
sample pressure is a condition stop, checked before the target: the stage
returns to the recorded XRD position, then the sequence ends through
`sequence_condition_stopped` (not an error) with the reason. No further
PACE5000 command is sent; it stays in Control mode at its last setpoint.
Sample following is not restarted. Reaching the gas-pressure limit without
meeting the target still ends the sequence with
`runtime.compression_target_not_reached`; the message includes P₀ and ΔP.

The relative steps have no loop-variable field. Inside a `for` loop the same
ΔP is applied on every iteration, each with a fresh P₀ (for example ten
iterations of ΔP = 0.2 GPa). Sequence JSON and DSL use
`sample_pressure_change_gpa` and `max_allowed_sample_pressure_gpa` /
`min_allowed_sample_pressure_gpa`; there is no `target_sample_pressure_gpa`.

`<Run name>_conditions.csv` records `relative_compression_reached` /
`relative_decompression_reached` on success, with `gas_setpoint_mpa`,
`initial_sample_pressure_gpa`, `sample_pressure_gpa`, `requested_change_gpa`,
`achieved_change_gpa` (both signed, negative when decompressing) and
`target_sample_pressure_gpa`. A sample-limit stop records
`relative_compression_sample_limit_reached` /
`relative_decompression_sample_limit_reached` with `gas_setpoint_mpa`,
`initial_sample_pressure_gpa`, `sample_pressure_gpa` and
`max_allowed_sample_pressure_gpa` / `min_allowed_sample_pressure_gpa`.

In code, the relative actions subclass the target-pressure actions, so
`isinstance` checks for ruby-guided compression (runner dispatch, validator
gas/Control-mode/source-pressure checks, the gasket-scaling warning) cover
them. Their inherited `target_sample_pressure_gpa` field is hidden
(`init=False`, not serialised); `compression.is_relative()` tells them apart.

# X-ray shutter synchronisation

When a sequence contains `take_xrd`, Global Settings displays an independent
X-ray Shutter Settings panel. `only_open_during_xrd` defaults to false and is
stored as `global_shutter` in sequence JSON and local window preferences.
Directly below it, **Stop sequence on potential beam dump** is
enabled by default, independently of shutter control. It is stored as
`global_shutter.stop_on_ring_fault` in the same two places; older settings
without this key default to enabled. The runner reads `Ring.Status GetValue`
and then `Ring.DCCT GetValue` (ring current, mA) immediately before each XRD
action opens the shutter or captures an image, and again after capture and
save, after shutter reinsertion when managed. The run continues only when the
status is 4 (User) or 5 (User Top-UP) **and** the current is at least 10 mA
(`RING_CURRENT_MIN_MA` in `runner.py`). Statuses 0–3, a current below 10 mA,
malformed replies and communication failures end the sequence with an error;
a pre-exposure failure prevents the capture. Neither value is polled during
exposure or other steps. Validation checks that ring status and ring current
readers are available, without querying the hardware. A ring fault suppresses
the prompt to restore an initially Out shutter, so cleanup leaves a managed
shutter In.
When enabled, the runner records the initial shutter position and confirms
In before executing actions. Each XRD action confirms Out before detector
capture and confirms In after capture and save processing, including error
paths. The run cleanup attempts In again before disconnecting. The final UI
prompt may restore the initial position after checking that the shutter is
still In. The simulator is used in `main.py --debug`.

# XRD Instant 1D reduction

The XRD Global Settings panel offers Instant 1D reduction. When no explicit
choice is saved, opening ES or loading settings enables it if a calibration is
registered; without calibration it defaults to off. Saved choices, including
an explicit off, take precedence.
When enabled, it exposes the same angular resolution (default 0.005 deg/bin),
optional minimum and maximum 2θ (each Auto by default),
an independent "Find spots before 1D integration" switch (off by default),
auto-save formats (CSV, TSV, GSAS FXYE and Z-Rietveld Igor Text), CSV/TSV axis
units (2theta, Q and d in the available units), and optional PDIndexer
transport as Rad-icon 2022. These values are stored in local scheduler
preferences and sequence JSON. Validation requires a registered PONI
calibration for any XRD step when reduction is enabled.

**Diamond thickness correction** and **Diamond thickness** (mm) in 1D
reduction directly edit the same `PoniState` as Settings → XRD analysis.
Both screens refresh through `poni_changed`, blocking widget signals while
refreshing, and save through `save_reduction_settings()` to the shared
`settings/__localdata/detector_calibration.json`. Scheduler preferences do
not store a second copy; older local overrides are ignored.
`global_xrd.instant1d_correct_diamond_thickness` and
`global_xrd.instant1d_diamond_thickness_mm` in sequence JSON record the
current shared values at save/run time. Loading a sequence keeps the current
shared settings and offers the saved values in **Loaded sequence**. Only
pressing **Apply sequence diamond correction** applies both saved fields to
the shared state and persistent settings. Missing/null pairs offer no saved
values; incomplete or invalid pairs cannot be applied. Thickness must be
finite and non-negative, and the correction switch Boolean.
The runner snapshots values and effective geometry before its worker thread
starts, adding enabled thickness to the original calibration distance once.
Later shared-setting changes affect subsequent runs. ES refuses its own
diamond edits or saved-value application while a sequence is active. The
PONI file is unchanged. The run's logbook and conditions PDF record the
effective correction.

An optional **Mask file** selects a native `.npz` or IPAnalyzer `.mas`
exclusion mask, using `apps/xrd_1d_reduction/masks.py`. The path is stored as
`global_xrd.instant1d_mask_file` in preferences and sequence JSON; absent or
empty means no file mask. Browse remembers its last directory. Masks use the
corrected TIFF coordinates (after image flips), with nonzero/True pixels
excluded. They must match the acquired image size; `.mas` validates pixel
count because it stores no dimensions. Validation checks readability and size
when a detector is available. The runner loads and caches the mask on its
first XRD step, before opening the shutter or exposing, and rechecks it against
the corrected frame size. Invalid files stop execution, never silently falling
back to unmasked integration. The file mask is combined with detector and
optional spot masks; file-masked pixels are excluded from spot statistics.
The mask applies only to 1D integration, leaving the corrected TIFF and image
preview unchanged. Clear the path to disable it. Older sequences load without
a file mask.

The runner passes the corrected detector image and shared calibration to
`apps/Rad_icon_2022/instant1d.py`. Reduction starts after XRD capture and
TIFF saving; if the X-ray shutter is managed, it starts only after In is
confirmed. Selected 1D files are saved beside the TIFF. The monitor shades
excluded detector pixels in translucent purple; the saved TIFF remains
unmasked. PDIndexer profiles are signalled to the GUI thread and sequence
delivery is flushed when the runner finishes; the watch-folder transport
combines sequence profiles into one `.pdi` file. Reduction or selected-file
save failure ends the sequence with an error after hardware cleanup.

Settings → XRD analysis holds the shared IPAnalyzer-style spot threshold.
The Scheduler's XRD settings and saved sequence carry its own spot-rejection
switch. The runner snapshots that switch and the shared threshold before
entering its worker thread and applies the resulting mask only to the 1D
reduction; the corrected TIFF is unchanged.

## App-wide Auto Control override

The process-local policy in `utils/beam_control.py` is reserved for the entire
runner action/cleanup phase. With Manual Control, `global_shutter` retains its
existing independent meaning. With Auto Control, shutter management is enabled
even when `only_open_during_xrd` is false; no initial-position restore is offered.
The saved sequence and local scheduler preferences are unchanged. Ring-fault
checks remain independent. Acquisition failure still reaches the existing
confirmed-In cleanup. The post-run restore worker reserves manual ownership,
so a delayed restore cannot open the shutter after switching to Auto or while
another measurement is running.

`take_dark` reserves `beam=False`, inherited by the shared triggered detector
capture, so a scheduler dark frame remains blocked in Auto as well.


### ルビー測定前の位置合わせ・AF の警告

通常の `take_spectrum` の前に、`autofocus_ch7`、AF 有効の `align_to_reference` または
`follow_sample_position` が確認できない場合、Warning を表示します。
AF 有効の `start_following` も、`stop_following` で補正完了を待った場合、または
ルビー測定時の一時停止で補正完了を待つ場合は同等に扱います。AF 無効の
位置合わせ・追従は準備済みとしません。Warning は Run を妨げません。

圧力・温度の設定変更（設定と待機の複合ステップを含む）、自動加減圧、
Ch3/4/5/11 の絶対・相対移動があると準備状態を解除します。
待機、画像保存、顕微鏡と FPD の切替、速度設定、通常のルビー測定では維持します。
ループは各反復の実行順で判定し、警告には対象ステップと反復を表示します。
自動加減圧ステップ内部のルビー測定は今回の警告対象外です。

推奨順序は **圧力・温度変更と安定化待ち → Align to reference（AF 有効）→
ルビー測定 → 顕微鏡 OUT / FPD IN → XRD 測定** です。
ルビー測定は追加の AF を行わず、正常終了時には画像補正前の開始座標へ戻ります。
この検証は操作履歴に基づくもので、実際のドリフトや合焦を保証しません。


### 自動加減圧後、XRD 前の位置合わせ・AF の警告

ルビーを用いた自動加減圧（絶対値指定・相対量指定の加圧／減圧）の後、
位置合わせ・AF が完了した履歴のないまま `take_xrd` に進む場合も Warning を表示します。
自動加減圧より前の位置合わせでは、この警告は解消しません。
AF 有効の `align_to_reference`、固定時間の `follow_sample_position`、または
AF 有効の `start_following` と `stop_following` の組で準備済みになります。
進行中の追従だけでは、XRD 前の準備完了とは扱いません。

待機、画像保存、通常のルビー測定、dark 撮影、顕微鏡／FPD の切替では警告は解消しません。
準備後に圧力・温度設定変更や Ch3/4/5/11 の移動を行った場合も再準備が必要です。
判定はループを含む実行順で行い、対象の XRD ステップで Warning を表示します。
Warning は Run を妨げず、自動加減圧を含まないシーケンスにはこの警告を出しません。

推奨順序は **自動加減圧 → Align to reference（AF 有効）→
顕微鏡 OUT / FPD IN → XRD 測定** です。

## Experiment notebook and conditions PDFs (`logbook.py`)

Run 終了・停止・エラー後、既存の `<Run name>_run_log.pdf` を維持したまま、
同じ `log/` に `<Run name>_logbook.pdf` と `<Run name>_conditions.pdf` を追加する。
追加の依存パッケージを必要とせず、Qt の A4 PDF 描画を使う。各PDFは一時ファイルから
置換し、生成失敗は警告のみとする。他のPDFの生成や実行結果・装置の後片付けを妨げない。

- ログブック全体は時刻欄と本文欄の2列構成。左欄は `HH:MM:SS` 一個分の幅とし、
  操作の開始時刻・`|`・終了時刻を縦に並べる。開始のみの冒頭と終了のみの末尾は時刻一つ。
  `wait` は開始時刻と待ち時間だけの一行とし、終了時刻・終了日を省く。
  本文の操作名から時刻を分離し、操作名の下のパラメータ・表・写真は10 ptインデントする。
  操作ごとに薄い水平線で区切り、長い操作の改ページ時には左欄の時刻を繰り返す。
  自動加減圧のルビー表内の各測定時刻は維持し、通常のtake_spectrumでは時刻列を省く。条件PDFは従来の全幅表示のままとする。
- runner が各展開済みステップの開始・終了と採用測定値を保持する。
  基準未達試行の保存OFFでも採用スペクトルを保存し、測定値とファイル名を保持する。R²不足・飽和・フィット失敗の
  不採用試行はログブックに載せない。未完了操作・条件停止・エラーは明記する。
- PDF は `QThread.finished` 後、既存のモニター・ウィンドウ復帰処理の後にGUIスレッドで生成する。
  PDF用に装置への照会・移動を追加しない。環境値は既存キャッシュ、リング情報は既存のXRD前後の
  判定値を使う。装置未接続・未取得の値を推測しない。
- 冒頭は実験名・日付・開始時刻、FPD IN の Ch9 と Microscope IN の Ch6/7/8 を2行で記載する。
  Ch6/7 は開始前にスナップショットした stage_settings のプリセット、Ch8/9 は Global Positions
  と実行済み切替ステップの個別指定値を使う。複数の指定があれば `/` で列挙する。
  Instant 1D の diamond thickness correction が有効な場合のみ厚み（mm）も載せる。
- ステージ移動・顕微鏡/FPD切替・AF・追従・位置合わせは本文から省く。速度設定と停止指令は残す。
  XRD測定時の座標はCh3/4/5のみとし、ファイル名は枠付き・拡張子なしで一つだけ記載する。
  露光時間とbinningはファイル名と同じ段落・同じ行に続け、使用時のoscillationは次行に記載する。
  1D化の情報・試料圧・相同定・IC・mgsは載せない。PgasとTsetは同じ行、温度は
  `TA = start → end K (Mean: mean K); TB = start → end K (Mean: mean K)` とする。
  meanは既存XRD master同様、撮影前後（オシレーション終了後）の算術平均。
- 通常ルビー測定の表はRuby/R1/Psample/R²で、TimeとPgasとファイル名列は省く。操作全体の開始・終了時刻は左欄に残す。圧力計算OFF時はPsampleを省く。
  温度補正ON時のみ、補正に用いた温度のTcorr列を追加する。圧力列全体を太字にする。
  ヘッダーの単位前の強制改行をなくし、見出しの文字幅を確保した上で残り幅を各列に配分する。
  圧力スケール名と補正ON時の温度補正式名は冒頭に一度記載し、異なる指定を使ったステップだけ表の下に追記する。
  有効圧力の算術平均は別行に `Mean Psample = value ± error GPa (n = count)` と記載する。
  誤差は `utils.pressure_mean` で独立なピーク誤差と同一スケール内で相関するスケール誤差を伝播する。
  誤差成分が一つでも未取得の場合は誤差を `n/a` とし、測定間のばらつきは含めない。
- 自動加減圧は操作名・Ruby名・Target Psampleを一行に記載し、採用測定の表に実測のPgasを含める。Pgas,setは載せない。
  ファイル名列を省き、ヘッダーとスケール名の表示は通常ルビー測定と同じ規則にする。
  相対操作のTargetは初回測定から決定した値。増分・制限・ガス圧ランプ・安定化時間・成功時の末尾要約は
  ログブックには載せない（条件PDFに設定を記載）。正常終了時は最終行が結果を示す。
- ガス圧設定は `Pgas,set: old → new MPa (ramp: rate MPa/min)` とし、set_and_wait_pressureも同じ。
  独立wait_pressureは到達時刻と実測値のみ。温度設定も同様に一行、現在のTA/TBは付けない。
  wait_temperatureとset_and_wait_temperatureの到達行は `TB reached value K.`（選択がAならTA）だけ。
  変更前の設定値が得られなければ変更後のみ記載する。到達確認前に到達したとは記載しない。
- 写真は操作名と枠付きファイル名を同じ行にし、その下に小さく画像を埋め込む。環境値は付けない。
  参照画像を後で同名保存しても、各取得時の画像を保持する。長い表はページごとに見出しを繰り返す。
- 共通設定と実行ステップの設定値は別のconditions PDFにまとめる。API keyを含む認証情報は出力しない。
  既存のCSV形式・計測制御・停止/後片付け・QtシグナルによるUI更新は変更しない。
