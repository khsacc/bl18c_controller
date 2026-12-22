"""
StepEditorDialog — add / edit a single sequence step.

ForLoopAction itself is NOT available here — loops are created/edited via
ForLoopEditorDialog (see ui/for_loop_editor.py) and TimelineWidget's
"+ Add Loop" button. What IS available here is the `available_loop_vars`
parameter: when a step is being added/edited inside a loop, the
loop-var-capable fields (move_absolute.position, move_relative.delta,
set_pressure.pressure, set_and_wait_pressure.pressure, set_temperature.value_k,
set_and_wait_temperature.value_k)
show a Constant / Loop variable toggle.
See SPEC.md "Visual Editor での for ループ編集（Phase 2）".
"""
from __future__ import annotations

import dataclasses
from typing import Callable, NamedTuple

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..actions import (
    AutofocusCh7Action,
    Action,
    AlignToReferenceAction,
    AllHeatersOffAction,
    FollowSampleAction,
    FpdOutMicroscopeInAction,
    LogAction,
    MicroscopeOutFpdInAction,
    SaveReferenceImageAction,
    SaveSnapshotAction,
    SetAndWaitPressureAction,
    SetControlModeAction,
    SetHeaterAction,
    SetPressureAction,
    SetTemperatureAction,
    SetAndWaitTemperatureAction,
    StageAction,
    StartFollowingAction,
    StopFollowingAction,
    TakeDarkAction,
    TakeSpectrumAction,
    CompressByRelativePressureUsingRubyAction,
    CompressToTargetPressureUsingRubyAction,
    DecompressByRelativePressureUsingRubyAction,
    DecompressToTargetPressureUsingRubyAction,
    TakeXrdAction,
    WaitAction,
    WaitPressureAction,
    WaitTemperatureAction,
)
from ..nearby_search import build_search_axes
from .. import compression as compression_rules
from .ruby_search_step import make_step_spin, set_step_um, step_um
from apps.stage_fpd_scope.stage_settings import load_stage_settings

# ── Device → operations ────────────────────────────────────────────────────

_DEVICE_OPS: dict[str, list[str]] = {
    "General": ["wait", "log_message"],
    "Stage": [
        "microscope_out_and_fpd_in",
        "fpd_out_and_microscope_in",
        "move_absolute",
        "move_relative",
        "set_speed",
        "normal_stop",
        "emergency_stop",
    ],
    "Interactive Camera": [
        "align_to_reference",
        "autofocus_ch7",
        "start_following",
        "stop_following",
        "follow_sample_position",
        "save_snapshot",
        "save_reference_image",
    ],
    "FPD (Rad-icon2022)": ["take_xrd"],
    "Ruby Fluorescence": ["take_spectrum"],
    "PACE5000": ["set_and_wait_pressure", "set_pressure", "wait_pressure", "set_control_mode",
                 "compress_to_target_pressure_using_ruby",
                 "decompress_to_target_pressure_using_ruby",
                 "compress_by_relative_pressure_using_ruby",
                 "decompress_by_relative_pressure_using_ruby"],
    "LakeShore": ["set_and_wait_temperature", "set_temperature", "wait_temperature", "set_heater", "all_heaters_off"],
}

# Flat ordered list so _stack indices are stable
_ALL_OPS: list[str] = [op for ops in _DEVICE_OPS.values() for op in ops] + ["take_dark"]


def _action_to_device_op(action: Action) -> tuple[str, str] | None:
    if isinstance(action, AutofocusCh7Action):
        return ("Interactive Camera", "autofocus_ch7")
    if isinstance(action, StageAction):
        return ("Stage", action.operation)
    if isinstance(action, MicroscopeOutFpdInAction):
        return ("Stage", "microscope_out_and_fpd_in")
    if isinstance(action, FpdOutMicroscopeInAction):
        return ("Stage", "fpd_out_and_microscope_in")
    if isinstance(action, SetPressureAction):
        return ("PACE5000", "set_pressure")
    if isinstance(action, WaitPressureAction):
        return ("PACE5000", "wait_pressure")
    if isinstance(action, SetAndWaitPressureAction):
        return ("PACE5000", "set_and_wait_pressure")
    if isinstance(action, SetControlModeAction):
        return ("PACE5000", "set_control_mode")
    if isinstance(action, SetTemperatureAction):
        return ("LakeShore", "set_temperature")
    if isinstance(action, WaitTemperatureAction):
        return ("LakeShore", "wait_temperature")
    if isinstance(action, SetAndWaitTemperatureAction):
        return ("LakeShore", "set_and_wait_temperature")
    if isinstance(action, SetHeaterAction):
        return ("LakeShore", "set_heater")
    if isinstance(action, AllHeatersOffAction):
        return ("LakeShore", "all_heaters_off")
    if isinstance(action, TakeXrdAction):
        return ("FPD (Rad-icon2022)", "take_xrd")
    if isinstance(action, TakeDarkAction):
        return ("FPD (Rad-icon2022)", "take_dark")
    if isinstance(action, CompressToTargetPressureUsingRubyAction):
        return ("PACE5000", action.TYPE)
    if isinstance(action, TakeSpectrumAction):
        return ("Ruby Fluorescence", "take_spectrum")
    if isinstance(action, SaveReferenceImageAction):
        return ("Interactive Camera", "save_reference_image")
    if isinstance(action, SaveSnapshotAction):
        return ("Interactive Camera", "save_snapshot")
    if isinstance(action, StartFollowingAction):
        return ("Interactive Camera", "start_following")
    if isinstance(action, StopFollowingAction):
        return ("Interactive Camera", "stop_following")
    if isinstance(action, FollowSampleAction):
        return ("Interactive Camera", "follow_sample_position")
    if isinstance(action, AlignToReferenceAction):
        return ("Interactive Camera", "align_to_reference")
    if isinstance(action, WaitAction):
        return ("General", "wait")
    if isinstance(action, LogAction):
        return ("General", "log_message")
    return None


# ── Page helper ─────────────────────────────────────────────────────────────

class _Page(NamedTuple):
    widget: QWidget
    fill: Callable[[Action], None]   # pre-fill from an existing action
    build: Callable[[], "Action | None"]  # None = validation failed


# ── Widget factories ─────────────────────────────────────────────────────────

def _no_wheel(widget):
    """Ignore mouse-wheel events on spin/combo boxes so scrolling the panel
    never silently changes a value the cursor happens to be hovering over."""
    widget.wheelEvent = lambda event: event.ignore()
    return widget


def _ch_spin() -> QSpinBox:
    s = _no_wheel(QSpinBox())
    s.setRange(1, 11)
    s.setValue(4)
    return s


def _int_spin(lo: int = -9_999_999, hi: int = 9_999_999, v: int = 0) -> QSpinBox:
    s = _no_wheel(QSpinBox())
    s.setRange(lo, hi)
    s.setValue(v)
    return s


def _float_spin(lo: float = 0.0, hi: float = 9_999_999.0,
                v: float = 0.0, dec: int = 3) -> QDoubleSpinBox:
    s = _no_wheel(QDoubleSpinBox())
    s.setDecimals(dec)
    s.setRange(lo, hi)
    s.setValue(v)
    return s


def _combo(*items: str, default: str | None = None) -> QComboBox:
    cb = _no_wheel(QComboBox())
    cb.addItems(items)
    if default is not None:
        cb.setCurrentText(default)
    return cb


def _opt_int(v: int = 0) -> tuple[QCheckBox, QSpinBox, QWidget]:
    """Use-default checkbox + int spinbox packed in a row widget."""
    chk = QCheckBox("Use latest stage settings")
    chk.setChecked(True)
    spin = _int_spin(v=v)
    spin.setEnabled(False)
    row = QWidget()
    hl = QHBoxLayout(row)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.addWidget(spin)
    hl.addWidget(chk)
    chk.toggled.connect(lambda c: spin.setEnabled(not c))
    return chk, spin, row


def _opt_speed(default: str = "M") -> tuple[QCheckBox, QComboBox, QWidget]:
    """Keep-current-speed checkbox + H/M/L combo packed in a row widget."""
    chk = QCheckBox("Keep current speed")
    chk.setChecked(True)
    combo = _combo("H", "M", "L", default=default)
    combo.setEnabled(False)
    row = QWidget()
    hl = QHBoxLayout(row)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.addWidget(combo)
    hl.addWidget(chk)
    chk.toggled.connect(lambda c: combo.setEnabled(not c))
    return chk, combo, row


def _opt_float(lo: float = 0.0, hi: float = 9999.0,
               v: float = 0.0, dec: int = 3) -> tuple[QCheckBox, QDoubleSpinBox, QWidget]:
    chk = QCheckBox("Use Global Settings")
    chk.setChecked(True)
    spin = _float_spin(lo, hi, v, dec)
    spin.setEnabled(False)
    row = QWidget()
    hl = QHBoxLayout(row)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.addWidget(spin)
    hl.addWidget(chk)

    def _toggle_float(checked: bool):
        spin.setEnabled(not checked)

    chk.toggled.connect(_toggle_float)
    return chk, spin, row


def _val_or_var(
    spin: QWidget, available_vars: tuple[str, ...],
) -> tuple[QRadioButton | None, QRadioButton | None, QComboBox | None, QWidget]:
    """Wrap a constant-value spin widget with a Constant / Loop variable
    toggle, for fields that support a loop-variable reference (float | str).

    When `available_vars` is empty (step is being added/edited outside any
    loop), returns (None, None, None, spin) unchanged — callers see exactly
    today's constant-only behaviour, and _get_val_or_var / _set_val_or_var
    degrade gracefully to plain spin.value()/setValue().
    """
    if not available_vars:
        return None, None, None, spin

    rb_const = QRadioButton("Constant")
    rb_var = QRadioButton("Loop variable")
    rb_const.setChecked(True)
    combo = _combo(*available_vars)
    combo.setEnabled(False)

    row = QWidget()
    grp = QButtonGroup(row)
    grp.addButton(rb_const)
    grp.addButton(rb_var)
    hl = QHBoxLayout(row)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.addWidget(rb_const)
    hl.addWidget(spin)
    hl.addWidget(rb_var)
    hl.addWidget(combo)

    def _toggle(checked: bool) -> None:
        spin.setEnabled(not checked)
        combo.setEnabled(checked)

    rb_var.toggled.connect(_toggle)
    return rb_const, rb_var, combo, row


def _get_val_or_var(rb_var: QRadioButton | None, combo: QComboBox | None, spin) -> float | str:
    if rb_var is not None and rb_var.isChecked():
        return combo.currentText()
    return spin.value()


def _set_val_or_var(
    rb_const: QRadioButton | None,
    rb_var: QRadioButton | None,
    combo: QComboBox | None,
    spin,
    value: float | str,
) -> None:
    if isinstance(value, str) and rb_var is not None:
        rb_var.setChecked(True)
        idx = combo.findText(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        return
    if rb_const is not None:
        rb_const.setChecked(True)
    if isinstance(value, (int, float)):
        spin.setValue(value)


def _opt_str(placeholder: str = "") -> tuple[QCheckBox, QLineEdit, QWidget]:
    chk = QCheckBox("Use Global Settings")
    chk.setChecked(True)
    le = QLineEdit()
    le.setPlaceholderText(placeholder)
    le.setEnabled(False)
    row = QWidget()
    hl = QHBoxLayout(row)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.addWidget(le)
    hl.addWidget(chk)

    def _toggle_str(checked: bool):
        le.setEnabled(not checked)

    chk.toggled.connect(_toggle_str)
    return chk, le, row


def _dur_row(default_min: float = 5.0, unit_default: str = "min",
             ) -> tuple[QDoubleSpinBox, QComboBox, QWidget]:
    spin = _float_spin(0.0, 99999.0, default_min, 1)
    unit = _combo("min", "s", default=unit_default)
    row = QWidget()
    hl = QHBoxLayout(row)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.addWidget(spin)
    hl.addWidget(unit)
    return spin, unit, row


def _radicon_exposure_s() -> float:
    """Return the current Rad-icon exposure in seconds, or 60.0 if the window is not open."""
    for w in QApplication.topLevelWidgets():
        if type(w).__name__ == "RadiconWindow":
            spin = getattr(w, "_exp_spin", None)
            if spin is not None:
                return float(spin.value())
    return 60.0


def _empty_page(text: str, build_fn: Callable[[], Action]) -> _Page:
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.addWidget(QLabel(text))
    vl.addStretch()
    return _Page(w, lambda _: None, build_fn)


# ── Per-operation page factories ─────────────────────────────────────────────

def _page_move_absolute(available_loop_vars: tuple[str, ...] = ()) -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    ch = _ch_spin()
    pos = _int_spin()
    rb_const, rb_var, var_combo, pos_row = _val_or_var(pos, available_loop_vars)
    chk_speed, speed_combo, row_speed = _opt_speed()
    form.addRow("Channel:", ch)
    form.addRow("Position (pulses):", pos_row)
    form.addRow("Speed:", row_speed)

    def fill(a: StageAction):
        ch.setValue(a.ch)
        _set_val_or_var(rb_const, rb_var, var_combo, pos, a.value)
        if a.speed:
            chk_speed.setChecked(False)
            speed_combo.setCurrentText(a.speed)
        else:
            chk_speed.setChecked(True)

    def build() -> StageAction:
        return StageAction(
            operation="move_absolute", ch=ch.value(),
            value=_get_val_or_var(rb_var, var_combo, pos),
            speed=None if chk_speed.isChecked() else speed_combo.currentText(),
        )

    return _Page(w, fill, build)


def _page_move_relative(available_loop_vars: tuple[str, ...] = ()) -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    ch = _ch_spin()
    delta = _int_spin()
    rb_const, rb_var, var_combo, delta_row = _val_or_var(delta, available_loop_vars)
    chk_speed, speed_combo, row_speed = _opt_speed()
    form.addRow("Channel:", ch)
    form.addRow("Delta (pulses):", delta_row)
    form.addRow("Speed:", row_speed)

    def fill(a: StageAction):
        ch.setValue(a.ch)
        _set_val_or_var(rb_const, rb_var, var_combo, delta, a.value)
        if a.speed:
            chk_speed.setChecked(False)
            speed_combo.setCurrentText(a.speed)
        else:
            chk_speed.setChecked(True)

    def build() -> StageAction:
        return StageAction(
            operation="move_relative", ch=ch.value(),
            value=_get_val_or_var(rb_var, var_combo, delta),
            speed=None if chk_speed.isChecked() else speed_combo.currentText(),
        )

    return _Page(w, fill, build)


def _page_set_speed() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    ch = _ch_spin()
    speed = _combo("H", "M", "L")
    form.addRow("Channel:", ch)
    form.addRow("Speed:", speed)

    def fill(a: StageAction):
        ch.setValue(a.ch)
        if a.speed:
            speed.setCurrentText(a.speed)

    def build() -> StageAction:
        return StageAction(operation="set_speed", ch=ch.value(), speed=speed.currentText())

    return _Page(w, fill, build)


def _page_microscope_out_fpd_in(positions=None) -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    speed = _combo("H", "M", "L")
    chk_out, spin_out, row_out = _opt_int()
    chk_in, spin_in, row_in = _opt_int()
    form.addRow("Speed:", speed)
    form.addRow("Microscope OUT pos:", row_out)
    form.addRow("FPD IN pos:", row_in)

    s = positions.to_stage_settings() if positions is not None else load_stage_settings()
    if positions is not None:
        chk_out.setText("Use global Positions")
        chk_in.setText("Use global Positions")
    def_out = int(s.get("ch8_out", 0))
    def_in = int(s.get("det_in", 0))
    spin_out.setValue(def_out)
    spin_in.setValue(def_in)
    chk_out.toggled.connect(lambda c: spin_out.setValue(def_out) if c else None)
    chk_in.toggled.connect(lambda c: spin_in.setValue(def_in) if c else None)

    def fill(a: MicroscopeOutFpdInAction):
        speed.setCurrentText(a.speed)
        if a.microscope_out_pos is not None:
            chk_out.setChecked(False)
            spin_out.setValue(a.microscope_out_pos)
        else:
            chk_out.setChecked(True)
        if a.fpd_in_pos is not None:
            chk_in.setChecked(False)
            spin_in.setValue(a.fpd_in_pos)
        else:
            chk_in.setChecked(True)

    def build() -> MicroscopeOutFpdInAction:
        return MicroscopeOutFpdInAction(
            microscope_out_pos=None if chk_out.isChecked() else spin_out.value(),
            fpd_in_pos=None if chk_in.isChecked() else spin_in.value(),
            speed=speed.currentText(),
        )

    return _Page(w, fill, build)


def _page_fpd_out_microscope_in(positions=None) -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    speed = _combo("H", "M", "L")
    chk_out, spin_out, row_out = _opt_int()
    chk_in, spin_in, row_in = _opt_int()
    form.addRow("Speed:", speed)
    form.addRow("FPD OUT pos:", row_out)
    form.addRow("Microscope IN pos:", row_in)

    s = positions.to_stage_settings() if positions is not None else load_stage_settings()
    if positions is not None:
        chk_out.setText("Use global Positions")
        chk_in.setText("Use global Positions")
    def_out = int(s.get("det_out", 0))
    def_in = int(s.get("ch8_in", 0))
    spin_out.setValue(def_out)
    spin_in.setValue(def_in)
    chk_out.toggled.connect(lambda c: spin_out.setValue(def_out) if c else None)
    chk_in.toggled.connect(lambda c: spin_in.setValue(def_in) if c else None)

    def fill(a: FpdOutMicroscopeInAction):
        speed.setCurrentText(a.speed)
        if a.fpd_out_pos is not None:
            chk_out.setChecked(False)
            spin_out.setValue(a.fpd_out_pos)
        else:
            chk_out.setChecked(True)
        if a.microscope_in_pos is not None:
            chk_in.setChecked(False)
            spin_in.setValue(a.microscope_in_pos)
        else:
            chk_in.setChecked(True)

    def build() -> FpdOutMicroscopeInAction:
        return FpdOutMicroscopeInAction(
            fpd_out_pos=None if chk_out.isChecked() else spin_out.value(),
            microscope_in_pos=None if chk_in.isChecked() else spin_in.value(),
            speed=speed.currentText(),
        )

    return _Page(w, fill, build)


def _page_set_pressure(available_loop_vars: tuple[str, ...] = ()) -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    pressure = _float_spin(0.0, 9999.0, 0.0, 4)
    rb_const, rb_var, var_combo, pressure_row = _val_or_var(pressure, available_loop_vars)
    unit = _combo("MPa", "Bar")
    spin_rate = _float_spin(0.0, 100.0, 0.05, 4)
    rate_unit = _combo("MPa/min", "Bar/min")
    form.addRow("Pressure:", pressure_row)
    form.addRow("Unit:", unit)
    form.addRow("Rate:", spin_rate)
    form.addRow("Rate unit:", rate_unit)

    def fill(a: SetPressureAction):
        _set_val_or_var(rb_const, rb_var, var_combo, pressure, a.pressure)
        unit.setCurrentText(a.unit)
        spin_rate.setValue(a.rate)
        rate_unit.setCurrentText(a.rate_unit)

    def build() -> SetPressureAction:
        return SetPressureAction(
            pressure=_get_val_or_var(rb_var, var_combo, pressure), unit=unit.currentText(),
            rate=spin_rate.value(), rate_unit=rate_unit.currentText(),
        )

    return _Page(w, fill, build)


def _page_wait_pressure() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    tol = _float_spin(0.0, 10.0, 0.001, 4)
    unit = _combo("MPa", "Bar")
    form.addRow("Tolerance:", tol)
    form.addRow("Unit:", unit)

    def fill(a: WaitPressureAction):
        tol.setValue(a.tol)
        unit.setCurrentText(a.unit)

    def build() -> WaitPressureAction:
        return WaitPressureAction(tol=tol.value(), unit=unit.currentText())

    return _Page(w, fill, build)


def _page_set_and_wait_pressure(available_loop_vars: tuple[str, ...] = ()) -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    pressure = _float_spin(0.0, 9999.0, 0.0, 4)
    rb_const, rb_var, var_combo, pressure_row = _val_or_var(pressure, available_loop_vars)
    unit = _combo("MPa", "Bar")
    spin_rate = _float_spin(0.0, 100.0, 0.05, 4)
    rate_unit = _combo("MPa/min", "Bar/min")
    tol = _float_spin(0.0, 10.0, 0.001, 4)
    form.addRow("Pressure:", pressure_row)
    form.addRow("Unit (pressure & tol):", unit)
    form.addRow("Rate:", spin_rate)
    form.addRow("Rate unit:", rate_unit)
    form.addRow("Tolerance:", tol)

    def fill(a: SetAndWaitPressureAction):
        _set_val_or_var(rb_const, rb_var, var_combo, pressure, a.pressure)
        unit.setCurrentText(a.unit)
        spin_rate.setValue(a.rate)
        rate_unit.setCurrentText(a.rate_unit)
        tol.setValue(a.tol)

    def build() -> SetAndWaitPressureAction:
        return SetAndWaitPressureAction(
            pressure=_get_val_or_var(rb_var, var_combo, pressure), unit=unit.currentText(),
            rate=spin_rate.value(), rate_unit=rate_unit.currentText(), tol=tol.value(),
        )

    return _Page(w, fill, build)


def _page_set_control_mode() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    rb_control = QRadioButton("Control")
    rb_measure = QRadioButton("Measure")
    rb_control.setChecked(True)
    grp = QButtonGroup(w)
    grp.addButton(rb_control)
    grp.addButton(rb_measure)
    row = QWidget()
    hl = QHBoxLayout(row)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.addWidget(rb_control)
    hl.addWidget(rb_measure)
    form.addRow("Mode:", row)

    def fill(a: SetControlModeAction):
        rb_control.setChecked(a.enabled)
        rb_measure.setChecked(not a.enabled)

    def build() -> SetControlModeAction:
        return SetControlModeAction(enabled=rb_control.isChecked())

    return _Page(w, fill, build)


def _page_set_temperature(available_loop_vars: tuple[str, ...] = ()) -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    value = _float_spin(0.0, 1500.0, 300.0, 1)
    rb_const, rb_var, var_combo, value_row = _val_or_var(value, available_loop_vars)
    spin_ramp = _float_spin(0.0, 100.0, 5.0, 2)
    form.addRow("Temperature (K):", value_row)
    form.addRow("Ramp rate (K/min):", spin_ramp)

    def fill(a: SetTemperatureAction):
        _set_val_or_var(rb_const, rb_var, var_combo, value, a.value_k)
        spin_ramp.setValue(a.ramp_rate)

    def build() -> SetTemperatureAction:
        return SetTemperatureAction(
            value_k=_get_val_or_var(rb_var, var_combo, value), ramp_rate=spin_ramp.value(),
        )

    return _Page(w, fill, build)


def _page_wait_temperature() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    tol = _float_spin(0.0, 100.0, 0.1, 2)
    channel = _combo("T_A", "T_B")
    channel.setCurrentIndex(1)
    form.addRow("Temperature sensor:", channel)
    form.addRow("Tolerance (K):", tol)

    def fill(a: WaitTemperatureAction):
        tol.setValue(a.tol_k)
        channel.setCurrentIndex(0 if a.channel == "A" else 1)

    def build() -> WaitTemperatureAction:
        return WaitTemperatureAction(tol_k=tol.value(), channel=channel.currentText()[-1])

    return _Page(w, fill, build)


def _page_set_and_wait_temperature(available_loop_vars: tuple[str, ...] = ()) -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    value = _float_spin(0.0, 1500.0, 300.0, 1)
    rb_const, rb_var, var_combo, value_row = _val_or_var(value, available_loop_vars)
    ramp = _float_spin(0.0, 100.0, 5.0, 2)
    channel = _combo("T_A", "T_B")
    channel.setCurrentIndex(1)
    tol = _float_spin(0.0, 100.0, 0.1, 2)
    form.addRow("Temperature (K):", value_row)
    form.addRow("Ramp rate (K/min):", ramp)
    form.addRow("Temperature sensor:", channel)
    form.addRow("Tolerance (K):", tol)

    def fill(a: SetAndWaitTemperatureAction):
        _set_val_or_var(rb_const, rb_var, var_combo, value, a.value_k)
        ramp.setValue(a.ramp_rate)
        channel.setCurrentIndex(0 if a.channel == "A" else 1)
        tol.setValue(a.tol_k)

    def build() -> SetAndWaitTemperatureAction:
        return SetAndWaitTemperatureAction(
            value_k=_get_val_or_var(rb_var, var_combo, value), ramp_rate=ramp.value(),
            tol_k=tol.value(), channel=channel.currentText()[-1],
        )

    return _Page(w, fill, build)


def _page_set_heater() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    ri = _combo("Off", "Low", "Medium", "High")
    form.addRow("Range:", ri)

    def fill(a: SetHeaterAction):
        ri.setCurrentIndex(a.range_index)

    def build() -> SetHeaterAction:
        return SetHeaterAction(range_index=ri.currentIndex())

    return _Page(w, fill, build)


def _page_take_xrd() -> _Page:  # noqa: PLR0915

    class _TakeXrdWidget(QWidget):
        validity_changed = pyqtSignal(bool)

    w = _TakeXrdWidget()
    outer = QVBoxLayout(w)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(6)

    # ── Top-level: Use Global Settings ────────────────────────────────────
    chk_use_global = QCheckBox("Use Global Settings")
    chk_use_global.setChecked(True)
    outer.addWidget(chk_use_global)

    # ── Step-specific container (visible only when use_global=False) ───────
    step_container = QWidget()
    step_vl = QVBoxLayout(step_container)
    step_vl.setContentsMargins(0, 4, 0, 0)
    step_vl.setSpacing(4)
    outer.addWidget(step_container)
    step_container.setVisible(False)

    def _browse_btn() -> QPushButton:
        b = QPushButton("…")
        b.setFixedWidth(28)
        return b

    def _file_row(placeholder: str, btn: QPushButton) -> tuple[QLineEdit, QWidget]:
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        row_w = QWidget()
        hl = QHBoxLayout(row_w)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(edit, stretch=1)
        hl.addWidget(btn)
        return edit, row_w

    # ──────────────────────────────────────────────────────────────────────
    # Acquisition settings sub-section
    # ──────────────────────────────────────────────────────────────────────
    chk_acq = QCheckBox("Change Acquisition Settings")
    step_vl.addWidget(chk_acq)

    acq_container = QWidget()
    acq_form = QFormLayout(acq_container)
    acq_form.setSpacing(4)
    acq_form.setContentsMargins(16, 2, 0, 4)
    step_vl.addWidget(acq_container)
    acq_container.setVisible(False)

    # Exposure
    exp_spin = QSpinBox()
    exp_spin.setRange(1, 60000)
    exp_spin.setSuffix(" ms")
    exp_spin.setValue(1000)
    acq_form.addRow("Exposure:", exp_spin)

    # Save toggle
    save_chk = QCheckBox("Save to file")
    save_chk.setChecked(True)
    acq_form.addRow("", save_chk)

    # Flip
    flip_v_val = QCheckBox("Vertical")
    flip_v_val.setChecked(True)
    flip_h_val = QCheckBox("Horizontal")
    flip_row = QWidget()
    _hl_flip = QHBoxLayout(flip_row)
    _hl_flip.setContentsMargins(0, 0, 0, 0)
    _hl_flip.addWidget(flip_v_val)
    _hl_flip.addWidget(flip_h_val)
    _hl_flip.addStretch()
    acq_form.addRow("Flip:", flip_row)

    # Dark correction
    dark_en_val = QCheckBox("Enable")
    dark_btn = _browse_btn()
    dark_edit, dark_file_row = _file_row("dark .tif file", dark_btn)
    dark_btn.clicked.connect(
        lambda: (p := QFileDialog.getOpenFileName(
            w, "Dark Image", dark_edit.text() or "",
            "TIFF (*.tif *.tiff);;All (*)")[0]) and dark_edit.setText(p)
    )
    dark_en_row = QWidget()
    _hl_dark = QHBoxLayout(dark_en_row)
    _hl_dark.setContentsMargins(0, 0, 0, 0)
    _hl_dark.addWidget(dark_en_val)
    _hl_dark.addStretch()
    acq_form.addRow("Dark:", dark_en_row)
    acq_form.addRow("Dark file:", dark_file_row)

    # Defect correction
    defect_en_val = QCheckBox("Enable")
    defect_en_val.setChecked(True)
    defect_kernel_combo = QComboBox()
    defect_kernel_combo.addItems(["3×3", "4×4", "5×5", "6×6"])
    defect_btn = _browse_btn()
    defect_edit, defect_file_row = _file_row("XFPCAP01 defect .txt file", defect_btn)
    defect_btn.clicked.connect(
        lambda: (p := QFileDialog.getOpenFileName(
            w, "Defect File", defect_edit.text() or "",
            "Text (*.txt);;All (*)")[0]) and defect_edit.setText(p)
    )
    defect_en_row = QWidget()
    _hl_defect = QHBoxLayout(defect_en_row)
    _hl_defect.setContentsMargins(0, 0, 0, 0)
    _hl_defect.addWidget(defect_en_val)
    _hl_defect.addWidget(defect_kernel_combo)
    _hl_defect.addStretch()
    acq_form.addRow("Defect:", defect_en_row)
    acq_form.addRow("Defect file:", defect_file_row)

    def _sync_correction_rows(_=None) -> None:
        dark_on = dark_en_val.isChecked()
        defect_on = defect_en_val.isChecked()
        for widget, on in ((dark_file_row, dark_on),
                           (acq_form.labelForField(dark_file_row), dark_on),
                           (defect_kernel_combo, defect_on),
                           (defect_file_row, defect_on),
                           (acq_form.labelForField(defect_file_row), defect_on)):
            widget.setEnabled(on)

    dark_en_val.toggled.connect(_sync_correction_rows)
    defect_en_val.toggled.connect(_sync_correction_rows)
    _sync_correction_rows()

    # ──────────────────────────────────────────────────────────────────────
    # Oscillation settings sub-section
    # ──────────────────────────────────────────────────────────────────────
    chk_osc = QCheckBox("Change Oscillation Settings")
    step_vl.addWidget(chk_osc)

    osc_container = QWidget()
    osc_form = QFormLayout(osc_container)
    osc_form.setSpacing(4)
    osc_form.setContentsMargins(16, 2, 0, 4)
    step_vl.addWidget(osc_container)
    osc_container.setVisible(False)

    osc_en_val = QCheckBox("Oscillate sample stage (Ch11)")
    osc_form.addRow("Oscillation:", osc_en_val)

    osc_pos_row = QWidget()
    osc_pos_layout = QHBoxLayout(osc_pos_row)
    osc_pos_layout.setContentsMargins(0, 0, 0, 0)
    osc_pos_layout.setSpacing(6)
    osc_pos_a_spin = QDoubleSpinBox()
    osc_pos_a_spin.setRange(-180.0, 180.0)
    osc_pos_a_spin.setValue(-5.0)
    osc_pos_a_spin.setSuffix("°")
    osc_pos_a_spin.setDecimals(2)
    osc_pos_b_spin = QDoubleSpinBox()
    osc_pos_b_spin.setRange(-180.0, 180.0)
    osc_pos_b_spin.setValue(20.0)
    osc_pos_b_spin.setSuffix("°")
    osc_pos_b_spin.setDecimals(2)
    osc_pos_layout.addWidget(QLabel("A:"))
    osc_pos_layout.addWidget(osc_pos_a_spin)
    osc_pos_layout.addSpacing(8)
    osc_pos_layout.addWidget(QLabel("B:"))
    osc_pos_layout.addWidget(osc_pos_b_spin)
    osc_pos_layout.addStretch()
    osc_form.addRow("Pos (deg):", osc_pos_row)

    osc_ds_row = QWidget()
    osc_ds_layout = QHBoxLayout(osc_ds_row)
    osc_ds_layout.setContentsMargins(0, 0, 0, 0)
    osc_ds_layout.setSpacing(6)
    osc_dwell_spin = QSpinBox()
    osc_dwell_spin.setRange(0, 60000)
    osc_dwell_spin.setValue(0)
    osc_dwell_spin.setSuffix(" ms")
    osc_dwell_spin.setFixedWidth(80)
    osc_ds_layout.addWidget(QLabel("Dwell:"))
    osc_ds_layout.addWidget(osc_dwell_spin)
    osc_ds_layout.addSpacing(12)
    osc_ds_layout.addWidget(QLabel("Speed:"))
    osc_speed_group = QButtonGroup(w)
    for spd in ("H", "M", "L"):
        rb = QRadioButton(spd)
        osc_speed_group.addButton(rb)
        osc_ds_layout.addWidget(rb)
        if spd == "M":
            rb.setChecked(True)
    osc_ds_layout.addStretch()
    osc_form.addRow("Dwell / Speed:", osc_ds_row)

    def _sync_osc_rows(checked: bool) -> None:
        for row in (osc_pos_row, osc_ds_row):
            osc_form.setRowVisible(row, checked)

    osc_en_val.toggled.connect(_sync_osc_rows)
    _sync_osc_rows(osc_en_val.isChecked())

    # ── Warning label ──────────────────────────────────────────────────────
    warn_label = QLabel("[Caution] Please select at least one of the options above.")
    warn_label.setStyleSheet("color: #c0392b; font-weight: bold;")
    warn_label.setWordWrap(True)
    step_vl.addWidget(warn_label)
    warn_label.setVisible(False)

    outer.addStretch()

    # ── Visibility / validity state ───────────────────────────────────────
    def _update_state(_=None) -> None:
        use_global = chk_use_global.isChecked()
        step_container.setVisible(not use_global)
        acq_container.setVisible(chk_acq.isChecked() and not use_global)
        osc_container.setVisible(chk_osc.isChecked() and not use_global)
        warn_label.setVisible(
            not use_global and not chk_acq.isChecked() and not chk_osc.isChecked()
        )
        w.validity_changed.emit(
            use_global or chk_acq.isChecked() or chk_osc.isChecked()
        )

    chk_use_global.toggled.connect(_update_state)
    chk_acq.toggled.connect(_update_state)
    chk_osc.toggled.connect(_update_state)
    w.refresh_validity = _update_state  # called by dialog on page switch

    # ── fill / build ──────────────────────────────────────────────────────

    def fill(a: TakeXrdAction) -> None:
        has_acq = (
            a.exposure_ms is not None
            or a.flip_v is not None
            or a.dark_enabled is not None
            or a.defect_enabled is not None
        )
        has_osc = a.oscillate is not None
        chk_use_global.setChecked(not has_acq and not has_osc)
        chk_acq.setChecked(has_acq)
        chk_osc.setChecked(has_osc)

        if a.exposure_ms is not None:
            exp_spin.setValue(a.exposure_ms)
        save_chk.setChecked(a.save)
        if a.flip_v is not None:
            flip_v_val.setChecked(a.flip_v)
        if a.flip_h is not None:
            flip_h_val.setChecked(a.flip_h)
        if a.dark_enabled is not None:
            dark_en_val.setChecked(a.dark_enabled)
            dark_edit.setText(a.dark_file or "")
        if a.defect_enabled is not None:
            defect_en_val.setChecked(a.defect_enabled)
            defect_edit.setText(a.defect_file or "")
            if a.defect_kernel is not None and 3 <= a.defect_kernel <= 6:
                defect_kernel_combo.setCurrentIndex(a.defect_kernel - 3)
        if a.oscillate is not None:
            osc_en_val.setChecked(a.oscillate)
        if a.osc_pos_a_deg is not None:
            osc_pos_a_spin.setValue(a.osc_pos_a_deg)
        if a.osc_pos_b_deg is not None:
            osc_pos_b_spin.setValue(a.osc_pos_b_deg)
        if a.osc_dwell_ms is not None:
            osc_dwell_spin.setValue(a.osc_dwell_ms)
        if a.osc_speed is not None:
            for btn in osc_speed_group.buttons():
                if btn.text() == a.osc_speed:
                    btn.setChecked(True)
                    break
        _update_state()

    def _get_osc_speed() -> str:
        return next(
            (btn.text() for btn in osc_speed_group.buttons() if btn.isChecked()), "M"
        )

    def build() -> TakeXrdAction | None:
        use_global = chk_use_global.isChecked()
        has_acq = chk_acq.isChecked()
        has_osc = chk_osc.isChecked()
        if not use_global and not has_acq and not has_osc:
            return None
        return TakeXrdAction(
            exposure_ms=exp_spin.value() if has_acq else None,
            save=save_chk.isChecked() if has_acq else True,
            flip_v=flip_v_val.isChecked() if has_acq else None,
            flip_h=flip_h_val.isChecked() if has_acq else None,
            dark_enabled=dark_en_val.isChecked() if has_acq else None,
            dark_file=(dark_edit.text().strip() or None) if has_acq else None,
            defect_enabled=defect_en_val.isChecked() if has_acq else None,
            defect_file=(defect_edit.text().strip() or None) if has_acq else None,
            defect_kernel=int(defect_kernel_combo.currentText()[0]) if has_acq else None,
            oscillate=osc_en_val.isChecked() if has_osc else None,
            osc_pos_a_deg=osc_pos_a_spin.value() if has_osc else None,
            osc_pos_b_deg=osc_pos_b_spin.value() if has_osc else None,
            osc_dwell_ms=osc_dwell_spin.value() if has_osc else None,
            osc_speed=_get_osc_speed() if has_osc else None,
        )

    return _Page(w, fill, build)


def _page_take_dark() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    exp = QSpinBox()
    exp.setRange(1, 60_000)
    exp.setValue(1000)
    exp.setSuffix(" ms")
    form.addRow("Exposure:", exp)

    def fill(a: TakeDarkAction):
        exp.setValue(a.exposure_ms)

    def build() -> TakeDarkAction:
        return TakeDarkAction(exposure_ms=exp.value())

    return _Page(w, fill, build)


def _page_take_spectrum(
    positions: tuple[str, ...] = (), *, compression: bool = False,
    decompression: bool = False, relative: bool = False,
    available_loop_vars: tuple[str, ...] = (),
) -> _Page:
    guided = compression or decompression
    if relative:
        guided_type = (DecompressByRelativePressureUsingRubyAction if decompression
                       else CompressByRelativePressureUsingRubyAction)
    else:
        guided_type = (DecompressToTargetPressureUsingRubyAction if decompression
                       else CompressToTargetPressureUsingRubyAction)
    class _TakeSpectrumWidget(QWidget):
        validity_changed = pyqtSignal(bool)

    w = _TakeSpectrumWidget()
    if guided:
        layout = QVBoxLayout(w)
        target_group = QGroupBox("Target sample pressure")
        target_form = QFormLayout(target_group)
        pace_group = QGroupBox("PACE5000 settings")
        pace_form = QFormLayout(pace_group)
        ruby_group = QGroupBox("ruby measurement settings")
        form = QFormLayout(ruby_group)
        for group in (target_group, pace_group, ruby_group):
            layout.addWidget(group)
        layout.addStretch()
    else:
        layout = QVBoxLayout(w)
        measurement_group = QGroupBox("Ruby measurement settings")
        form = QFormLayout(measurement_group)
        stop_group = QGroupBox("Pressure-based sequence stop")
        stop_form = QFormLayout(stop_group)
        layout.addWidget(measurement_group)
        layout.addWidget(stop_group)
        layout.addStretch()
    save = QCheckBox("Save spectra that fail quality checks too")
    save.setChecked(not guided)
    save.setToolTip(
        "Spectra that pass the fit, saturation and R² checks are always saved as NPZ, CSV and PNG. "
        "Enable this to also save failed attempts. Nearby-search spectra are never saved."
    )
    position = QComboBox()
    for name in positions:
        position.addItem(name, name)
    position.setPlaceholderText("No registered ruby positions")
    position.wheelEvent = lambda event: event.ignore()
    all_positions = QCheckBox("Measure all registered ruby positions")
    # Default design: measure every registered ruby unless the user
    # explicitly unticks this to pick a single position.
    all_positions.setChecked(True)
    position_note = QLabel()
    position_note.setWordWrap(True)
    chk_exposure, exposure, exposure_row = _opt_float(0.01, 5.0, 0.1, 3)
    exposure.setSuffix(" s")
    chk_gain, gain_max, gain_row = _opt_int(10)
    chk_gain.setText("Use Global Settings")
    gain_max.setRange(1, 1000)
    stop_on_pressure = QCheckBox("Stop sequence when ruby pressure reaches target")
    stop_target = _float_spin(0.001, 1000.0, 1.0, 3)
    stop_target.setSuffix(" GPa")
    stop_tolerance = _float_spin(0.0, 999.999, 0.1, 3)
    stop_tolerance.setSuffix(" GPa")
    stop_note = QLabel()
    stop_note.setWordWrap(True)
    target_sample = _float_spin(0.001, 1000.0, 1.0, 3)
    target_sample.setSuffix(" GPa")
    target_const, target_var, target_combo, target_row = _val_or_var(
        target_sample, available_loop_vars if guided and not relative else (),
    )
    # Relative steps: the target is the first ruby reading ± this change.
    sample_change = _float_spin(0.001, 1000.0, 0.2, 3)
    sample_change.setSuffix(" GPa")
    sample_limit = _float_spin(0.0 if decompression else 0.001, 1000.0,
                               0.0 if decompression else 1.0, 3)
    sample_limit.setSuffix(" GPa")
    sample_limit_key = ("min_allowed_sample_pressure_gpa" if decompression
                        else "max_allowed_sample_pressure_gpa")
    relative_note = QLabel(
        "The first ruby reading P0 sets the target P0 "
        + ("−" if decompression else "+") + " change. A ruby pressure "
        + ("below the minimum" if decompression else "above the maximum")
        + " allowed sample pressure returns to the XRD position and stops the sequence."
    )
    relative_note.setWordWrap(True)

    def sample_goal_kwargs(*, preview: bool) -> dict:
        if relative:
            return {"sample_pressure_change_gpa": sample_change.value(),
                    sample_limit_key: sample_limit.value()}
        if preview:
            return {"target_sample_pressure_gpa": (
                1.0 if target_var is not None and target_var.isChecked()
                else target_sample.value()
            )}
        return {"target_sample_pressure_gpa": _get_val_or_var(
            target_var, target_combo, target_sample,
        )}
    gas_increment = _float_spin(0.0001, 1000.0, 0.1, 4)
    gas_unit = _combo("MPa", "Bar")
    stabilisation = _float_spin(0.0, 99999.0, 10.0, 1)
    stabilisation.setSuffix(" s")
    gas_maximum = _float_spin(0.0 if decompression else 0.0001, 9999.0,
                              0.1 if decompression else 5.5, 4)
    use_current_rate = QCheckBox("Use current PACE5000 slew rate")
    use_current_rate.setChecked(True)
    gas_rate = _float_spin(0.0001, 100.0, 0.1, 4)
    gas_rate_unit = _combo("MPa/min", "Bar/min")
    gas_tolerance = _float_spin(0.0001, 10.0, 0.001, 4)
    compression_note = QLabel()
    compression_note.setWordWrap(True)
    use_current_rate.toggled.connect(lambda checked: gas_rate.setEnabled(not checked))
    use_current_rate.toggled.connect(lambda checked: gas_rate_unit.setEnabled(not checked))
    gas_rate.setEnabled(False)
    gas_rate_unit.setEnabled(False)
    search = QCheckBox("Search best position nearby")
    use_global_search = QCheckBox("Use Global Settings for nearby search")
    use_global_search.setChecked(True)
    search_when = QComboBox()
    search_when.addItem("Always", "always")
    search_when.addItem("If initial fit fails or R² is below threshold", "on_low_quality")
    search_when.wheelEvent = lambda event: event.ignore()
    search_axes: dict[int, tuple[QCheckBox, QDoubleSpinBox, QSpinBox]] = {}
    search_rows: dict[int, QWidget] = {}
    existing_steps: dict[int, float] | None = None
    search_preview = QLabel()
    search_preview.setWordWrap(True)
    for ch in (3, 4, 5):
        selected = QCheckBox(f"Ch{ch}")
        selected.setChecked(ch in (4, 5))
        width = _float_spin(0.1, 100.0, 10.0, 1)
        width.setSuffix(" µm")
        step = make_step_spin(ch)
        step_label = QLabel(f"= {step_um(step, ch):g} µm")
        step.valueChanged.connect(
            lambda _, spin=step, channel=ch, label=step_label:
                label.setText(f"= {step_um(spin, channel):g} µm")
        )
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.addWidget(selected)
        row_layout.addWidget(width)
        row_layout.addWidget(QLabel("step:"))
        row_layout.addWidget(step)
        row_layout.addWidget(step_label)
        search_axes[ch] = (selected, width, step)
        search_rows[ch] = row

    def update_search_controls(*_args) -> None:
        compression_valid = True
        if guided:
            preview_compression = guided_type(
                position_name=position.currentData() or "Default",
                **sample_goal_kwargs(preview=True),
                gas_pressure_increment=gas_increment.value(),
                gas_pressure_unit=gas_unit.currentText(),
                stabilisation_duration_s=stabilisation.value(),
                **({"min_allowed_gas_pressure": gas_maximum.value()} if decompression else
                   {"max_allowed_gas_pressure": gas_maximum.value()}),
                gas_pressure_rate=(None if use_current_rate.isChecked()
                                   else gas_rate.value()),
                gas_pressure_rate_unit=gas_rate_unit.currentText(),
                gas_pressure_tolerance=gas_tolerance.value(),
            )
            compression_error = compression_rules.parameters_error(preview_compression)
            compression_valid = compression_error is None
            compression_note.setText(compression_error or "")
        stop_target.setEnabled(stop_on_pressure.isChecked())
        stop_tolerance.setEnabled(stop_on_pressure.isChecked())
        stop_valid = (not stop_on_pressure.isChecked()
                      or stop_tolerance.value() < stop_target.value())
        stop_note.setText(
            f"Stop at the first valid ruby pressure ≥ "
            f"{stop_target.value() - stop_tolerance.value():g} GPa. "
            "PACE5000 remains in Control mode at its last setpoint."
            if stop_valid else "Tolerance must be lower than the target pressure."
        )
        stop_note.setVisible(stop_on_pressure.isChecked())
        position.setEnabled(guided or not all_positions.isChecked())
        position_valid = bool(positions) and (
            (all_positions.isChecked() and not guided) or position.currentData() in positions
        )
        if not positions:
            position_note.setText("Register a ruby position in Global Settings > Sample Positions first.")
        elif not position_valid:
            position_note.setText("The previous ruby position is no longer registered. Choose a registered position.")
        position_note.setVisible(not position_valid)
        custom_search = not use_global_search.isChecked()
        search.setEnabled(custom_search)
        search_when.setEnabled(custom_search and search.isChecked())
        for selected, width, step in search_axes.values():
            selected.setEnabled(custom_search and search.isChecked())
            width.setEnabled(custom_search and search.isChecked() and selected.isChecked())
            step.setEnabled(custom_search and search.isChecked() and selected.isChecked())
        if not custom_search:
            search_preview.setText("Using Ruby Fluorescence Settings nearby search")
            w.validity_changed.emit(position_valid and stop_valid and compression_valid)
            return
        if not search.isChecked():
            search_preview.setText("")
            w.validity_changed.emit(position_valid and stop_valid and compression_valid)
            return
        preview = TakeSpectrumAction(
            search_best_position_nearby=True,
            search_when=search_when.currentData(),
            search_channels=tuple(ch for ch in (3, 4, 5) if search_axes[ch][0].isChecked()),
            **{f"search_range_ch{ch}_um": search_axes[ch][1].value() for ch in (3, 4, 5)},
            **{f"search_step_ch{ch}_um": step_um(search_axes[ch][2], ch)
               for ch in (3, 4, 5)},
        )
        try:
            axes = build_search_axes(preview)
            points = 1
            for _, offsets in axes:
                points *= len(offsets)
            if search_when.currentData() == "on_low_quality":
                search_preview.setText(
                    f"1 initial fitted spectrum; {points} scan spectra + 1 final spectrum if quality is low"
                )
            else:
                search_preview.setText(f"{points} scan spectra + 1 final spectrum")
            w.validity_changed.emit(position_valid and stop_valid and compression_valid)
        except (TypeError, ValueError, OverflowError) as exc:
            search_preview.setText(str(exc))
            w.validity_changed.emit(False)

    w.refresh_validity = update_search_controls

    search.toggled.connect(update_search_controls)
    use_global_search.toggled.connect(update_search_controls)
    stop_on_pressure.toggled.connect(update_search_controls)
    stop_target.valueChanged.connect(update_search_controls)
    stop_tolerance.valueChanged.connect(update_search_controls)
    all_positions.toggled.connect(update_search_controls)
    position.currentIndexChanged.connect(update_search_controls)
    search_when.currentIndexChanged.connect(update_search_controls)
    for selected, _, _ in search_axes.values():
        selected.toggled.connect(update_search_controls)
    for _, width, _ in search_axes.values():
        width.valueChanged.connect(update_search_controls)
    for _, _, step in search_axes.values():
        step.valueChanged.connect(update_search_controls)
    if guided:
        for spin in (target_sample, sample_change, sample_limit, gas_increment,
                     stabilisation, gas_maximum, gas_rate, gas_tolerance):
            spin.valueChanged.connect(update_search_controls)
        if target_var is not None:
            target_var.toggled.connect(update_search_controls)
            target_combo.currentIndexChanged.connect(update_search_controls)
        for combo in (gas_unit, gas_rate_unit):
            combo.currentIndexChanged.connect(update_search_controls)
        use_current_rate.toggled.connect(update_search_controls)
    form.addRow("", save)
    form.addRow("Ruby position:", position)
    if not guided:
        form.addRow("", all_positions)
    form.addRow("", position_note)
    form.addRow("Exposure time:", exposure_row)
    form.addRow("Maximum EM Gain:", gain_row)
    if guided:
        if relative:
            target_form.addRow("Sample pressure change:", sample_change)
            target_form.addRow("Min allowed sample pressure:" if decompression else
                        "Max allowed sample pressure:", sample_limit)
            target_form.addRow("", relative_note)
        else:
            target_form.addRow("Target sample pressure:", target_row)
        pace_form.addRow("Gas pressure increment:", gas_increment)
        pace_form.addRow("Gas pressure unit:", gas_unit)
        pace_form.addRow("Pressure stabilisation duration:", stabilisation)
        pace_form.addRow("Min allowed gas pressure:" if decompression else
                    "Max allowed gas pressure:", gas_maximum)
        pace_form.addRow("", use_current_rate)
        pace_form.addRow("Gas pressure rate:", gas_rate)
        pace_form.addRow("Rate unit:", gas_rate_unit)
        pace_form.addRow("Arrival tolerance:", gas_tolerance)
        pace_form.addRow("", compression_note)
    else:
        stop_form.addRow("", stop_on_pressure)
        stop_form.addRow("Target pressure:", stop_target)
        stop_form.addRow("Tolerance:", stop_tolerance)
        stop_form.addRow("", stop_note)
    form.addRow("", search)
    form.addRow("", use_global_search)
    form.addRow("Search timing:", search_when)
    form.addRow("", QLabel("Search ranges are full widths around the registered ruby position."))
    for ch in (3, 4, 5):
        form.addRow(f"Ch{ch} full range:", search_rows[ch])
    form.addRow("", search_preview)
    update_search_controls()

    def fill(a: TakeSpectrumAction) -> None:
        nonlocal existing_steps
        existing_steps = {ch: getattr(a, f"search_step_ch{ch}_um") for ch in (3, 4, 5)}
        save.setChecked(a.save)
        index = position.findData(a.position_name)
        position.setCurrentIndex(index if index >= 0 else -1)
        all_positions.setChecked(a.all_positions)
        if guided and isinstance(a, CompressToTargetPressureUsingRubyAction):
            if relative:
                sample_change.setValue(a.sample_pressure_change_gpa)
                sample_limit.setValue(getattr(a, sample_limit_key))
            else:
                _set_val_or_var(
                    target_const, target_var, target_combo, target_sample,
                    a.target_sample_pressure_gpa,
                )
            gas_increment.setValue(a.gas_pressure_increment)
            gas_unit.setCurrentText(a.gas_pressure_unit)
            stabilisation.setValue(a.stabilisation_duration_s)
            gas_maximum.setValue(a.min_allowed_gas_pressure if decompression
                                 else a.max_allowed_gas_pressure)
            use_current_rate.setChecked(a.gas_pressure_rate is None)
            if a.gas_pressure_rate is not None:
                gas_rate.setValue(a.gas_pressure_rate)
            gas_rate_unit.setCurrentText(a.gas_pressure_rate_unit)
            gas_tolerance.setValue(a.gas_pressure_tolerance)
        if a.exposure_time_s is not None:
            chk_exposure.setChecked(False)
            exposure.setValue(a.exposure_time_s)
        chk_gain.setChecked(a.em_gain_max is None)
        if a.em_gain_max is not None:
            gain_max.setValue(a.em_gain_max)
        stop_on_pressure.setChecked(a.stop_pressure_target_gpa is not None)
        if a.stop_pressure_target_gpa is not None:
            stop_target.setValue(a.stop_pressure_target_gpa)
            stop_tolerance.setValue(a.stop_pressure_tolerance_gpa)
        for ch, (selected, width, step) in search_axes.items():
            selected.setChecked(ch in a.search_channels)
            width.setValue(getattr(a, f"search_range_ch{ch}_um"))
            set_step_um(step, ch, getattr(a, f"search_step_ch{ch}_um"))
        search.setChecked(a.search_best_position_nearby)
        use_global_search.setChecked(a.use_global_search)
        search_when.setCurrentIndex(max(0, search_when.findData(a.search_when)))
        update_search_controls()

    def build() -> TakeSpectrumAction | None:
        if not positions or ((guided or not all_positions.isChecked())
                             and position.currentData() not in positions):
            return None
        if stop_on_pressure.isChecked() and stop_tolerance.value() >= stop_target.value():
            return None
        steps = (existing_steps if existing_steps is not None
                 and (not search.isChecked() or use_global_search.isChecked())
                 else {ch: step_um(search_axes[ch][2], ch) for ch in (3, 4, 5)})
        ruby_kwargs = dict(
            save=save.isChecked(),
            position_name=position.currentData() or "Default",
            all_positions=all_positions.isChecked() and not guided,
            exposure_time_s=None if chk_exposure.isChecked() else exposure.value(),
            em_gain_max=None if chk_gain.isChecked() else gain_max.value(),
            stop_pressure_target_gpa=stop_target.value() if stop_on_pressure.isChecked() else None,
            stop_pressure_tolerance_gpa=stop_tolerance.value() if stop_on_pressure.isChecked() else 0.0,
            search_best_position_nearby=search.isChecked(),
            use_global_search=use_global_search.isChecked(),
            search_when=search_when.currentData(),
            search_channels=tuple(ch for ch in (3, 4, 5) if search_axes[ch][0].isChecked()),
            search_range_ch3_um=search_axes[3][1].value(),
            search_range_ch4_um=search_axes[4][1].value(),
            search_range_ch5_um=search_axes[5][1].value(),
            search_step_ch3_um=steps[3],
            search_step_ch4_um=steps[4],
            search_step_ch5_um=steps[5],
        )
        if guided:
            action = guided_type(
                **ruby_kwargs,
                **sample_goal_kwargs(preview=False),
                gas_pressure_increment=gas_increment.value(),
                gas_pressure_unit=gas_unit.currentText(),
                stabilisation_duration_s=stabilisation.value(),
                **({"min_allowed_gas_pressure": gas_maximum.value()} if decompression else
                   {"max_allowed_gas_pressure": gas_maximum.value()}),
                gas_pressure_rate=(None if use_current_rate.isChecked()
                                   else gas_rate.value()),
                gas_pressure_rate_unit=gas_rate_unit.currentText(),
                gas_pressure_tolerance=gas_tolerance.value(),
            )
            preview_action = (compression_rules.resolve_target_pressure(
                action, {action.target_sample_pressure_gpa: 1.0},
            ) if isinstance(action.target_sample_pressure_gpa, str) else action)
            if compression_rules.parameters_error(preview_action):
                return None
        else:
            action = TakeSpectrumAction(**ruby_kwargs)
        if not action.use_global_search:
            try:
                build_search_axes(action)
            except (TypeError, ValueError, OverflowError):
                return None
        return action

    if guided:
        class _RubyScrollArea(QScrollArea):
            validity_changed = pyqtSignal(bool)

        scroll = _RubyScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(w)
        scroll.setMinimumHeight(460)
        w.validity_changed.connect(scroll.validity_changed)
        scroll.refresh_validity = update_search_controls
        return _Page(scroll, fill, build)
    return _Page(w, fill, build)


def _page_autofocus_ch7() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    defaults = AutofocusCh7Action()
    controls = {
        "range_um": _float_spin(0.2, 9999, defaults.range_um, dec=1),
        "step_um": _float_spin(0.2, 9999, defaults.step_um, dec=1),
        "speed": _combo("L", "M", "H", default=defaults.speed),
        "method": _combo("laplacian", "tenengrad", default=defaults.method),
        "n_frames": _int_spin(1, 10, defaults.n_frames),
        "peak_method": _combo("highest", "gaussian", default=defaults.peak_method),
    }
    for label, control in zip(
        ("Half-range (±µm):", "Step (µm):", "Ch7 speed:", "Sharpness metric:",
         "Average frames:", "Peak selection:"), controls.values(),
    ):
        form.addRow(label, control)
    note = QLabel("Focuses with microscope Ch7 only; sample Ch3/4/5 stay stationary. "
                  "Stop sample following before this step. Ruby measurement retains "
                  "its usual image alignment and registered-position moves.")
    note.setWordWrap(True)
    form.addRow(note)

    def fill(a: AutofocusCh7Action):
        for key, widget in controls.items():
            value = getattr(a, key)
            if isinstance(widget, QComboBox):
                widget.setCurrentText(value)
            else:
                widget.setValue(value)

    def build() -> AutofocusCh7Action | None:
        values = {key: (widget.currentText() if isinstance(widget, QComboBox)
                        else widget.value()) for key, widget in controls.items()}
        try:
            return AutofocusCh7Action.from_dict(values)
        except ValueError:
            return None

    return _Page(w, fill, build)


def _page_save_reference_image() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    chk_path, le_path, row_path = _opt_str("__localdata/reference_frame.png")
    cam = QSpinBox()
    cam.setRange(0, 9)
    form.addRow("Save path:", row_path)
    form.addRow("Camera index:", cam)

    def fill(a: SaveReferenceImageAction):
        if a.path is not None:
            chk_path.setChecked(False)
            le_path.setText(a.path)
        cam.setValue(a.camera_index)

    def build() -> SaveReferenceImageAction:
        path = None if chk_path.isChecked() else (le_path.text() or None)
        return SaveReferenceImageAction(path=path, camera_index=cam.value())

    return _Page(w, fill, build)


def _page_save_snapshot() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    form.addRow(QLabel("The snapshot is saved to the run's photo folder."))

    def fill(a: SaveSnapshotAction):
        pass

    def build() -> SaveSnapshotAction:
        return SaveSnapshotAction()

    return _Page(w, fill, build)


def _page_start_following() -> _Page:
    """start_following has no editable fields here — every value (reference
    image, interval, autofocus, …) is either taken from Global Settings or
    only settable via the Script tab. `fill()` still records the action
    being edited so `build()` can hand it back unchanged: previously this
    page's `build()` unconditionally returned a fresh, all-defaults
    StartFollowingAction(), so simply opening an existing step (one authored
    via DSL/JSON with e.g. autofocus_enabled=False) and clicking OK silently
    reset every one of its fields back to their defaults."""
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.addWidget(QLabel(
        "Start background sample-following. Settings not shown here (reference "
        "image, interval, autofocus, …) are taken from Global Settings unless "
        "this step already has its own per-field overrides (set via the Script "
        "tab) — editing here does not change or clear them."
    ))
    vl.addStretch()
    original: list[StartFollowingAction | None] = [None]

    def fill(a: StartFollowingAction) -> None:
        original[0] = a

    def build() -> StartFollowingAction:
        return original[0] if original[0] is not None else StartFollowingAction()

    return _Page(w, fill, build)


def _page_follow_sample_position() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    spin_dur, unit_dur, row_dur = _dur_row(30.0, "min")
    form.addRow("Duration:", row_dur)
    note = QLabel(
        "Other follow settings (reference image, interval, autofocus, …) are "
        "not shown here — editing an existing step preserves whatever it "
        "already has; change them via the Script tab."
    )
    note.setWordWrap(True)
    form.addRow(note)
    original: list[FollowSampleAction | None] = [None]

    def fill(a: FollowSampleAction) -> None:
        original[0] = a
        if a.duration_s >= 60 and a.duration_s % 60 == 0:
            spin_dur.setValue(a.duration_s / 60); unit_dur.setCurrentText("min")
        else:
            spin_dur.setValue(a.duration_s); unit_dur.setCurrentText("s")

    def build() -> FollowSampleAction:
        d = spin_dur.value()
        dur_s = d * 60 if unit_dur.currentText() == "min" else d
        if original[0] is not None:
            return dataclasses.replace(original[0], duration_s=dur_s)
        return FollowSampleAction(duration_s=dur_s)

    return _Page(w, fill, build)


def _page_align_to_reference() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    chk_af = QCheckBox("Ch3: run autofocus after XY correction")
    chk_af.setChecked(True)
    chk_ch4 = QCheckBox("Ch4: apply XY correction")
    chk_ch4.setChecked(True)
    chk_ch5 = QCheckBox("Ch5: apply XY correction")
    chk_ch5.setChecked(True)
    channels = QWidget()
    channels_layout = QVBoxLayout(channels)
    channels_layout.setContentsMargins(0, 0, 0, 0)
    for checkbox in (chk_af, chk_ch4, chk_ch5):
        channels_layout.addWidget(checkbox)
    form.addRow("Channels to move:", channels)
    note = QLabel(
        "Aligns the sample to the reference image once (one follow correction "
        "cycle) and proceeds to the next step. Unchecked channels are never "
        "moved by this step, including during gasket detection recovery. "
        "Alignment acceptance criteria still apply to the full image. "
        "Other settings (reference "
        "image, threshold, autofocus range, …) are taken from Global Settings "
        "unless this step already has its own overrides (set via the Script "
        "tab) — editing here preserves them."
    )
    note.setWordWrap(True)
    form.addRow(note)
    original: list[AlignToReferenceAction | None] = [None]

    def fill(a: AlignToReferenceAction) -> None:
        original[0] = a
        chk_af.setChecked(a.autofocus_enabled)
        chk_ch4.setChecked(a.move_ch4)
        chk_ch5.setChecked(a.move_ch5)

    def build() -> AlignToReferenceAction:
        base = original[0] if original[0] is not None else AlignToReferenceAction()
        return dataclasses.replace(
            base, autofocus_enabled=chk_af.isChecked(),
            move_ch4=chk_ch4.isChecked(), move_ch5=chk_ch5.isChecked(),
        )

    return _Page(w, fill, build)


def _page_wait() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    spin_dur, unit_dur, row_dur = _dur_row(5.0, "min")
    form.addRow("Duration:", row_dur)

    def fill(a: WaitAction):
        if a.duration_s >= 60 and a.duration_s % 60 == 0:
            spin_dur.setValue(a.duration_s / 60); unit_dur.setCurrentText("min")
        else:
            spin_dur.setValue(a.duration_s); unit_dur.setCurrentText("s")

    def build() -> WaitAction:
        d = spin_dur.value()
        return WaitAction(duration_s=d * 60 if unit_dur.currentText() == "min" else d)

    return _Page(w, fill, build)


def _page_log_message() -> _Page:
    w = QWidget()
    form = QFormLayout(w)
    msg = QLineEdit()
    msg.setPlaceholderText("Enter log message")
    form.addRow("Message:", msg)

    def fill(a: LogAction):
        msg.setText(a.message)

    def build() -> LogAction | None:
        text = msg.text().strip()
        return LogAction(message=text) if text else None

    return _Page(w, fill, build)


# ── Page factory registry ──────────────────────────────────────────────────

# Ops whose page factory accepts `available_loop_vars` (see _val_or_var).
# All other factories remain zero-arg.
_LOOP_VAR_OPS: frozenset[str] = frozenset({
    "move_absolute", "move_relative", "set_pressure", "set_and_wait_pressure", "set_temperature", "set_and_wait_temperature",
})

# Ruby-guided PACE5000 steps share the take_spectrum page; only the
# absolute-target ones offer a loop variable (for the target).
_RUBY_GUIDED_OPS: frozenset[str] = frozenset({
    "compress_to_target_pressure_using_ruby",
    "decompress_to_target_pressure_using_ruby",
    "compress_by_relative_pressure_using_ruby",
    "decompress_by_relative_pressure_using_ruby",
})

_PAGE_FACTORIES: dict[str, Callable[[], _Page]] = {
    "move_absolute": _page_move_absolute,
    "move_relative": _page_move_relative,
    "set_speed": _page_set_speed,
    "normal_stop": lambda: _empty_page(
        "Decelerate-stop all stage channels (normal stop).",
        lambda: StageAction(operation="normal_stop"),
    ),
    "emergency_stop": lambda: _empty_page(
        "Stop all stage channels immediately (no deceleration).",
        lambda: StageAction(operation="emergency_stop"),
    ),
    "microscope_out_and_fpd_in": _page_microscope_out_fpd_in,
    "fpd_out_and_microscope_in": _page_fpd_out_microscope_in,
    "set_pressure": _page_set_pressure,
    "wait_pressure": _page_wait_pressure,
    "set_and_wait_pressure": _page_set_and_wait_pressure,
    "set_control_mode": _page_set_control_mode,
    "set_temperature": _page_set_temperature,
    "wait_temperature": _page_wait_temperature,
    "set_and_wait_temperature": _page_set_and_wait_temperature,
    "set_heater": _page_set_heater,
    "all_heaters_off": lambda: _empty_page(
        "Turn off all heaters (both channels).",
        AllHeatersOffAction,
    ),
    "take_xrd": _page_take_xrd,
    "take_dark": _page_take_dark,
    "take_spectrum": _page_take_spectrum,
    "compress_to_target_pressure_using_ruby": lambda: _page_take_spectrum(compression=True),
    "decompress_to_target_pressure_using_ruby": lambda: _page_take_spectrum(decompression=True),
    "compress_by_relative_pressure_using_ruby":
        lambda: _page_take_spectrum(compression=True, relative=True),
    "decompress_by_relative_pressure_using_ruby":
        lambda: _page_take_spectrum(decompression=True, relative=True),
    "autofocus_ch7": _page_autofocus_ch7,
    "save_snapshot": _page_save_snapshot,
    "save_reference_image": _page_save_reference_image,
    "start_following": _page_start_following,
    "stop_following": lambda: _empty_page(
        "Stop the background sample-following thread.",
        StopFollowingAction,
    ),
    "follow_sample_position": _page_follow_sample_position,
    "align_to_reference": _page_align_to_reference,
    "wait": _page_wait,
    "log_message": _page_log_message,
}


# ── Dialog ─────────────────────────────────────────────────────────────────

class StepEditorDialog(QDialog):
    """
    Dialog for adding or editing one sequence step.

    action=None  → new-step mode (device/op combos start at defaults)
    action=<obj> → edit mode (form pre-filled from the given action)

    available_loop_vars: names of loop variables in scope at the insertion
    point (empty outside any loop). Only affects the fields wrapped by
    _val_or_var (move_absolute/move_relative position/delta, set_pressure
    pressure, set_and_wait_pressure pressure, set_temperature value_k,
    set_and_wait_temperature value_k,
    compression target sample pressure) —
    everywhere else this is a no-op.
    """

    def __init__(
        self,
        action: Action | None = None,
        parent=None,
        available_loop_vars: tuple[str, ...] = (),
        spectrum_positions: tuple[str, ...] = (),
        global_positions=None,
        lakeshore_available: bool = True,
    ):
        super().__init__(parent)
        self.setWindowTitle("Edit Step" if action is not None else "Add Step")
        self.setMinimumWidth(440)

        self._available_loop_vars = tuple(available_loop_vars)
        self._spectrum_positions = tuple(spectrum_positions)
        self._lakeshore_available = lakeshore_available

        # Build all pages once; they are reused across device/op switches
        self._pages: dict[str, _Page] = {}
        for key in _ALL_OPS:
            if key in _LOOP_VAR_OPS:
                page = _PAGE_FACTORIES[key](self._available_loop_vars)
            elif key == "take_spectrum":
                page = _page_take_spectrum(self._spectrum_positions)
            elif key in _RUBY_GUIDED_OPS:
                page = _page_take_spectrum(
                    self._spectrum_positions,
                    compression=key.startswith("compress_"),
                    decompression=key.startswith("decompress_"),
                    relative="_by_relative_" in key,
                    available_loop_vars=self._available_loop_vars,
                )
            elif key in ("microscope_out_and_fpd_in", "fpd_out_and_microscope_in"):
                page = _PAGE_FACTORIES[key](global_positions)
            else:
                page = _PAGE_FACTORIES[key]()
            self._pages[key] = page
        self._op_stack_index: dict[str, int] = {
            key: i for i, key in enumerate(_ALL_OPS)
        }
        self._built_action: Action | None = None
        self._ok_btn: QPushButton | None = None
        self._validity_connected_op: str | None = None

        self._build_ui()

        if action is not None:
            self._fill(action)

    # ── UI construction ────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        sel_form = QFormLayout()
        self._dev_combo = _no_wheel(QComboBox())
        self._dev_combo.addItems(list(_DEVICE_OPS.keys()))
        if not self._lakeshore_available:
            item = self._dev_combo.model().item(self._dev_combo.findText("LakeShore"))
            item.setEnabled(False)
            item.setToolTip(
                "LakeShore 335 was not connected when ES opened. Connect it and reopen ES."
            )
        self._op_combo = _no_wheel(QComboBox())
        sel_form.addRow("Device:", self._dev_combo)
        sel_form.addRow("Operation:", self._op_combo)
        root.addLayout(sel_form)

        self._stack = QStackedWidget()
        for key in _ALL_OPS:
            self._stack.addWidget(self._pages[key].widget)
        root.addWidget(self._stack)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        self._ok_btn = btns.button(QDialogButtonBox.StandardButton.Ok)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

        self._dev_combo.currentTextChanged.connect(self._on_device_changed)
        self._op_combo.currentTextChanged.connect(self._on_op_changed)

        # Trigger initialisation
        self._on_device_changed(self._dev_combo.currentText())

    def _on_device_changed(self, device: str) -> None:
        available = self._lakeshore_available or device != "LakeShore"
        self._op_combo.setEnabled(available)
        self._stack.setEnabled(available)
        ops = _DEVICE_OPS.get(device, [])
        self._op_combo.blockSignals(True)
        self._op_combo.clear()
        self._op_combo.addItems(ops)
        self._op_combo.blockSignals(False)
        if ops:
            self._on_op_changed(ops[0])

    def _on_op_changed(self, op: str) -> None:
        idx = self._op_stack_index.get(op)
        if idx is not None:
            self._stack.setCurrentIndex(idx)
        self._connect_page_validity(op)

    # ── Page validity (OK button enable/disable) ───────────────────────

    def _connect_page_validity(self, op: str) -> None:
        if self._ok_btn is None:
            return
        if self._validity_connected_op is not None:
            prev = self._pages.get(self._validity_connected_op)
            if prev and hasattr(prev.widget, "validity_changed"):
                try:
                    prev.widget.validity_changed.disconnect(self._on_page_validity_changed)
                except TypeError:
                    pass
        self._validity_connected_op = None
        page = self._pages.get(op)
        if page and hasattr(page.widget, "validity_changed"):
            page.widget.validity_changed.connect(self._on_page_validity_changed)
            self._validity_connected_op = op
            if hasattr(page.widget, "refresh_validity"):
                page.widget.refresh_validity()
        else:
            self._on_page_validity_changed(True)

    def _on_page_validity_changed(self, is_valid: bool) -> None:
        if self._ok_btn is not None:
            self._ok_btn.setEnabled(is_valid and (
                self._lakeshore_available or self._dev_combo.currentText() != "LakeShore"
            ))

    # ── Fill (edit mode) ───────────────────────────────────────────────

    def _fill(self, action: Action) -> None:
        info = _action_to_device_op(action)
        if info is None:
            return
        device, op = info
        # Set device first (rebuilds op combo), then op
        self._dev_combo.setCurrentText(device)
        if op == "take_dark":
            # Keep previously saved dark steps editable without offering them
            # when adding a new step.
            self._op_combo.addItem(op)
        self._op_combo.setCurrentText(op)
        page = self._pages.get(op)
        if page is not None:
            page.fill(action)

    # ── OK handler ────────────────────────────────────────────────────

    def _on_ok(self) -> None:
        if not self._lakeshore_available and self._dev_combo.currentText() == "LakeShore":
            return
        op = self._op_combo.currentText()
        page = self._pages.get(op)
        if page is None:
            self.accept()
            return
        result = page.build()
        if result is None:
            QMessageBox.warning(
                self, "Incomplete", "Please fill in all required fields."
            )
            return
        self._built_action = result
        self.accept()

    # ── Public API ─────────────────────────────────────────────────────

    def get_action(self) -> Action | None:
        """Return the constructed Action after OK was pressed, or None."""
        return self._built_action
