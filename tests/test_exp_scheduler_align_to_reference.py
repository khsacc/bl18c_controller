"""
align_to_reference() tests — apps/exp_scheduler.

align_to_reference is the one-shot counterpart of start_following /
follow_sample_position: a single follow correction cycle (XY correction +
optional Ch3 autofocus) run synchronously on the main run thread, after
which the sequence proceeds to the next step. These tests pin down the DSL /
JSON round trip, the runner behaviour (one cycle, no background thread,
works after an earlier stop_following()), and the validator rule that it
must not be used inside an open start_following session.
"""
from __future__ import annotations

import ast
import itertools
import json
import os
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import serial  # noqa: F401
except ModuleNotFoundError:
    sys.modules["serial"] = types.SimpleNamespace(
        Serial=object,
        EIGHTBITS=8,
        PARITY_NONE="N",
        STOPBITS_ONE=1,
    )

import cv2
import numpy as np
from PyQt6.QtWidgets import QApplication, QCheckBox

_app = QApplication.instance() or QApplication([])

from apps.exp_scheduler.actions import (
    AlignToReferenceAction,
    StartFollowingAction,
    StopFollowingAction,
    action_from_dict,
)
from apps.exp_scheduler.device_context import DeviceContext
from apps.exp_scheduler.dsl.parser import SequenceBuilder
from apps.exp_scheduler.dsl.validator import ASTValidator
from apps.exp_scheduler.runner import SequenceRunner
from apps.exp_scheduler.sequence import Sequence
from apps.exp_scheduler.ui.step_editor import _page_align_to_reference
from apps.exp_scheduler.validator.pre_validator import PreValidator
from apps.interactive_camera import gasket_follow

from tests.exp_scheduler_fakes import FakeStageController


class AlignToReferenceSerialisationTests(unittest.TestCase):
    def test_all_fields_round_trip_through_dsl_and_json(self):
        original = AlignToReferenceAction(
            reference_path="ref.png",
            similarity_threshold=0.7,
            max_correction_per_step_um=3.0,
            camera_index=1,
            autofocus_enabled=False,
            autofocus_range_um=10.0,
            autofocus_steps=5,
            move_ch4=False,
            move_ch5=False,
        )
        dsl_text = original.to_dsl() + "\n"
        self.assertEqual(ASTValidator().validate(dsl_text), [])
        rebuilt = SequenceBuilder().build(ast.parse(dsl_text)).actions[0]
        self.assertEqual(rebuilt, original)
        self.assertEqual(action_from_dict(original.to_dict()), original)

    def test_defaults_emit_bare_call(self):
        self.assertEqual(AlignToReferenceAction().to_dsl(), "align_to_reference()")

    def test_channel_selections_survive_dsl_and_json(self):
        for af, ch4, ch5 in itertools.product((False, True), repeat=3):
            with self.subTest(ch3=af, ch4=ch4, ch5=ch5):
                original = AlignToReferenceAction(
                    autofocus_enabled=af, move_ch4=ch4, move_ch5=ch5,
                )
                text = original.to_dsl()
                self.assertEqual(ASTValidator().validate(text), [])
                self.assertEqual(SequenceBuilder().build(ast.parse(text)).actions[0], original)
                self.assertEqual(action_from_dict(json.loads(json.dumps(original.to_dict()))),
                                 original)

    def test_older_json_keeps_xy_enabled_and_preserves_ch3_choice(self):
        restored = action_from_dict({"type": "align_to_reference", "autofocus_enabled": False})
        self.assertEqual(restored, AlignToReferenceAction(autofocus_enabled=False))


class AlignToReferenceEditorTests(unittest.TestCase):
    def test_channel_choices_preserve_hidden_overrides(self):
        for af, ch4, ch5 in itertools.product((False, True), repeat=3):
            with self.subTest(ch3=af, ch4=ch4, ch5=ch5):
                original = AlignToReferenceAction(
                    reference_path="ref.png", similarity_threshold=0.7,
                    max_correction_per_step_um=3, camera_index=1,
                    autofocus_range_um=10, autofocus_steps=5,
                    autofocus_enabled=af, move_ch4=ch4, move_ch5=ch5,
                )
                page = _page_align_to_reference()
                self.addCleanup(page.widget.close)
                page.fill(original)
                checkboxes = page.widget.findChildren(QCheckBox)
                self.assertEqual([box.isChecked() for box in checkboxes], [af, ch4, ch5])
                self.assertEqual(page.build(), original)
                for box in checkboxes:
                    box.toggle()
                updated = page.build()
                self.assertEqual(updated.autofocus_enabled, not af)
                self.assertEqual(updated.move_ch4, not ch4)
                self.assertEqual(updated.move_ch5, not ch5)
                updated.autofocus_enabled, updated.move_ch4, updated.move_ch5 = af, ch4, ch5
                self.assertEqual(updated, original)

    def test_new_step_selects_all_channels(self):
        page = _page_align_to_reference()
        self.addCleanup(page.widget.close)
        self.assertEqual(page.build(), AlignToReferenceAction())


class AlignToReferenceRunnerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ctrl = FakeStageController()
        self.runner = SequenceRunner(
            Sequence(actions=[]), DeviceContext(controller=self.ctrl),
            data_dir=self._tmp.name,
        )
        self.runner._logger.start(
            path="test", devices=[], sequence_dict={}, global_limits_dict={},
            data_dir=self._tmp.name,
        )
        self.addCleanup(self.runner._logger.stop)

        frame = np.full((4, 4, 3), 200, dtype=np.uint8)
        ref_path = Path(self._tmp.name) / "ref.png"
        cv2.imwrite(str(ref_path), frame)
        self.ref_path = str(ref_path)
        calibration = Path(self._tmp.name) / "calibration.json"
        calibration.write_text(json.dumps({"matrix_inv": [[1, 0], [0, 1]]}), encoding="utf-8")
        patcher = unittest.mock.patch("apps.exp_scheduler.runner._CALIBRATION_PATH", calibration)
        patcher.start()
        self.addCleanup(patcher.stop)

        # Fake an already-open camera session with a static, non-black frame.
        self.runner._camera_cap = object()
        self.runner._camera_index = 0
        self.runner._camera_current_frame = frame
        # Treat the static frame as newer than every stage move.
        self.runner._camera_last_frame_at = float("inf")

    def _align(self, action, af_calls):
        with unittest.mock.patch(
                "apps.exp_scheduler.runner.compute_xy_shift", return_value=(50, 50)), \
             unittest.mock.patch(
                "apps.exp_scheduler.runner.compute_similarity", return_value=1.0), \
             unittest.mock.patch.object(
                SequenceRunner, "_do_follow_autofocus",
                lambda *a, **kw: af_calls.append(1)):
            self.runner._do_align_to_reference(action)

    def test_single_cycle_moves_xy_and_runs_autofocus_once(self):
        af_calls: list[int] = []
        self._align(
            AlignToReferenceAction(
                reference_path=self.ref_path, max_correction_per_step_um=1e6,
            ),
            af_calls,
        )
        self.assertGreaterEqual(self.ctrl.call_count("move_ch_relative"), 1)
        self.assertEqual(af_calls, [1])
        self.assertIsNone(self.runner._follow_thread)

    def test_autofocus_disabled_skips_ch3(self):
        af_calls: list[int] = []
        self._align(
            AlignToReferenceAction(reference_path=self.ref_path, autofocus_enabled=False),
            af_calls,
        )
        self.assertEqual(af_calls, [])

    def test_similarity_retries_only_move_selected_channels(self):
        for af, ch4, ch5 in itertools.product((False, True), repeat=3):
            with self.subTest(ch3=af, ch4=ch4, ch5=ch5):
                self.ctrl.calls.clear()
                focus = unittest.mock.Mock()
                with unittest.mock.patch.object(self.runner, "_compute_xy_shift", return_value=(50, 50)), \
                     unittest.mock.patch.object(self.runner, "_compute_similarity", return_value=0.1), \
                     unittest.mock.patch.object(self.runner, "_do_follow_autofocus", focus):
                    self.runner._do_align_to_reference(AlignToReferenceAction(
                        reference_path=self.ref_path, autofocus_enabled=af,
                        move_ch4=ch4, move_ch5=ch5,
                    ))
                moves = [call[1] for call in self.ctrl.calls
                         if call[0] in ("move_ch_relative", "move_ch_absolute")]
                self.assertEqual(moves.count(4), 4 if ch4 else 0)
                self.assertEqual(moves.count(5), 4 if ch5 else 0)
                self.assertEqual(focus.call_count, int(af))
                self.assertIsNone(self.runner._follow_thread)

    def _gasket_config(self):
        self.runner._global_follow.tracking_method = "gasket_beta"
        self.runner._global_follow.xy_max_retries = 1
        return unittest.mock.patch.object(self.runner, "_resolve_gasket_reference", return_value={
            "tracking_method": "gasket_beta",
            "reference_frame": self.runner._camera_current_frame,
            "gasket_tolerance_um": 1.0,
            "gasket_um_matrix": np.eye(2),
            "gasket_reference_centre": (100., 100.),
            "gasket_target_centre": (0., 0.),
        })

    def test_gasket_retries_never_move_unselected_channel_or_relax_tolerance(self):
        from apps.exp_scheduler.runner import RunnerError
        for af, ch4, ch5 in itertools.product((False, True), repeat=3):
            with self.subTest(ch3=af, ch4=ch4, ch5=ch5):
                self.ctrl.calls.clear()
                focus = unittest.mock.Mock()
                with self._gasket_config(), \
                     unittest.mock.patch.object(self.runner, "_measure_gasket_average", return_value=(10., 10., 1.)), \
                     unittest.mock.patch.object(self.runner, "_do_follow_autofocus", focus), \
                     self.assertRaises(RunnerError) as caught:
                    self.runner._do_align_to_reference(AlignToReferenceAction(
                        reference_path=self.ref_path, autofocus_enabled=af,
                        move_ch4=ch4, move_ch5=ch5,
                    ))
                self.assertEqual(caught.exception.code, gasket_follow.ALIGNMENT_FAILED)
                moves = [call[1] for call in self.ctrl.calls if call[0] == "move_ch_relative"]
                self.assertEqual(moves.count(4), 4 if ch4 else 0)
                self.assertEqual(moves.count(5), 4 if ch5 else 0)
                self.assertEqual(focus.call_count, int(af))

    def test_gasket_recovery_obeys_selection_on_both_legs(self):
        for af, ch4, ch5 in itertools.product((False, True), repeat=3):
            with self.subTest(ch3=af, ch4=ch4, ch5=ch5):
                self.ctrl.calls.clear()
                focus = unittest.mock.Mock()
                # Reacquired rim displacement matches the axes actually moved,
                # allowing the return to succeed for every channel subset.
                measure = unittest.mock.Mock(side_effect=[
                    gasket_follow.GasketFollowError(gasket_follow.DETECTION_FAILED, "clipped rim"),
                    (100. if ch4 else 0., 100. if ch5 else 0., 1.),
                ])
                with self._gasket_config(), \
                     unittest.mock.patch.object(self.runner, "_measure_gasket_average", measure), \
                     unittest.mock.patch.object(self.runner, "_gasket_target", return_value=(0., 0.)), \
                     unittest.mock.patch.object(self.runner, "_do_follow_autofocus", focus):
                    self.runner._do_align_to_reference(AlignToReferenceAction(
                        reference_path=self.ref_path, autofocus_enabled=af,
                        move_ch4=ch4, move_ch5=ch5,
                    ))
                moves = [(call[1], call[2]) for call in self.ctrl.calls
                         if call[0] == "move_ch_relative"]
                for channel, enabled in ((4, ch4), (5, ch5)):
                    self.assertEqual([delta for ch, delta in moves if ch == channel],
                                     [100, -100] if enabled else [])
                self.assertEqual(focus.call_count, int(af))
                self.assertEqual(measure.call_count, 2)

    def test_runs_after_an_earlier_stop_following(self):
        # stop_following() leaves _follow_stop_event set; the one-shot cycle
        # must not mistake that for a stop request and silently do nothing.
        self.runner._follow_stop_event.set()
        af_calls: list[int] = []
        self._align(
            AlignToReferenceAction(
                reference_path=self.ref_path, max_correction_per_step_um=1e6,
            ),
            af_calls,
        )
        self.assertGreaterEqual(self.ctrl.call_count("move_ch_relative"), 1)
        self.assertEqual(af_calls, [1])

    def test_rejected_while_follow_thread_alive(self):
        self.runner._follow_thread = types.SimpleNamespace(is_alive=lambda: True)
        with self.assertRaisesRegex(RuntimeError, "follow session is active"):
            self.runner._do_align_to_reference(
                AlignToReferenceAction(reference_path=self.ref_path)
            )
        self.assertEqual(self.ctrl.call_count("move_ch_relative"), 0)


class AlignToReferenceValidatorTests(unittest.TestCase):
    def setUp(self):
        # These tests exercise session pairing, without opening a physical camera.
        self.enterContext(unittest.mock.patch(
            "apps.exp_scheduler.validator.pre_validator.camera_follow.check_camera",
        ))

    def test_inside_open_follow_session_is_an_error(self):
        sequence = Sequence(actions=[
            StartFollowingAction(),
            AlignToReferenceAction(),
            StopFollowingAction(),
        ])
        result = PreValidator().validate(sequence, DeviceContext())
        self.assertTrue(any(
            "align_to_reference called while a follow session" in e
            for e in result.errors
        ))

    def test_outside_follow_session_has_no_pairing_error(self):
        sequence = Sequence(actions=[AlignToReferenceAction()])
        result = PreValidator().validate(sequence, DeviceContext())
        self.assertFalse(any("follow session" in e for e in result.errors))


if __name__ == "__main__":
    unittest.main()
