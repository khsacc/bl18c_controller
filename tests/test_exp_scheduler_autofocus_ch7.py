"""Ch7-only scheduler focus: no physical camera, stage or network access."""
import os
import tempfile
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtWidgets import QApplication

from apps.exp_scheduler.actions import (
    AutofocusCh7Action, StartFollowingAction,
    StopFollowingAction, TakeSpectrumAction, TakeXrdAction,
    CompressToTargetPressureUsingRubyAction, SetTemperatureAction, action_from_dict,
)
from apps.exp_scheduler.device_context import DeviceContext
from apps.exp_scheduler.dsl.compiler import DslCompiler
from apps.exp_scheduler.runner import SequenceRunner, RunnerError
from apps.exp_scheduler.sequence import Sequence
from apps.exp_scheduler.scheduler_settings import GlobalPositions
from apps.exp_scheduler.ui.step_editor import StepEditorDialog
from apps.exp_scheduler.ui.scheduler_window import ExperimentalSchedulerWindow
from apps.exp_scheduler.validator.checks import action_params, camera_follow, sequence_structure, stage
from apps.exp_scheduler.validator.execution_trace import ExecutionTrace
from apps.exp_scheduler.validator.pre_validator import PreCheckResult
from apps.exp_scheduler.validator.snapshots import (
    StageSnapshot, ValidationSnapshot, determine_requirements, collect_snapshot,
)
from utils.stage.control_stage_sim import PM16CControllerSim
from tests.exp_scheduler_fakes import FakeStageController

_app = QApplication.instance() or QApplication([])


class FocusCamera:
    index = 0
    error = None

    def __init__(self, ctrl):
        self.ctrl = ctrl
        self.target = int(ctrl.get_ch_pos(7)) + 1
        self.reads = []

    def latest(self):
        return np.full((8, 8, 3), 100, dtype=np.uint8), 0.0

    def frame_after(self, timestamp, **kwargs):
        self.reads.append(timestamp)
        # Highest contrast (and sharpness) one pulse above the starting point.
        contrast = max(1, 80 - 20 * abs(int(self.ctrl.get_ch_pos(7)) - self.target))
        grid = np.indices((8, 8)).sum(axis=0) % 2
        return (100 + contrast * grid).astype(np.uint8)


class AutofocusCh7Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctrl = PM16CControllerSim()
        self.ctrl.connect()
        self.addCleanup(self.ctrl.disconnect)
        self.camera = FocusCamera(self.ctrl)
        self.ctx = DeviceContext(controller=self.ctrl, camera=self.camera)

    def runner(self, action=None):
        return SequenceRunner(
            Sequence(actions=[action or AutofocusCh7Action(
                range_um=0.4, step_um=0.2, peak_method="highest", method="laplacian",
            )]), self.ctx, data_dir=self.tmp.name,
        )

    def test_json_dsl_and_visual_round_trip(self):
        original = AutofocusCh7Action(12, 2, "L", "laplacian", 3, "highest")
        self.assertEqual(action_from_dict(original.to_dict()), original)
        compiled = DslCompiler().compile(original.to_dsl())
        self.assertTrue(compiled.ok, compiled.diagnostics)
        self.assertEqual(compiled.sequence.actions, [original])
        dialog = StepEditorDialog(action=original)
        self.addCleanup(dialog.close)
        self.assertEqual(dialog._dev_combo.currentText(), "Interactive Camera")
        self.assertEqual(dialog._op_combo.currentText(), "autofocus_ch7")
        dialog._on_ok()
        self.assertEqual(dialog.get_action(), original)
        self.assertEqual(AutofocusCh7Action().to_dsl(), "autofocus_ch7()")

    def test_success_moves_only_ch7_and_releases_sequence_lease(self):
        initial = {ch: self.ctrl.get_ch_pos(ch) for ch in (3, 4, 5)}
        runner = self.runner()
        runner._follow_stop_event.set()  # An earlier stop_following must not cancel Ch7 AF.
        with patch.object(self.ctrl, "move_ch_absolute", wraps=self.ctrl.move_ch_absolute) as move, \
             patch.object(self.ctrl, "switch_to_loc", wraps=self.ctrl.switch_to_loc) as loc:
            runner.run()
        self.assertFalse(runner._had_error, runner.last_error_code)
        self.assertEqual(int(self.ctrl.get_ch_pos(7)), self.camera.target)
        self.assertTrue(move.call_args_list)
        self.assertTrue(all(call.args[0] == 7 for call in move.call_args_list))
        self.assertEqual({ch: self.ctrl.get_ch_pos(ch) for ch in initial}, initial)
        self.assertEqual(loc.call_count, 1)
        self.assertGreaterEqual(len(self.camera.reads), 5)
        with self.ctrl.motion_session("test", "after focus"):
            pass

    def test_camera_error_fails_step_and_keeps_sample_stationary(self):
        runner = self.runner()
        initial = {ch: self.ctrl.get_ch_pos(ch) for ch in (3, 4, 5)}
        with patch.object(runner, "_get_camera_frame_after", side_effect=RuntimeError("camera lost")):
            runner.run()
        self.assertTrue(runner._had_error)
        self.assertEqual(runner.last_error_code, "runtime.ch7_autofocus_failed")
        self.assertEqual({ch: self.ctrl.get_ch_pos(ch) for ch in initial}, initial)
        with self.ctrl.motion_session("test", "after error"):
            pass

    def test_stop_during_scan_starts_no_best_focus_or_return_move(self):
        runner = self.runner()
        stopped = []
        runner.sequence_stopped.connect(lambda: stopped.append(True))

        def request_stop(*args, **kwargs):
            runner.request_stop()
            return np.full((8, 8), 100, dtype=np.uint8)

        with patch.object(runner, "_get_camera_frame_after", side_effect=request_stop), \
             patch.object(self.ctrl, "move_ch_absolute", wraps=self.ctrl.move_ch_absolute) as move:
            runner.run()
        self.assertTrue(stopped)
        self.assertFalse(runner._had_error)
        # A revoked lease also prevents the shared AF worker's next command.
        self.assertTrue(all(call.args[0] == 7 for call in move.call_args_list))
        self.assertNotEqual(int(self.ctrl.get_ch_pos(7)), self.camera.target)
        with self.ctrl.motion_session("test", "after stop"):
            pass

    def test_rejects_unsafe_extent_before_any_move(self):
        runner = self.runner()
        lease = self.ctrl.acquire_motion("test", "focus")
        runner._motion_lease = lease
        self.addCleanup(lambda: self.ctrl.release_motion(lease))
        with patch.object(self.ctrl, "check_soft_limits", side_effect=[(True, ""), (False, "Ch7 upper limit")]), \
             patch.object(self.ctrl, "move_ch_absolute") as move:
            with self.assertRaisesRegex(RunnerError, "Ch7 upper limit"):
                runner._do_autofocus_ch7(AutofocusCh7Action())
        move.assert_not_called()

    def test_emergency_stop_ends_scan_and_releases_motion(self):
        runner = self.runner()
        initial = {ch: self.ctrl.get_ch_pos(ch) for ch in (3, 4, 5)}

        def emergency_stop(*args, **kwargs):
            runner.request_emergency_stop()
            return np.full((8, 8), 100, dtype=np.uint8)

        with patch.object(runner, "_get_camera_frame_after", side_effect=emergency_stop):
            runner.run()
        self.assertTrue(runner.user_stop_requested)
        self.assertFalse(runner._had_error)
        self.assertEqual({ch: self.ctrl.get_ch_pos(ch) for ch in initial}, initial)
        with self.ctrl.motion_session("test", "after emergency stop"):
            pass

    def test_xrd_mode_is_rejected_in_preflight_and_runtime(self):
        trace = ExecutionTrace.build([AutofocusCh7Action()])
        positions = {6: 10, 8: 0, 9: 1779}
        snapshot = ValidationSnapshot(stage=StageSnapshot(
            positions, False, "xrd", beam_pulses={6: 10, 8: 281092},
        ))
        result = PreCheckResult()
        stage.check_stage_mode_ordering(trace, snapshot, result, global_positions=GlobalPositions())
        self.assertTrue(any(d.code == "preflight.stage.mode_ordering_camera_blocked" for d in result.diagnostics))
        # Runtime checks use a real-controller interface here (the simulator
        # deliberately bypasses optical registration, as other camera steps do).
        controller = FakeStageController(positions=positions)
        runner = SequenceRunner(
            Sequence(), DeviceContext(controller=controller), data_dir=self.tmp.name,
            global_positions=GlobalPositions(),
        )
        with patch("apps.exp_scheduler.runner.load_xray_beam", return_value=None):
            with self.assertRaisesRegex(RunnerError, "needs microscope mode"):
                runner._do_autofocus_ch7(AutofocusCh7Action())
        self.assertEqual(controller.call_count("move_ch_absolute"), 0)

    def test_following_conflict_rejected_before_motion(self):
        runner = self.runner()
        runner._follow_thread = types.SimpleNamespace(is_alive=lambda: True)
        with patch.object(self.ctrl, "move_ch_absolute") as move:
            with self.assertRaisesRegex(RunnerError, "follow session is active"):
                runner._do_autofocus_ch7(AutofocusCh7Action())
        move.assert_not_called()

    def test_connections_camera_ownership_and_no_reference_requirement(self):
        trace = ExecutionTrace.build([AutofocusCh7Action()])
        self.assertTrue(determine_requirements(trace, None).stage_moving)
        result = PreCheckResult()
        camera_follow.check_camera(trace, result, ctx=self.ctx)
        self.assertEqual(result.errors, [])
        actions = [AutofocusCh7Action()]
        self.assertTrue(ExperimentalSchedulerWindow._uses_camera(None, actions))
        self.assertEqual(self.runner()._camera_indices_for_actions(actions), {0})
        snapshot = collect_snapshot(trace, DeviceContext(), result, determine_requirements(trace, None))
        stage.check_stage(trace, DeviceContext(), snapshot, result)
        self.assertTrue(any(d.code == "preflight.stage.controller_not_connected" for d in result.diagnostics))

    def test_invalid_parameters_rejected_statically_and_in_json(self):
        for field, value in (("range_um", 0), ("range_um", float("nan")),
                             ("range_um", True), ("range_um", 1e308),
                             ("step_um", 1e308), ("step_um", 0.01),
                             ("step_um", 100), ("speed", "bad"),
                             ("method", "bad"), ("n_frames", 1.5),
                             ("n_frames", True), ("peak_method", "bad")):
            with self.subTest(field=field, value=value):
                action = AutofocusCh7Action(**{field: value})
                result = PreCheckResult()
                action_params.check_autofocus(ExecutionTrace.build([action]).flat, None, result)
                self.assertTrue(result.errors)
                with self.assertRaises(ValueError):
                    action_from_dict(action.to_dict())

    def test_pairing_and_ruby_preparation(self):
        result = PreCheckResult()
        trace = ExecutionTrace.build([StartFollowingAction(), AutofocusCh7Action(), StopFollowingAction()])
        sequence_structure.check_follow_pairing(trace.ordered, result)
        self.assertTrue(any("autofocus_ch7 called while a follow" in e for e in result.errors))
        for actions, ruby_warning, xrd_warning in (
            ([AutofocusCh7Action(), TakeSpectrumAction()], False, False),
            ([AutofocusCh7Action(), SetTemperatureAction(300, ramp_rate=5), TakeSpectrumAction()], True, False),
            ([CompressToTargetPressureUsingRubyAction(), AutofocusCh7Action(), TakeXrdAction()], False, True),
        ):
            with self.subTest(actions=actions):
                result = PreCheckResult()
                sequence_structure.check_ruby_preparation(ExecutionTrace.build(actions).ordered, result)
                codes = [d.code for d in result.diagnostics]
                self.assertEqual("static.sequence.ruby_preparation_missing" in codes, ruby_warning)
                self.assertEqual("static.sequence.xrd_preparation_after_ruby_pressure_missing" in codes, xrd_warning)


if __name__ == "__main__":
    unittest.main()
