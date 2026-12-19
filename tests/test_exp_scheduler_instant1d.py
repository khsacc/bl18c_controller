"""Hardware-free checks for shared XRD reduction and scheduler wiring."""
from __future__ import annotations

import os
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from apps.Rad_icon_2022.instant1d import (
    bins_for_width, excluded_angle_mask, find_spot_mask, reduce_frame, save_profile,
)
from apps.Rad_icon_2022.image_view import levels_to_qimage, tint_excluded_angles
from apps.Rad_icon_2022.radicon_ui import RadiconWindow
from apps.exp_scheduler.actions import TakeXrdAction
from apps.exp_scheduler.device_context import DeviceContext
from apps.exp_scheduler.runner import RunnerError, SequenceRunner
from apps.exp_scheduler.scheduler_settings import GlobalShutterSettings, GlobalXrdSettings
from apps.exp_scheduler.sequence import Sequence
from apps.exp_scheduler.validator.checks.action_params import check_xrd_params
from apps.exp_scheduler.validator.execution_trace import ExecutionTrace
from apps.exp_scheduler.validator.pre_validator import PreCheckResult
from apps.xrd_1d_reduction.masks import save_mask
from utils.pdindexer import Transport, Trigger


class FakeIntegrator:
    wavelength = 1e-10
    dist = 0.2

    def __init__(self):
        self.args = None

    def center_array(self, shape, *, unit, scale):
        assert unit == "2th_deg" and scale is True
        return np.array([[0.0, 0.01], [0.02, 0.03]])

    def integrate1d(self, image, **kwargs):
        self.args = image, kwargs
        return SimpleNamespace(radial=np.array([1.0, 1.5]),
                               intensity=np.array([10.0, 20.0]))


class SharedReductionTests(unittest.TestCase):
    def test_manual_pdi_send_keeps_displayed_filename_after_recompute(self):
        service = MagicMock()
        service.clipboard_available.return_value = True
        panel = SimpleNamespace(
            _img_info_label=MagicMock(), _render_preview=lambda: None,
            _maybe_run_instant_1d=lambda *_args, **_kwargs: None,
            _pdi_service=service,
            _pdi_send_chk=SimpleNamespace(isChecked=lambda: False),
            _pdi_send_now_btn=MagicMock(),
            _pdi_transport_combo=SimpleNamespace(currentData=lambda: Transport.CLIPBOARD),
            _instant1d_last_profile=None,
        )
        frame = np.ones((2, 2), dtype=np.uint16)
        result = SimpleNamespace(radial=np.array([1.0]), intensity=np.array([2.0]))

        RadiconWindow._display_image(panel, frame, "C:/measurements/sample_0042.tif",
                                     trigger=Trigger.SINGLE_SHOT)
        RadiconWindow._update_pdi_profile(panel, result, 1e-10, None,
                                          trigger=Trigger.RECOMPUTE)
        RadiconWindow._send_current_pdi_profile(panel, trigger=Trigger.MANUAL)
        self.assertEqual(service.send.call_args.args[0][0].name, "sample_0042")

        RadiconWindow._display_image(panel, frame, trigger=Trigger.LIVE)
        RadiconWindow._update_pdi_profile(panel, result, 1e-10, None,
                                          trigger=Trigger.RECOMPUTE)
        self.assertTrue(panel._instant1d_last_profile.name.startswith("BL18C_"))

    def test_radicon_window_uses_its_own_spot_switch_and_shared_threshold(self):
        ai = FakeIntegrator()
        state = SimpleNamespace(is_calibrated=lambda: True, integration_ai=ai,
                                spot_deviation_factor=4.5)
        panel = SimpleNamespace(
            _instant1d_chk=SimpleNamespace(isChecked=lambda: True),
            _instant1d_find_spots_chk=SimpleNamespace(isChecked=lambda: True),
            _poni_state=state,
            _instant1d_binwidth_spin=SimpleNamespace(value=lambda: 0.005),
            _instant1d_angle_limits=lambda: (2.0, 3.0),
            _get_cached_npt=lambda *_: 10,
            _instant1d_curve=SimpleNamespace(setData=lambda *_: None),
            _instant1d_autosave_chk=SimpleNamespace(isChecked=lambda: False),
            _update_pdi_profile=lambda *_ , **__: None,
        )
        with patch("apps.Rad_icon_2022.radicon_ui.reduce_frame", return_value=SimpleNamespace(
            radial=np.array([1.0]), intensity=np.array([2.0]),
        )) as reduce:
            RadiconWindow._maybe_run_instant_1d(panel, np.ones((2, 2)), None, trigger=None)
        self.assertTrue(reduce.call_args.kwargs["find_spots"])
        self.assertEqual(reduce.call_args.kwargs["spot_deviation_factor"], 4.5)
        self.assertEqual(reduce.call_args.kwargs["min_2theta"], 2.0)
        self.assertEqual(reduce.call_args.kwargs["max_2theta"], 3.0)
        panel._instant1d_find_spots_chk = SimpleNamespace(isChecked=lambda: False)
        with patch("apps.Rad_icon_2022.radicon_ui.reduce_frame", return_value=SimpleNamespace(
            radial=np.array([1.0]), intensity=np.array([2.0]),
        )) as reduce:
            RadiconWindow._maybe_run_instant_1d(panel, np.ones((2, 2)), None, trigger=None)
        self.assertFalse(reduce.call_args.kwargs["find_spots"])

    def test_selected_2theta_range_sets_bins_and_pyfai_interval(self):
        ai = FakeIntegrator()
        frame = np.ones((2, 2), dtype=np.uint16)
        self.assertEqual(bins_for_width(ai, frame.shape, 0.005,
                                        min_2theta=0.005, max_2theta=0.025), 10)
        reduce_frame(ai, frame, 0.005, min_2theta=0.005, max_2theta=0.025)
        self.assertEqual(ai.args[1]["radial_range"], (0.005, 0.025))
        self.assertEqual(ai.args[1]["npt"], 10)
        np.testing.assert_array_equal(
            excluded_angle_mask(ai, frame.shape, 0.005, 0.025),
            [[True, False], [False, True]],
        )
        with self.assertRaisesRegex(ValueError, "Minimum 2θ"):
            reduce_frame(ai, frame, 0.005, min_2theta=0.03, max_2theta=0.01)

    def test_preview_tints_only_excluded_pixels(self):
        from PyQt6.QtGui import QColor

        image = levels_to_qimage(np.array([[100, 100]], dtype=np.uint16), 0, 255)
        tinted = tint_excluded_angles(image, np.array([[True, False]]))
        self.assertNotEqual(tinted.pixelColor(0, 0), QColor(100, 100, 100))
        self.assertEqual(tinted.pixelColor(1, 0), QColor(100, 100, 100))

    def test_real_pyfai_reduction_respects_2theta_range(self):
        from pyFAI.detectors import Detector
        from pyFAI.integrator.azimuthal import AzimuthalIntegrator

        ai = AzimuthalIntegrator(
            dist=0.2, poni1=0.0032, poni2=0.0032, wavelength=1e-10,
            detector=Detector(pixel1=1e-4, pixel2=1e-4),
        )
        result = reduce_frame(ai, np.ones((64, 64), dtype=np.uint16), 0.01,
                              min_2theta=0.2, max_2theta=1.0)
        self.assertGreaterEqual(result.radial[0], 0.2)
        self.assertLessEqual(result.radial[-1], 1.0)

    def test_spot_mask_uses_ring_sample_deviation_and_three_pixel_radius(self):
        ai = FakeIntegrator()
        ai.detector = SimpleNamespace(pixel2=1e-4, mask=None)
        ai.center_array = lambda shape, **_: np.zeros(shape)
        frame = np.ones((9, 9), dtype=np.uint16)
        frame[4, 4] = 100

        mask = find_spot_mask(ai, frame, 5.0)

        self.assertTrue(mask[4, 4])
        self.assertTrue(mask[4, 6])
        self.assertFalse(mask[4, 7])
        self.assertTrue(mask[6, 6])
        self.assertFalse(mask[7, 7])
        self.assertEqual(frame[4, 4], 100)
        reduce_frame(ai, frame, 0.005, find_spots=True)
        np.testing.assert_array_equal(ai.args[1]["mask"], mask)

    def test_spot_finding_ignores_rings_with_one_pixel(self):
        ai = FakeIntegrator()
        ai.detector = SimpleNamespace(pixel2=1e-4, mask=None)
        ai.center_array = lambda shape, **_: np.array([[0.0, 1.0]])
        self.assertFalse(find_spot_mask(ai, np.array([[100, 1]]), 5.0).any())

    def test_spot_mask_preserves_detector_mask(self):
        ai = FakeIntegrator()
        intrinsic = np.zeros((9, 9), dtype=bool)
        intrinsic[0, 0] = True
        ai.detector = SimpleNamespace(pixel2=1e-4, mask=intrinsic)
        ai.center_array = lambda shape, **_: np.zeros(shape)
        frame = np.ones((9, 9), dtype=np.uint16)
        mask = find_spot_mask(ai, frame, 5.0)
        self.assertTrue(mask[0, 0])
        self.assertEqual(mask.sum(), 1)

    def test_real_pyfai_integration_excludes_detected_spot(self):
        from pyFAI.detectors import Detector
        from pyFAI.integrator.azimuthal import AzimuthalIntegrator

        ai = AzimuthalIntegrator(
            dist=0.2, poni1=0.0032, poni2=0.0032, wavelength=1e-10,
            detector=Detector(pixel1=1e-4, pixel2=1e-4),
        )
        frame = np.ones((64, 64), dtype=np.uint16)
        frame[32, 44] = 10000
        plain = reduce_frame(ai, frame, 0.01, npt=50)
        masked = reduce_frame(ai, frame, 0.01, npt=50, find_spots=True)
        self.assertGreater(np.nanmax(plain.intensity), 50)
        self.assertLess(np.nanmax(masked.intensity), 2)

    def test_reduction_uses_radicon_integration_options(self):
        ai = FakeIntegrator()
        result = reduce_frame(ai, np.ones((2, 2), dtype=np.uint16), 0.005)
        image, kwargs = ai.args
        self.assertEqual(image.dtype, np.float32)
        self.assertEqual(kwargs["npt"], 10)
        self.assertEqual(kwargs["method"], ("full", "histogram", "cython"))
        self.assertEqual(kwargs["unit"], "2th_deg")
        self.assertTrue(kwargs["correctSolidAngle"])
        self.assertEqual(kwargs["polarization_factor"], 0.95)
        self.assertEqual(result.intensity.tolist(), [10.0, 20.0])

    def test_exports_selected_formats_beside_tiff(self):
        stem = f"_instant1d_{uuid4().hex}"
        image_path = Path(__file__).parent / f"{stem}.tif"
        paths = []
        try:
            paths, errors = save_profile(
                np.array([1.0, 1.5]), np.array([10.0, 20.0]),
                1e-10, 0.2, image_path, formats=("csv", "gsas", "igor"),
                units=("2theta", "q_A"), exposure_ms=1000, binning="2x2",
            )
            self.assertEqual(errors, [])
            self.assertEqual({path.suffix for path in paths},
                             {".csv", ".gsa", ".histogramIgor"})
            self.assertEqual(len(paths), 4)
            self.assertIn("2theta_deg,intensity", image_path.with_name(f"{stem}_2theta.csv").read_text())
            self.assertIn("BANK 1 2 2 CONST", image_path.with_suffix(".gsa").read_text())
            self.assertIn("WAVES/O twotheta, yint", image_path.with_suffix(".histogramIgor").read_text())
        finally:
            for path in paths:
                path.unlink(missing_ok=True)


class SchedulerReductionTests(unittest.TestCase):
    def test_diamond_snapshot_uses_base_geometry_and_is_frozen_for_run(self):
        from pyFAI.detectors import Detector
        from pyFAI.integrator.azimuthal import AzimuthalIntegrator
        from settings.poni_state import PoniState

        state = PoniState()
        state.update(AzimuthalIntegrator(
            dist=0.2, poni1=0.0032, poni2=0.0032, wavelength=1e-10,
            detector=Detector(pixel1=1e-4, pixel2=1e-4),
        ))
        state.set_diamond_correction(True, 1.0)
        shared_ai = state.integration_ai
        for enabled, thickness, expected in (
            (None, None, 0.201), (True, 2.5, 0.2025), (False, 2.5, 0.2),
        ):
            with self.subTest(enabled=enabled):
                runner = SequenceRunner(
                    Sequence(actions=[]), DeviceContext(poni_state=state),
                    global_xrd=GlobalXrdSettings(
                        instant1d_enabled=True,
                        instant1d_correct_diamond_thickness=enabled,
                        instant1d_diamond_thickness_mm=thickness,
                    ),
                )
                self.assertAlmostEqual(runner._poni_ai.dist, expected)
                self.assertEqual(runner.notebook.diamond_mm,
                                 None if enabled is False else thickness or 1.0)
                self.assertEqual(runner.notebook.settings["detector_calibration"][
                    "diamond_correction_enabled"], enabled is not False)
                runner._logger = MagicMock()
                profiles = []
                runner.xrd_profile_ready.connect(lambda x, y, _: profiles.append((x, y)))
                frame = np.ones((64, 64), dtype=np.uint16)
                runner._run_instant1d(frame, None, 1000, 64)
                reference = reduce_frame(runner._poni_ai, frame, 0.005)
                np.testing.assert_allclose(profiles[0][0], reference.radial)
                np.testing.assert_allclose(profiles[0][1], reference.intensity)
                state.set_diamond_correction(True, 8.0)
                self.assertAlmostEqual(runner._poni_ai.dist, expected)
                state.set_diamond_correction(True, 1.0)
                self.assertAlmostEqual(state.ai.dist, 0.2)
                self.assertAlmostEqual(shared_ai.dist, 0.201)

    def test_validation_rejects_invalid_diamond_overrides(self):
        trace = ExecutionTrace.build([TakeXrdAction()])
        ctx = DeviceContext(poni_state=SimpleNamespace(ai=FakeIntegrator(), is_calibrated=lambda: True))
        for enabled, thickness in (("false", 1.0), (True, -1), (True, float("nan")),
                                   (True, float("inf")), (True, True), (True, "2")):
            with self.subTest(enabled=enabled, thickness=thickness):
                settings = GlobalXrdSettings(
                    instant1d_enabled=True, instant1d_correct_diamond_thickness=enabled,
                    instant1d_diamond_thickness_mm=thickness,
                )
                result = PreCheckResult()
                check_xrd_params(trace.flat, settings, result, ctx)
                self.assertTrue(any("Diamond thickness" in msg for msg in result.errors))
                with self.assertRaises(ValueError):
                    SequenceRunner(Sequence(actions=[]), ctx, global_xrd=settings)
                settings.instant1d_enabled = False
                result = PreCheckResult()
                check_xrd_params(trace.flat, settings, result, ctx)
                self.assertFalse(result.errors)

    def test_gui_defaults_on_with_calibration_and_preserves_explicit_off(self):
        from PyQt6.QtWidgets import QApplication
        from apps.exp_scheduler.ui import scheduler_window
        from settings.poni_state import PoniState

        app = QApplication.instance() or QApplication([])
        state = PoniState()
        state.update(FakeIntegrator(), poni_path=Path("registered.poni"))
        settings_path = MagicMock()
        settings_path.read_text.return_value = "{}"
        with patch.object(scheduler_window, "_SETTINGS_PATH", settings_path):
            window = scheduler_window.ExperimentalSchedulerWindow(DeviceContext(poni_state=state))
            try:
                self.assertTrue(window._xrd_1d_chk.isChecked())
                self.assertFalse(window._xrd_1d_controls.isHidden())
                window._xrd_dict_to_ui({"instant1d_enabled": False})
                self.assertFalse(window._xrd_1d_chk.isChecked())
                state.poni_changed.emit()
                self.assertFalse(window._xrd_1d_chk.isChecked())
            finally:
                window.close()

    def test_gui_diamond_settings_are_shared_bidirectionally_and_persisted(self):
        from PyQt6.QtWidgets import QApplication
        from apps.exp_scheduler.ui import scheduler_window
        from settings.pages import detector_calibration
        from settings.poni_state import PoniState

        app = QApplication.instance() or QApplication([])
        state = PoniState()
        state.set_diamond_correction(True, 1.0)
        saved = {}
        settings_path = MagicMock()
        settings_path.read_text.side_effect = lambda **_: json.dumps(saved)
        settings_path.write_text.side_effect = lambda data, **_: saved.update(json.loads(data))
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(detector_calibration, "_PREFS_FILE", Path(tmp) / "shared.json"),
              patch.object(scheduler_window, "_SETTINGS_PATH", settings_path)):
            first = scheduler_window.ExperimentalSchedulerWindow(DeviceContext(poni_state=state))
            page = detector_calibration.DetectorCalibrationPage(state)
            try:
                self.assertFalse(hasattr(first, "_xrd_1d_diamond_shared_chk"))
                self.assertTrue(first._xrd_1d_diamond_chk.isChecked())
                self.assertTrue(first._xrd_1d_diamond_spin.isEnabled())
                first._validated = True
                first._btn_run.setEnabled(True)
                first._xrd_1d_diamond_spin.setValue(2.5)
                self.assertFalse(first._validated)
                self.assertFalse(first._btn_run.isEnabled())
                self.assertEqual(state.diamond_thickness_mm, 2.5)
                self.assertEqual(page._diamond_thickness_spin.value(), 2.5)
                first._validated = True
                page._diamond_thickness_spin.setValue(3.0)
                self.assertEqual(first._xrd_1d_diamond_spin.value(), 3.0)
                self.assertFalse(first._validated)
                page._diamond_check.setChecked(False)
                self.assertFalse(first._xrd_1d_diamond_chk.isChecked())
                self.assertFalse(first._xrd_1d_diamond_spin.isEnabled())
                first._xrd_1d_diamond_chk.setChecked(True)
                self.assertTrue(page._diamond_check.isChecked())
                restored = PoniState()
                detector_calibration.restore_diamond_settings(restored)
                self.assertTrue(restored.correct_diamond_thickness)
                self.assertEqual(restored.diamond_thickness_mm, 3.0)
                first._save_xrd_settings()
                self.assertNotIn("instant1d_diamond_thickness_mm", saved["global_xrd"])
                self.assertNotIn("instant1d_correct_diamond_thickness", saved["global_xrd"])
                loaded = Sequence.from_dict(first._sequence_with_current_settings().to_dict())
                self.assertEqual(loaded.global_xrd["instant1d_diamond_thickness_mm"], 3.0)
                # Local preferences and sequence UI restoration never overwrite shared values.
                state.set_diamond_correction(False, 4.0)
                first._xrd_dict_to_ui(loaded.global_xrd)
                self.assertEqual(first._build_global_xrd().instant1d_diamond_thickness_mm, 4.0)
                self.assertFalse(first._build_global_xrd().instant1d_correct_diamond_thickness)
            finally:
                first.close()
                page.close()
            # Even stale preferences written by older ES versions must not restore an override.
            saved["global_xrd"].update(instant1d_correct_diamond_thickness=True,
                                       instant1d_diamond_thickness_mm=99.0)
            second = scheduler_window.ExperimentalSchedulerWindow(DeviceContext(poni_state=state))
            try:
                self.assertEqual(second._xrd_1d_diamond_spin.value(), 4.0)
                self.assertFalse(second._xrd_1d_diamond_chk.isChecked())
            finally:
                second.close()

    def test_loading_sequence_keeps_shared_diamond_until_explicitly_applied(self):
        from PyQt6.QtWidgets import QApplication
        from apps.exp_scheduler.ui import scheduler_window
        from settings.poni_state import PoniState

        app = QApplication.instance() or QApplication([])
        state = PoniState()
        state.set_diamond_correction(True, 1.0)
        settings_path = MagicMock()
        settings_path.read_text.return_value = "{}"
        sequence = Sequence(actions=[TakeXrdAction()], global_xrd={
            "instant1d_enabled": True,
            "instant1d_correct_diamond_thickness": False,
            "instant1d_diamond_thickness_mm": 2.5,
        })
        with (patch.object(scheduler_window, "_SETTINGS_PATH", settings_path),
              patch.object(scheduler_window, "save_reduction_settings") as save_shared,
              patch.object(scheduler_window.QFileDialog, "getOpenFileName", return_value=("saved.json", "")),
              patch.object(Sequence, "load", return_value=sequence)):
            window = scheduler_window.ExperimentalSchedulerWindow(DeviceContext(poni_state=state))
            try:
                window._on_load()
                self.assertTrue(state.correct_diamond_thickness)
                self.assertEqual(state.diamond_thickness_mm, 1.0)
                self.assertEqual(window._build_global_xrd().instant1d_diamond_thickness_mm, 1.0)
                self.assertFalse(window._xrd_1d_sequence_diamond.isHidden())
                self.assertIn("2.5 mm", window._xrd_1d_sequence_diamond_label.text())
                save_shared.assert_not_called()
                window._validated = True
                window._btn_run.setEnabled(True)
                window._xrd_1d_sequence_diamond_btn.click()
                self.assertFalse(state.correct_diamond_thickness)
                self.assertEqual(state.diamond_thickness_mm, 2.5)
                self.assertFalse(window._validated)
                self.assertFalse(window._btn_run.isEnabled())
                save_shared.assert_called_once_with(state)
                # Missing/null legacy fields clear a previously loaded snapshot.
                sequence.global_xrd = {}
                window._on_load()
                self.assertTrue(window._xrd_1d_sequence_diamond.isHidden())
                self.assertIsNone(window._sequence_diamond_settings)
                window._apply_sequence_diamond_settings()
                self.assertEqual(save_shared.call_count, 1)
                for value in (-1.0, float("nan"), True, "3.0", None):
                    sequence.global_xrd = {"instant1d_correct_diamond_thickness": True,
                                           "instant1d_diamond_thickness_mm": value}
                    window._on_load()
                    self.assertFalse(window._xrd_1d_sequence_diamond_btn.isEnabled())
                    window._apply_sequence_diamond_settings()
                    self.assertEqual(state.diamond_thickness_mm, 2.5)
                    self.assertEqual(save_shared.call_count, 1)
            finally:
                window.close()

    def test_shared_diamond_updates_during_run_do_not_change_runner_snapshot(self):
        from PyQt6.QtWidgets import QApplication
        from apps.exp_scheduler.ui import scheduler_window
        from settings.poni_state import PoniState

        app = QApplication.instance() or QApplication([])
        state = PoniState()
        state.update(FakeIntegrator())
        state.set_diamond_correction(True, 1.0)
        settings_path = MagicMock()
        settings_path.read_text.return_value = "{}"
        with patch.object(scheduler_window, "_SETTINGS_PATH", settings_path):
            window = scheduler_window.ExperimentalSchedulerWindow(DeviceContext(poni_state=state))
            try:
                settings = window._build_global_xrd()
                runner = SequenceRunner(Sequence(), window._ctx, global_xrd=settings)
                window._finishing_runner = runner
                window._global_settings_content.setEnabled(False)
                state.set_diamond_correction(True, 5.0)
                self.assertEqual(window._xrd_1d_diamond_spin.value(), 5.0)
                self.assertFalse(window._xrd_1d_diamond_spin.isEnabled())
                self.assertAlmostEqual(runner._poni_ai.dist, 0.201)
                self.assertEqual(runner.notebook.diamond_mm, 1.0)
                self.assertEqual(runner.notebook.settings["global_xrd"][
                    "instant1d_diamond_thickness_mm"], 1.0)
                # An attempted ES-side apply while active is also refused.
                window._set_shared_diamond_settings(False, 8.0)
                self.assertTrue(state.correct_diamond_thickness)
                self.assertEqual(state.diamond_thickness_mm, 5.0)
                window._finishing_runner = None
                window._global_settings_content.setEnabled(True)
                self.assertEqual(window._build_global_xrd().instant1d_diamond_thickness_mm, 5.0)
            finally:
                window._finishing_runner = None
                window.close()

    def test_shared_diamond_save_failure_is_reported(self):
        from PyQt6.QtWidgets import QApplication
        from apps.exp_scheduler.ui import scheduler_window
        from settings.poni_state import PoniState

        app = QApplication.instance() or QApplication([])
        state = PoniState()
        settings_path = MagicMock()
        settings_path.read_text.return_value = "{}"
        with (patch.object(scheduler_window, "_SETTINGS_PATH", settings_path),
              patch.object(scheduler_window, "save_reduction_settings", side_effect=OSError("read-only")),
              patch.object(scheduler_window.QMessageBox, "warning") as warning):
            window = scheduler_window.ExperimentalSchedulerWindow(DeviceContext(poni_state=state))
            try:
                window._xrd_1d_diamond_chk.setChecked(True)
                self.assertTrue(state.correct_diamond_thickness)
                warning.assert_called_once()
                self.assertIn("read-only", warning.call_args.args[2])
            finally:
                window.close()

    def test_validation_checks_mask_files_only_for_enabled_xrd_reduction(self):
        trace = ExecutionTrace.build([TakeXrdAction()])
        ctx = DeviceContext(
            radicon=SimpleNamespace(height=4, width=4),
            poni_state=SimpleNamespace(is_calibrated=lambda: True),
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mask.npz"
            settings = GlobalXrdSettings(instant1d_enabled=True,
                                         instant1d_mask_file=str(path))
            for suffix in (".npz", ".mas"):
                path = path.with_suffix(suffix)
                settings.instant1d_mask_file = str(path)
                for content in ("missing", "corrupt", "wrong_size", "valid"):
                    with self.subTest(suffix=suffix, content=content):
                        path.unlink(missing_ok=True)
                        if content == "corrupt":
                            path.write_bytes(b"bad")
                        elif content in ("wrong_size", "valid"):
                            shape = (2, 4) if content == "wrong_size" else (4, 4)
                            save_mask(path, np.zeros(shape, dtype=bool))
                        result = PreCheckResult()
                        check_xrd_params(trace.flat, settings, result, ctx)
                        self.assertEqual(bool(result.errors), content != "valid")
            settings.instant1d_mask_file = str(Path(tmp) / "missing.npz")
            settings.instant1d_enabled = False
            result = PreCheckResult()
            check_xrd_params(trace.flat, settings, result, ctx)
            self.assertFalse(result.errors)
            settings.instant1d_enabled = True
            result = PreCheckResult()
            check_xrd_params([], settings, result, ctx)
            self.assertFalse(result.errors)

    def test_runner_applies_mask_in_corrected_coordinates_and_keeps_frame(self):
        frame = np.arange(16, dtype=np.uint16).reshape(4, 4)
        mask = np.zeros(frame.shape, dtype=bool)
        mask[0, 1] = True
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in (".npz", ".mas"):
                with self.subTest(suffix=suffix):
                    path = Path(tmp) / f"mask{suffix}"
                    save_mask(path, mask)
                    ai = FakeIntegrator()
                    ai.center_array = lambda shape, **_: np.zeros(shape)
                    backend = SimpleNamespace(height=4, width=4,
                                              capture_triggered=lambda *_, **__: frame)
                    runner = SequenceRunner(
                        Sequence(actions=[]),
                        DeviceContext(radicon=backend, poni_state=SimpleNamespace(ai=ai)),
                        global_xrd=GlobalXrdSettings(
                            instant1d_enabled=True, instant1d_mask_file=str(path),
                            defect_enabled=False, flip_v=True,
                        ),
                        global_shutter=GlobalShutterSettings(stop_on_ring_fault=False),
                    )
                    runner._logger = MagicMock()
                    displayed = []
                    runner.xrd_image_ready.connect(lambda image, _: displayed.append(image))
                    runner._do_take_xrd(TakeXrdAction(save=False), 0)
                    np.testing.assert_array_equal(ai.args[1]["mask"], mask)
                    np.testing.assert_array_equal(ai.args[0], np.flipud(frame))
                    np.testing.assert_array_equal(displayed[0], np.flipud(frame))
                    np.testing.assert_array_equal(frame, np.arange(16).reshape(4, 4))
                    # Later captures retain the first successfully loaded mask.
                    path.unlink()
                    runner._do_take_xrd(TakeXrdAction(save=False), 1)
                    np.testing.assert_array_equal(ai.args[1]["mask"], mask)

    def test_invalid_runtime_mask_prevents_shutter_opening_and_capture(self):
        backend = SimpleNamespace(height=4, width=4, capture_triggered=MagicMock())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mask.npz"
            # An image-size change after validation must also be rejected.
            save_mask(path, np.zeros((2, 4), dtype=bool))
            runner = SequenceRunner(
                Sequence(actions=[]),
                DeviceContext(radicon=backend, poni_state=SimpleNamespace(ai=FakeIntegrator())),
                global_xrd=GlobalXrdSettings(instant1d_enabled=True,
                                             instant1d_mask_file=str(path)),
            )
            runner._shutter_managed = True
            runner._open_shutter_for_xrd = MagicMock()
            with self.assertRaisesRegex(RunnerError, "Cannot load 1D mask"):
                runner._do_take_xrd(TakeXrdAction(save=False), 0)
            runner._open_shutter_for_xrd.assert_not_called()
            backend.capture_triggered.assert_not_called()

    def test_runner_combines_file_detector_and_spot_masks(self):
        ai = FakeIntegrator()
        intrinsic = np.zeros((9, 9), dtype=bool)
        intrinsic[0, 0] = True
        ai.detector = SimpleNamespace(pixel2=1e-4, mask=intrinsic)
        ai.center_array = lambda shape, **_: np.zeros(shape)
        frame = np.ones((9, 9), dtype=np.uint16)
        frame[4, 4] = 100
        frame[8, 8] = 10000
        mask = np.zeros(frame.shape, dtype=bool)
        mask[8, 8] = True
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mask.npz"
            save_mask(path, mask)
            runner = SequenceRunner(
                Sequence(actions=[]), DeviceContext(poni_state=SimpleNamespace(ai=ai)),
                global_xrd=GlobalXrdSettings(
                    instant1d_enabled=True, instant1d_mask_file=str(path),
                    instant1d_find_spots_before_1d=True,
                ),
            )
            runner._logger = MagicMock()
            runner._run_instant1d(frame, None, 1000, 9)
            combined = ai.args[1]["mask"]
            self.assertTrue(combined[0, 0])
            self.assertTrue(combined[4, 4])
            self.assertTrue(combined[8, 8])
            self.assertFalse(combined[8, 7])

    def test_file_mask_removes_bright_pixel_from_real_pyfai_profile(self):
        from pyFAI.detectors import Detector
        from pyFAI.integrator.azimuthal import AzimuthalIntegrator

        ai = AzimuthalIntegrator(
            dist=0.2, poni1=0.0032, poni2=0.0032, wavelength=1e-10,
            detector=Detector(pixel1=1e-4, pixel2=1e-4),
        )
        frame = np.ones((64, 64), dtype=np.uint16)
        frame[32, 44] = 10000
        plain = reduce_frame(ai, frame, 0.005)
        mask = np.zeros(frame.shape, dtype=bool)
        mask[32, 44] = True
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mask.npz"
            save_mask(path, mask)
            runner = SequenceRunner(
                Sequence(actions=[]), DeviceContext(poni_state=SimpleNamespace(ai=ai)),
                global_xrd=GlobalXrdSettings(instant1d_enabled=True,
                                             instant1d_mask_file=str(path)),
            )
            runner._logger = MagicMock()
            intensities = []
            runner.xrd_profile_ready.connect(lambda _, values, __: intensities.append(values))
            runner._run_instant1d(frame, None, 1000, 64)
            self.assertGreater(np.nanmax(plain.intensity), 50)
            self.assertLess(np.nanmax(intensities[0]), 2)

    def test_validation_requires_calibration_only_when_enabled(self):
        trace = ExecutionTrace.build([TakeXrdAction()])
        result = PreCheckResult()
        check_xrd_params(trace.flat, GlobalXrdSettings(instant1d_enabled=True), result,
                         DeviceContext())
        self.assertTrue(any("poni calibration" in message for message in result.errors))
        result = PreCheckResult()
        check_xrd_params(trace.flat, GlobalXrdSettings(), result, DeviceContext())
        self.assertFalse(any("poni calibration" in message for message in result.errors))

    def test_validation_rejects_reversed_2theta_limits(self):
        trace = ExecutionTrace.build([TakeXrdAction()])
        result = PreCheckResult()
        check_xrd_params(trace.flat, GlobalXrdSettings(
            instant1d_enabled=True, instant1d_min_2theta=30.0,
            instant1d_max_2theta=10.0), result, DeviceContext())
        self.assertTrue(any("Minimum 2θ" in message for message in result.errors))

    def test_validation_rejects_non_boolean_spot_switch(self):
        trace = ExecutionTrace.build([TakeXrdAction()])
        result = PreCheckResult()
        check_xrd_params(trace.flat, GlobalXrdSettings(
            instant1d_enabled=True, instant1d_find_spots_before_1d="false"),
            result, DeviceContext())
        self.assertTrue(any("spot detection" in message for message in result.errors))

    def test_reduction_happens_after_shutter_insertion(self):
        ai = FakeIntegrator()
        shutter = MagicMock()
        state = SimpleNamespace(ai=ai)
        runner = SequenceRunner(
            Sequence(actions=[]), DeviceContext(poni_state=state, shutter=shutter),
            global_xrd=GlobalXrdSettings(instant1d_enabled=True),
            global_shutter=GlobalShutterSettings(stop_on_ring_fault=False),
        )
        runner._logger = MagicMock()
        runner._shutter_managed = True
        events = []
        runner._open_shutter_for_xrd = lambda: events.append("Out")
        runner._do_take_xrd_exposed = lambda *_: (events.append("capture") or
                                                    (np.ones((2, 2)), None, 1000, 1000))
        runner._insert_shutter = lambda: events.append("In")
        runner._run_instant1d = lambda *_: events.append("reduce")
        runner._do_take_xrd(TakeXrdAction(), 0)
        self.assertEqual(events, ["Out", "capture", "In", "reduce"])
        def reduction_fails(*_):
            raise RuntimeError("integrator failed")

        runner._run_instant1d = reduction_fails
        with self.assertRaisesRegex(RuntimeError, "integrator failed"):
            runner._do_take_xrd(TakeXrdAction(), 0)
        self.assertEqual(events[-3:], ["Out", "capture", "In"])

    def test_runner_reduces_frame_and_emits_pdi_profile(self):
        ai = FakeIntegrator()
        runner = SequenceRunner(
            Sequence(actions=[]), DeviceContext(poni_state=SimpleNamespace(ai=ai)),
            global_xrd=GlobalXrdSettings(instant1d_enabled=True,
                                         instant1d_send_pdi=True),
            global_shutter=GlobalShutterSettings(stop_on_ring_fault=False),
        )
        runner._logger = MagicMock()
        profiles = []
        runner.pdi_profile_ready.connect(profiles.append)
        runner._run_instant1d(np.ones((2, 2)), None, 1000, 1000)
        self.assertEqual(len(profiles), 1)
        self.assertEqual(len(profiles[0].x), 2)
        self.assertAlmostEqual(profiles[0].wavelength_nm, 0.1)

    def test_runner_snapshots_spot_settings_before_thread_starts(self):
        ai = FakeIntegrator()
        state = SimpleNamespace(ai=ai, spot_deviation_factor=4.5)
        runner = SequenceRunner(
            Sequence(actions=[]), DeviceContext(poni_state=state),
            global_xrd=GlobalXrdSettings(instant1d_enabled=True,
                                         instant1d_find_spots_before_1d=True,
                                         instant1d_min_2theta=1.0,
                                         instant1d_max_2theta=30.0),
            global_shutter=GlobalShutterSettings(stop_on_ring_fault=False),
        )
        runner._logger = MagicMock()
        runner._global_xrd.instant1d_find_spots_before_1d = False
        state.spot_deviation_factor = 8.0
        with patch("apps.exp_scheduler.runner.reduce_frame", return_value=SimpleNamespace(
            radial=np.array([1.0]), intensity=np.array([2.0]),
        )) as reduce:
            runner._run_instant1d(np.ones((2, 2)), None, 1000, 1000)
        self.assertTrue(reduce.call_args.kwargs["find_spots"])
        self.assertEqual(reduce.call_args.kwargs["spot_deviation_factor"], 4.5)
        self.assertEqual(reduce.call_args.kwargs["min_2theta"], 1.0)
        self.assertEqual(reduce.call_args.kwargs["max_2theta"], 30.0)

    def test_xrd_capture_passes_corrected_frame_to_reduction(self):
        ai = FakeIntegrator()
        frame = np.array([[1, 2], [3, 4]], dtype=np.uint16)
        backend = SimpleNamespace(width=1000, capture_triggered=lambda *_ , **__: frame)
        runner = SequenceRunner(
            Sequence(actions=[]),
            DeviceContext(radicon=backend, poni_state=SimpleNamespace(ai=ai)),
            global_xrd=GlobalXrdSettings(instant1d_enabled=True,
                                         defect_enabled=False, flip_v=True),
            global_shutter=GlobalShutterSettings(stop_on_ring_fault=False),
        )
        runner._logger = MagicMock()
        runner._do_take_xrd(TakeXrdAction(save=False), 0)
        np.testing.assert_array_equal(ai.args[0], np.flipud(frame).astype(np.float32))

    def test_runner_autosaves_selected_profile_beside_tiff(self):
        ai = FakeIntegrator()
        image_path = Path(__file__).parent / f"_instant1d_{uuid4().hex}.tif"
        csv_path = image_path.with_name(f"{image_path.stem}_2theta.csv")
        runner = SequenceRunner(
            Sequence(actions=[]), DeviceContext(poni_state=SimpleNamespace(ai=ai)),
            global_xrd=GlobalXrdSettings(
                instant1d_enabled=True, instant1d_autosave=True,
                instant1d_fmt_csv=True,
            ),
            global_shutter=GlobalShutterSettings(stop_on_ring_fault=False),
        )
        runner._logger = MagicMock()
        try:
            runner._run_instant1d(np.ones((2, 2)), image_path, 1000, 1000)
            self.assertTrue(csv_path.is_file())
            self.assertIn("2theta_deg,intensity", csv_path.read_text())
        finally:
            csv_path.unlink(missing_ok=True)

    def test_gui_defaults_off_and_settings_round_trip(self):
        from PyQt6.QtWidgets import QApplication
        from apps.exp_scheduler.ui import scheduler_window

        app = QApplication.instance() or QApplication([])
        saved = {}
        settings_path = MagicMock()
        settings_path.read_text.side_effect = lambda **_: json.dumps(saved)
        settings_path.write_text.side_effect = lambda data, **_: saved.update(json.loads(data))
        with patch.object(scheduler_window, "_SETTINGS_PATH", settings_path):
            first = scheduler_window.ExperimentalSchedulerWindow(DeviceContext())
            try:
                self.assertFalse(first._xrd_1d_chk.isChecked())
                self.assertTrue(first._xrd_1d_controls.isHidden())
                first._xrd_1d_chk.setChecked(True)
                first._xrd_1d_binwidth_spin.setValue(0.02)
                first._xrd_1d_find_spots_chk.setChecked(True)
                first._validated = True
                first._btn_run.setEnabled(True)
                with patch.object(scheduler_window.QFileDialog, "getOpenFileName",
                                  return_value=("C:/data/exclusion.mas", "")) as browse:
                    first._on_browse_xrd_1d_mask()
                    first._on_browse_xrd_1d_mask()
                self.assertEqual(Path(browse.call_args.args[2]), Path("C:/data"))
                self.assertFalse(first._validated)
                self.assertFalse(first._btn_run.isEnabled())
                first._xrd_1d_min_spin.setValue(2.0)
                first._xrd_1d_max_spin.setValue(30.0)
                first._xrd_1d_autosave_chk.setChecked(True)
                first._xrd_1d_format_chks["csv"].setChecked(True)
                first._xrd_1d_unit_chks["q_A"].setChecked(True)
                first._save_xrd_settings()
                self.assertTrue(saved["global_xrd"]["instant1d_enabled"])
                self.assertTrue(saved["global_xrd"]["instant1d_find_spots_before_1d"])
                self.assertEqual(saved["global_xrd"]["instant1d_mask_file"],
                                 "C:/data/exclusion.mas")
                self.assertEqual(saved["global_xrd"]["instant1d_units"],
                                 ["2theta", "q_A"])
                sequence_file = first._sequence_with_current_settings().to_dict()
                loaded = Sequence.from_dict(sequence_file)
                self.assertTrue(loaded.global_xrd["instant1d_enabled"])
                self.assertEqual(loaded.global_xrd["instant1d_bin_width_deg"], 0.02)
                self.assertTrue(loaded.global_xrd["instant1d_find_spots_before_1d"])
                self.assertEqual(loaded.global_xrd["instant1d_min_2theta"], 2.0)
                self.assertEqual(loaded.global_xrd["instant1d_max_2theta"], 30.0)
                self.assertEqual(loaded.global_xrd["instant1d_mask_file"],
                                 "C:/data/exclusion.mas")
            finally:
                first.close()
            second = scheduler_window.ExperimentalSchedulerWindow(DeviceContext())
            try:
                self.assertTrue(second._xrd_1d_chk.isChecked())
                self.assertEqual(second._build_global_xrd().instant1d_bin_width_deg,
                                 0.02)
                self.assertEqual(second._build_global_xrd().instant1d_min_2theta, 2.0)
                self.assertTrue(second._build_global_xrd().instant1d_find_spots_before_1d)
                self.assertEqual(second._build_global_xrd().instant1d_mask_file,
                                 "C:/data/exclusion.mas")
                self.assertTrue(second._xrd_1d_format_chks["csv"].isChecked())
                second._xrd_1d_mask_edit.clear()
                self.assertIsNone(second._build_global_xrd().instant1d_mask_file)
                second._xrd_dict_to_ui({})
                self.assertIsNone(second._build_global_xrd().instant1d_mask_file)
            finally:
                second.close()

    def test_unavailable_saved_pdindexer_transport_is_preserved_and_rejected(self):
        from PyQt6.QtWidgets import QApplication
        from apps.exp_scheduler.ui import scheduler_window

        app = QApplication.instance() or QApplication([])
        settings_path = MagicMock()
        settings_path.read_text.return_value = "{}"
        with patch.object(scheduler_window, "_SETTINGS_PATH", settings_path):
            window = scheduler_window.ExperimentalSchedulerWindow(DeviceContext())
            try:
                with (patch.object(window._pdi_service, "clipboard_available", return_value=False),
                      patch.object(window._pdi_service, "watch_folder_configured", return_value=True)):
                    window._refresh_pdi_controls()
                    window._xrd_dict_to_ui({"instant1d_transport": "clipboard",
                                            "instant1d_send_pdi": True})
                    self.assertIs(window._xrd_1d_transport_combo.currentData(),
                                  Transport.CLIPBOARD)
                    self.assertFalse(window._pdi_transport_available(
                        window._xrd_1d_transport_combo.currentData()))
                    self.assertEqual(window._build_global_xrd().instant1d_transport,
                                     "clipboard")
            finally:
                window.close()


if __name__ == "__main__":
    unittest.main()
