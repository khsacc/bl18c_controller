"""Tests for the Phase 4 extraction in apps/exp_scheduler/REORGANISATION_PLAN.md:

- GlobalXrdSettings / GlobalLimits / GlobalFollowSettings / GlobalCameraSettings
  moved from runner.py to scheduler_settings.py. Phase 4 had runner.py import
  them back by name with a "re-exported for backward compatibility" comment
  + `# noqa: F401` — but runner.py itself always needed these classes too
  (e.g. `GlobalXrdSettings()` as a constructor default in
  SequenceRunner.__init__), so the noqa was stale, and the by-name import
  meant runner.py kept re-exporting them as its own attributes regardless.
  Phase 9 removed the re-export for real: runner.py now does
  `from . import scheduler_settings` and refers to
  `scheduler_settings.GlobalXrdSettings` etc. internally, so
  `runner.GlobalXrdSettings` no longer exists. Every other importer
  (apps/exp_scheduler/ui/scheduler_window.py,
  tests/test_exp_scheduler_pre_validator.py) already used
  scheduler_settings.py directly — see REORGANISATION_PLAN.md Phase 9.
- validate_ch11_oscillation_settings moved from runner.py's private
  _validate_ch11_oscillation_settings to the public safety_rules module.
- The canonical settings serializer added alongside the dataclass move.
- global_limits_for_channel / global_limit_delta_mm / exceeded_global_limit
  extracted to safety_rules.py, replacing independent copies of the same
  judgment in runner.py and validator/pre_validator.py.
"""
import inspect
import sys
import types
import unittest

try:
    import serial  # noqa: F401
except ModuleNotFoundError:
    sys.modules["serial"] = types.SimpleNamespace(
        Serial=object,
        EIGHTBITS=8,
        PARITY_NONE="N",
        STOPBITS_ONE=1,
    )

from apps.exp_scheduler import runner
from apps.exp_scheduler import scheduler_settings as settings
from apps.exp_scheduler.actions import TakeXrdAction
from apps.exp_scheduler.device_context import DeviceContext
from apps.exp_scheduler.sequence import Sequence
from apps.exp_scheduler.safety_rules import (
    exceeded_global_limit,
    global_limit_delta_mm,
    global_limits_for_channel,
    validate_ch11_oscillation_settings,
)
from utils.stage.control_stage import PULSE_SCALE


class ReExportIdentityTests(unittest.TestCase):
    """Phase 9 removed runner.py's by-name re-export of the settings
    dataclasses (see this module's docstring) — runner.py now imports the
    scheduler_settings module itself and refers to
    scheduler_settings.GlobalXrdSettings etc., so these names must no
    longer exist as runner.* attributes at all."""

    def test_runner_no_longer_reexports_settings_classes(self):
        for name in (
            "GlobalXrdSettings", "GlobalLimits",
            "GlobalFollowSettings", "GlobalCameraSettings",
        ):
            self.assertFalse(hasattr(runner, name), f"runner.{name} should not exist")

    def test_runner_uses_the_scheduler_settings_module_directly(self):
        self.assertIs(runner.scheduler_settings, settings)

    def test_runner_no_longer_defines_ch11_oscillation_validator(self):
        self.assertNotIn("_validate_ch11_oscillation_settings", vars(runner))


class GlobalLimitsTests(unittest.TestCase):
    def test_defaults_are_unconfigured(self):
        gl = settings.GlobalLimits()
        self.assertFalse(gl.is_fully_configured())

    def test_fully_configured_requires_all_six_fields(self):
        gl = settings.GlobalLimits(
            ch3_minus_mm=1.0, ch3_plus_mm=1.0,
            ch4_minus_mm=1.0, ch4_plus_mm=1.0,
            ch5_minus_mm=1.0, ch5_plus_mm=0.0,  # 0.0 (locked) still counts as configured
        )
        self.assertTrue(gl.is_fully_configured())


class XrdFilenameSuffixTests(unittest.TestCase):
    def test_suffixes_combine_in_fixed_order_with_four_digit_index(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.assertEqual(runner._xrd_filename_stem(d, "scan", ()), "scan")
            (d / "scan_0001_2x2.tif").touch()
            (d / "other_0001_2x2.tif").touch()
            (d / "scan_note.txt").touch()
            self.assertEqual(runner._xrd_filename_stem(d, "scan", ("index",)), "scan_0002")
            stem = runner._xrd_filename_stem(
                d, "scan", ("index", "datetime_time", "datetime_full"))
            self.assertRegex(
                stem, r"^scan_\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_0002$")

    def test_instrument_suffixes_come_first_and_only_when_connected(self):
        import tempfile
        import time
        from pathlib import Path

        class _Backend:
            def __init__(self, readings):
                self.readings = readings

            def get_cached_readings(self):
                return self.readings

        pace = _Backend({"connected": True, "timestamp": time.time(),
                         "pressure_mpa": 1.0004})
        lakeshore = _Backend({"connected": True, "timestamp": time.time(),
                              "temperature_a_k": 150.0, "temperature_b_k": 200.31,
                              "target_setpoint_k": 200.0})
        keys = ("index", "temperature_b", "pressure_gas", "temperature_set")
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            ctx = DeviceContext(pace5000=pace, lakeshore=lakeshore)
            self.assertEqual(runner._xrd_filename_stem(d, "scan", keys, ctx=ctx),
                             "scan_Pgas_1.00MPa_Tset_200.00K_TB_200.31K_0001")
            # Instrument OFF → silently omitted.
            skipped = []
            self.assertEqual(runner._xrd_filename_stem(
                d, "scan", keys, ctx=DeviceContext(lakeshore=lakeshore), skipped=skipped),
                "scan_Tset_200.00K_TB_200.31K_0001")
            self.assertEqual(skipped, [])
            # Instrument ON but disconnected / stale → omitted and reported.
            pace.readings = {"connected": False}
            lakeshore.readings = dict(lakeshore.readings, timestamp=time.time() - 60)
            skipped = []
            self.assertEqual(runner._xrd_filename_stem(d, "scan", keys, ctx=ctx,
                                                       skipped=skipped),
                             "scan_Tset_200.00K_0001")
            self.assertEqual(skipped, ["pressure_gas", "temperature_b"])

    def test_pressure_suffix_keeps_two_decimal_places_across_a_sequence(self):
        import tempfile
        import time
        from pathlib import Path

        class Backend:
            def __init__(self):
                self.pressure = 0.8

            def get_cached_readings(self):
                return {"connected": True, "timestamp": time.time(),
                        "pressure_mpa": self.pressure,
                        "target_pressure_mpa": 1.0}

        pace = Backend()
        ctx = DeviceContext(pace5000=pace)
        with tempfile.TemporaryDirectory() as tmp:
            for pressure, expected in ((0.8, "0.80"), (0.82, "0.82"),
                                       (0.84, "0.84")):
                pace.pressure = pressure
                self.assertEqual(
                    runner._xrd_filename_stem(Path(tmp), "scan", ("pressure_gas",), ctx=ctx),
                    f"scan_Pgas_{expected}MPa",
                )

    def test_resolved_xrd_carries_global_suffixes(self):
        execution = runner.SequenceRunner(
            Sequence(actions=[]), DeviceContext(),
            global_xrd=settings.GlobalXrdSettings(filename_suffixes=("index",)),
        )
        self.assertEqual(execution._resolve_xrd(TakeXrdAction()).filename_suffixes, ("index",))


class RubyFilenameSuffixTests(unittest.TestCase):
    def test_suffix_order_and_collision_without_date_or_index(self):
        import tempfile
        import time
        from pathlib import Path

        class Backend:
            def __init__(self, readings):
                self.readings = readings

            def get_cached_readings(self):
                return self.readings

        ctx = DeviceContext(
            pace5000=Backend({"connected": True, "timestamp": time.time(),
                              "pressure_mpa": 1.0}),
            lakeshore=Backend({"connected": True, "timestamp": time.time(),
                               "target_setpoint_k": 200.0, "temperature_b_k": 200.3}),
        )
        with tempfile.TemporaryDirectory() as tmp:
            save_dir = Path(tmp)
            path = runner._spectrum_save_path(
                save_dir, "ruby", ("temperature_b", "index", "pressure_gas",
                                   "temperature_set"), 1, ctx=ctx,
            )
            self.assertEqual(path.name,
                             "ruby_Pgas_1.00MPa_Tset_200.00K_TB_200.30K_attempt_01.npz")
            path.touch()
            self.assertEqual(runner._spectrum_save_path(
                save_dir, "ruby", (), 1).name, "ruby_attempt_01.npz")
            self.assertEqual(runner._spectrum_save_path(
                save_dir, "ruby", ("temperature_b", "pressure_gas",
                                   "temperature_set"), 1, ctx=ctx,
            ).name, "ruby_Pgas_1.00MPa_Tset_200.00K_TB_200.30K_attempt_01_2.npz")

    def test_date_and_time_follow_instrument_suffixes(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = runner._spectrum_save_path(
                Path(tmp), "ruby", ("datetime_time", "datetime_full"), 2,
            )
            self.assertRegex(path.name,
                             r"^ruby_\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}_"
                             r"\d{2}-\d{2}-\d{2}_attempt_02\.npz$")


class XrdPrefixInheritanceTests(unittest.TestCase):
    def test_runner_uses_run_name_instead_of_legacy_prefixes(self):
        execution = runner.SequenceRunner(
            Sequence(actions=[]), DeviceContext(),
            global_xrd=settings.GlobalXrdSettings(prefix="beamtime"),
        )
        self.assertEqual(execution._resolve_xrd(TakeXrdAction()).prefix, "run_XRD")
        self.assertEqual(
            execution._resolve_xrd(TakeXrdAction(prefix="sample_a")).prefix,
            "run_XRD",
        )

    def test_legacy_action_prefix_remains_explicit(self):
        legacy = TakeXrdAction.from_dict({"type": "take_xrd", "prefix": "scan"})
        self.assertEqual(legacy.prefix, "scan")
        self.assertIsNone(TakeXrdAction.from_dict(legacy.to_dict()).prefix)
        self.assertIsNone(TakeXrdAction.from_dict(TakeXrdAction().to_dict()).prefix)

    def test_ignored_prefix_does_not_change_settings_fingerprint(self):
        follow = settings.GlobalFollowSettings()
        camera = settings.GlobalCameraSettings()
        default = settings.canonical_settings_json(
            None, settings.GlobalXrdSettings(prefix="scan"), follow, camera,
        )
        changed = settings.canonical_settings_json(
            None, settings.GlobalXrdSettings(prefix="beamtime"), follow, camera,
        )
        self.assertEqual(default, changed)


class CanonicalSettingsTests(unittest.TestCase):
    # Hardcoded (not derived from the dataclasses/module constant) so that
    # adding, removing, or renaming a field — or bumping
    # SETTINGS_SCHEMA_VERSION — fails one of these tests and forces a
    # conscious update here. A test that instead derived its expectation
    # from dataclasses.fields()/the module constant would silently track
    # any such change and could never catch a fingerprint-relevant drift.

    def test_includes_schema_and_pinned_version_literal(self):
        d = settings.canonical_settings_dict(
            None, settings.GlobalXrdSettings(), settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
        )
        self.assertEqual(d["schema"], "exp_scheduler.global_settings")
        self.assertEqual(d["version"], "32")
        self.assertIsNone(d["global_limits"])
        self.assertEqual(d["global_shutter"], {
            "only_open_during_xrd": False,
            "stop_on_ring_fault": True,
        })

    def test_global_limits_field_set_is_pinned(self):
        d = settings.canonical_settings_dict(
            settings.GlobalLimits(), settings.GlobalXrdSettings(),
            settings.GlobalFollowSettings(), settings.GlobalCameraSettings(),
        )
        self.assertEqual(
            set(d["global_limits"].keys()),
            {
                "ch3_minus_mm", "ch3_plus_mm",
                "ch4_minus_mm", "ch4_plus_mm",
                "ch5_minus_mm", "ch5_plus_mm",
            },
        )

    def test_global_xrd_field_set_is_pinned(self):
        d = settings.canonical_settings_dict(
            None, settings.GlobalXrdSettings(), settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
        )
        self.assertEqual(
            set(d["global_xrd"].keys()),
            {
                "exposure_ms", "filename_suffixes", "dark_file", "dark_enabled",
                "defect_file", "defect_enabled", "defect_mode", "defect_kernel",
                "flip_v", "flip_h",
                "oscillate", "osc_pos_a_deg", "osc_pos_b_deg",
                "osc_dwell_ms", "osc_speed",
                "instant1d_enabled", "instant1d_bin_width_deg",
                "instant1d_correct_diamond_thickness", "instant1d_diamond_thickness_mm",
                "instant1d_find_spots_before_1d",
                "instant1d_mask_file",
                "instant1d_min_2theta", "instant1d_max_2theta",
                "instant1d_autosave", "instant1d_fmt_csv", "instant1d_fmt_tsv",
                "instant1d_fmt_gsas", "instant1d_fmt_igor", "instant1d_units",
                "instant1d_send_pdi", "instant1d_transport",
            },
        )

    def test_global_follow_field_set_is_pinned(self):
        d = settings.canonical_settings_dict(
            None, settings.GlobalXrdSettings(), settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
        )
        self.assertEqual(
            set(d["global_follow"].keys()),
            {
                "reference_path", "tracking_method", "gasket_ellipse",
                "gasket_sample_point", "gasket_sample_mode", "gasket_reference_digest", "gasket_tolerance_px",
                "gasket_tolerance_um",
                "gasket_average_frames", "gasket_allow_uniform_scale",
                "interval_s", "similarity_threshold",
                "max_correction_ch4_um", "max_correction_ch5_um",
                "xy_max_retries",
                "autofocus_range_um", "autofocus_steps",
                "autofocus_method", "autofocus_n_frames", "autofocus_speed",
                "autofocus_peak_method",
            },
        )

    def test_gasket_frame_count_changes_settings_fingerprint(self):
        default = settings.canonical_settings_json(
            None, settings.GlobalXrdSettings(), settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
        )
        ten_frames = settings.canonical_settings_json(
            None, settings.GlobalXrdSettings(),
            settings.GlobalFollowSettings(gasket_average_frames=10),
            settings.GlobalCameraSettings(),
        )
        self.assertNotEqual(default, ten_frames)

    def test_gasket_uniform_scale_changes_settings_fingerprint(self):
        default = settings.canonical_settings_json(
            None, settings.GlobalXrdSettings(), settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
        )
        scaled = settings.canonical_settings_json(
            None, settings.GlobalXrdSettings(),
            settings.GlobalFollowSettings(gasket_allow_uniform_scale=True),
            settings.GlobalCameraSettings(),
        )
        self.assertNotEqual(default, scaled)

    def test_global_camera_field_set_is_pinned(self):
        d = settings.canonical_settings_dict(
            None, settings.GlobalXrdSettings(), settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
        )
        self.assertEqual(set(d["global_camera"].keys()), set())

    def test_global_spectrum_field_set_is_pinned_and_secret_is_excluded(self):
        d = settings.canonical_settings_dict(
            None, settings.GlobalXrdSettings(), settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
            settings.GlobalSpectrumSettings(api_key="top-secret"),
        )
        self.assertEqual(
            set(d["global_spectrum"].keys()),
            {
                "base_url", "api_key_configured",
                "offset_ch4_pulse", "offset_ch5_pulse",
                "offset_ch3_pulse", "ruby_positions", "ruby_offset_origin",
                "xrd_reference_ch3_pulse", "spectrum_reference_ch3_pulse",
                "xrd_reference_ch4_pulse", "xrd_reference_ch5_pulse",
                "spectrum_reference_ch4_pulse", "spectrum_reference_ch5_pulse",
                "exposure_time_s", "filename_suffixes", "r_squared_min", "em_gain_max",
                "max_accumulations", "search_enabled", "search_when", "search_channels",
                "search_range_ch3_um", "search_range_ch4_um", "search_range_ch5_um",
                "search_step_ch3_um", "search_step_ch4_um", "search_step_ch5_um",
                "fit_function", "baseline_model",
                "speed", "settle_ms", "timeout_s",
                "pressure_enabled", "pressure_scale",
                "temperature_correction_enabled", "temperature_scale",
                "temperature_source", "manual_temperature_k",
                "temperature_max_age_s", "ruby_references",
            },
        )
        self.assertNotIn("api_key", d["global_spectrum"])
        self.assertNotIn("top-secret", settings.canonical_settings_json(
            None, settings.GlobalXrdSettings(), settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
            settings.GlobalSpectrumSettings(api_key="top-secret"),
        ))

    def test_field_values_round_trip_through_the_dict(self):
        gl = settings.GlobalLimits(ch3_minus_mm=1.5, ch3_plus_mm=2.5)
        d = settings.canonical_settings_dict(
            gl, settings.GlobalXrdSettings(exposure_ms=500),
            settings.GlobalFollowSettings(interval_s=10.0),
            settings.GlobalCameraSettings(),
        )
        self.assertEqual(d["global_limits"]["ch3_minus_mm"], 1.5)
        self.assertEqual(d["global_xrd"]["exposure_ms"], 500)
        self.assertEqual(d["global_follow"]["interval_s"], 10.0)
        self.assertEqual(d["global_camera"], {})

    def test_json_is_deterministic_for_equal_values(self):
        args = (
            settings.GlobalLimits(ch3_minus_mm=1.0),
            settings.GlobalXrdSettings(),
            settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
        )
        first = settings.canonical_settings_json(*args)
        second = settings.canonical_settings_json(*args)
        self.assertEqual(first, second)
        # A fresh, field-for-field-equal set of objects (different instances)
        # must produce the identical string — this is the fingerprint-
        # readiness property from REORGANISATION_PLAN.md §5.5: never rely on
        # repr() or object identity.
        third = settings.canonical_settings_json(
            settings.GlobalLimits(ch3_minus_mm=1.0),
            settings.GlobalXrdSettings(),
            settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
        )
        self.assertEqual(first, third)

    def test_json_changes_when_a_field_changes(self):
        base = settings.canonical_settings_json(
            None, settings.GlobalXrdSettings(), settings.GlobalFollowSettings(),
            settings.GlobalCameraSettings(),
        )
        changed = settings.canonical_settings_json(
            None, settings.GlobalXrdSettings(exposure_ms=999),
            settings.GlobalFollowSettings(), settings.GlobalCameraSettings(),
        )
        self.assertNotEqual(base, changed)

    def test_global_positions_are_fingerprinted(self):
        args = (None, settings.GlobalXrdSettings(), settings.GlobalFollowSettings(),
                settings.GlobalCameraSettings(), settings.GlobalSpectrumSettings())
        first = settings.canonical_settings_json(
            *args, settings.GlobalPositions(ch9_in=1779),
        )
        changed = settings.canonical_settings_json(
            *args, settings.GlobalPositions(ch9_in=1800),
        )
        self.assertNotEqual(first, changed)
        self.assertNotIn("allow_very_high_speed", first)

    def test_old_sequence_speed_override_is_discarded_on_load_and_save(self):
        old = {
            "schema": "exp_scheduler", "version": 1, "actions": [],
            "global_positions": {"ch9_in": 1800, "allow_very_high_speed": True},
        }
        sequence = Sequence.from_dict(old)
        self.assertEqual(sequence.global_positions, {"ch9_in": 1800})
        self.assertEqual(sequence.to_dict()["global_positions"], {"ch9_in": 1800})
        self.assertTrue(old["global_positions"]["allow_very_high_speed"])


class Ch11OscillationValidatorTests(unittest.TestCase):
    def test_valid_settings_return_distinct_pulse_targets(self):
        pos_a, pos_b = validate_ch11_oscillation_settings(-5.0, 20.0, 0, "M")
        self.assertEqual(pos_a, round(-5.0 / PULSE_SCALE[11]))
        self.assertEqual(pos_b, round(20.0 / PULSE_SCALE[11]))
        self.assertNotEqual(pos_a, pos_b)

    def test_rejects_non_numeric_position(self):
        with self.assertRaises(ValueError):
            validate_ch11_oscillation_settings("not-a-number", 20.0, 0, "M")

    def test_rejects_non_finite_position(self):
        with self.assertRaises(ValueError):
            validate_ch11_oscillation_settings(float("nan"), 20.0, 0, "M")
        with self.assertRaises(ValueError):
            validate_ch11_oscillation_settings(float("inf"), 20.0, 0, "M")

    def test_rejects_negative_dwell(self):
        with self.assertRaises(ValueError):
            validate_ch11_oscillation_settings(-5.0, 20.0, -1, "M")

    def test_rejects_non_integer_dwell(self):
        with self.assertRaises(ValueError):
            validate_ch11_oscillation_settings(-5.0, 20.0, 1.5, "M")

    def test_rejects_bool_dwell(self):
        # bool is a subclass of int in Python; must not silently pass as 0/1 ms.
        with self.assertRaises(ValueError):
            validate_ch11_oscillation_settings(-5.0, 20.0, True, "M")

    def test_rejects_invalid_speed(self):
        with self.assertRaises(ValueError):
            validate_ch11_oscillation_settings(-5.0, 20.0, 0, "X")

    def test_rejects_endpoints_resolving_to_the_same_pulse(self):
        with self.assertRaises(ValueError):
            validate_ch11_oscillation_settings(0.0, PULSE_SCALE[11] / 2, 0, "M")


class GlobalLimitPureRuleTests(unittest.TestCase):
    """global_limits_for_channel / global_limit_delta_mm /
    exceeded_global_limit — was independently re-implemented in both
    runner.py (SequenceRunner._limits_for_ch / _check_global_limits_before_
    move / _check_global_limits) and validator/pre_validator.py
    (_violates_global_limits); both now delegate to these three pure
    functions (no controller/backend needed to exercise them)."""

    def test_limits_for_channel_none_when_global_limits_unset(self):
        self.assertIsNone(global_limits_for_channel(None, 3))

    def test_limits_for_channel_none_for_non_limited_channel(self):
        gl = settings.GlobalLimits(ch3_minus_mm=1.0, ch3_plus_mm=1.0)
        for ch in (1, 2, 6, 7, 8, 9, 10, 11):
            self.assertIsNone(global_limits_for_channel(gl, ch))

    def test_limits_for_channel_returns_configured_pair(self):
        gl = settings.GlobalLimits(ch4_minus_mm=2.0, ch4_plus_mm=3.0)
        self.assertEqual(global_limits_for_channel(gl, 4), (2.0, 3.0))

    def test_delta_mm_matches_pulse_to_mm_conversion(self):
        # 1000 pulses at 2.0 um/pulse (Ch4's PULSE_SCALE) = 2.0 mm
        self.assertAlmostEqual(
            global_limit_delta_mm(1000, 0, PULSE_SCALE[4]), 2.0
        )
        self.assertAlmostEqual(
            global_limit_delta_mm(0, 1000, PULSE_SCALE[4]), -2.0
        )

    def test_exceeded_global_limit_within_range_is_none(self):
        self.assertIsNone(exceeded_global_limit(0.5, 1.0, 1.0))

    def test_exceeded_global_limit_plus(self):
        self.assertEqual(exceeded_global_limit(1.5, 1.0, 1.0), "plus")

    def test_exceeded_global_limit_minus(self):
        self.assertEqual(exceeded_global_limit(-1.5, 1.0, 1.0), "minus")

    def test_exceeded_global_limit_ignores_unconfigured_direction(self):
        # plus_mm=None: no matter how large delta_mm is in the + direction,
        # only the configured (minus) direction can report a violation.
        self.assertIsNone(exceeded_global_limit(1000.0, 1.0, None))
        self.assertEqual(exceeded_global_limit(-1000.0, 1.0, None), "minus")

    def test_runner_and_pre_validator_no_longer_inline_the_delta_mm_formula(self):
        # The old duplicated formula was `(target_pos - baseline) *
        # PULSE_SCALE[ch] / 1000.0` (or `current`/`baseline_pos` variants)
        # inlined directly in both files. Both must now go through
        # global_limit_delta_mm() instead. REORGANISATION_PLAN.md Phase 6
        # moved the PreValidator side of this (_violates_global_limits) from
        # validator/pre_validator.py into validator/checks/stage.py.
        for module in (runner, __import__(
            "apps.exp_scheduler.validator.checks.stage", fromlist=["_x"]
        )):
            source = inspect.getsource(module)
            self.assertNotIn("PULSE_SCALE[ch] / 1000", source)
            self.assertIn("global_limit_delta_mm", source)
            self.assertIn("exceeded_global_limit", source)


if __name__ == "__main__":
    unittest.main()
