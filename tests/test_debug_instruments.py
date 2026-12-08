"""Debug startup/reconnection must never open real instrument transports."""
import unittest
from unittest.mock import Mock, patch

from PyQt6.QtWidgets import QApplication, QMessageBox

import main
from utils.instrument_sim import Pace5000BackendSim, Keithley2000ReaderSim


class DebugInstrumentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    def _launcher(self):
        for name in ("CameraSession", "PdiService", "SlackService"):
            ctx = patch.object(main, name, Mock())
            ctx.start()
            self.addCleanup(ctx.stop)
        patches = (
            patch.object(main.ModeSelectorLauncher, "_start_pace_readings_server", Mock()),
            patch.object(main.ModeSelectorLauncher, "_start_lakeshore_readings_server", Mock()),
            patch.object(main.ModeSelectorLauncher, "_start_gpib_detection", Mock()),
            patch.object(main, "Pace5000Backend", Mock(side_effect=AssertionError("Real PACE"))),
            patch.object(main, "Keithley2000Reader", Mock(side_effect=AssertionError("Real Keithley")), create=True),
            patch.object(main, "_KEITHLEY_AVAILABLE", False),
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
        )
        for ctx in patches:
            ctx.start()
            self.addCleanup(ctx.stop)
        window = main.ModeSelectorLauncher(debug=True)
        self.addCleanup(window.close)
        return window

    def test_debug_startup_reconnect_and_cleanup(self):
        launcher = self._launcher()
        assert launcher._stage_ok
        assert launcher.radicon_cb.isChecked()
        for checkbox, status in (
            (launcher.pace5000_cb, launcher.pace5000_status_label),
            (launcher.lakeshore_cb, launcher.lakeshore_status_label),
            (launcher.keithley_cb, launcher.keithley_status_label),
        ):
            assert checkbox.isChecked()
            assert "Simulation" in status.text()
        assert launcher.btn_pace5000.isEnabled()
        assert launcher.btn_lakeshore.isEnabled()
        assert isinstance(launcher.pace5000_backend, Pace5000BackendSim)
        assert isinstance(launcher.keithley_reader, Keithley2000ReaderSim)
        assert launcher.lakeshore_backend._simulate

        pace = launcher.pace5000_backend
        lake = launcher.lakeshore_backend
        reader = launcher.keithley_reader
        for checkbox in (launcher.pace5000_cb, launcher.lakeshore_cb, launcher.keithley_cb):
            checkbox.click()
            assert not checkbox.isChecked()
            checkbox.click()
            assert checkbox.isChecked()
        assert not pace.connected
        assert not pace.timer.isActive()
        assert not lake.is_connected
        with self.assertRaisesRegex(RuntimeError, "closed"):
            reader.read_transmitted()
        assert launcher.pace5000_backend.connected
        assert launcher.lakeshore_backend.is_connected
        assert launcher.keithley_reader.read_transmitted() >= 0
        pace = launcher.pace5000_backend
        lake = launcher.lakeshore_backend
        reader = launcher.keithley_reader
        launcher.close()
        assert not pace.connected
        assert not pace.timer.isActive()
        assert not lake.is_connected
        with self.assertRaisesRegex(RuntimeError, "closed"):
            reader.read_transmitted()


    def test_pace_sim_ramp_units_cache_and_stability(self):
        clock = [0.0]
        ctx = patch("utils.instrument_sim.time.monotonic", lambda: clock[0])
        ctx.start()
        self.addCleanup(ctx.stop)
        pace = Pace5000BackendSim()
        pace.connect_device()
        try:
            pace.set_pressure_with_ramp(10.0, 60.0, unit="Bar")
            pace.set_control_mode(True)
            clock[0] = 5.0
            self.assertAlmostEqual(pace.get_pressure(), 5.0)
            pace.poll_pressure()
            self.assertAlmostEqual(pace.get_cached_readings()["pressure_mpa"], 0.5)
            self.assertAlmostEqual(pace.get_cached_readings()["target_pressure_mpa"], 1.0)
            pace.write(":SOUR:PRES:INL 0.01")
            clock[0] = 10.0
            assert pace.get_pressure_in_limits() == (10.0, False)
            clock[0] = 12.0
            assert pace.get_pressure_in_limits() == (10.0, True)
            pace.set_active_pressure_unit("MPa")
            self.assertAlmostEqual(pace.get_pressure(), 1.0)
            with self.assertRaisesRegex(RuntimeError, "source pressure"):
                pace.set_pressure_with_ramp(101.0, 60.0)
        finally:
            pace.stop()
        assert pace.get_cached_readings()["pressure_mpa"] is None


    def test_keithley_sim_diagnostic_queries(self):
        reader = Keithley2000ReaderSim()
        reader.set_current_position(10)
        reader.set_theta(30.0)
        reader.set_current_position(10, 20)
        assert "SIMULATION" in reader.query("*IDN?")
        assert float(reader.query(":FETCH?")) >= 0
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            reader.query(":UNKNOWN?")
        reader.close()

if __name__ == "__main__":
    unittest.main()
