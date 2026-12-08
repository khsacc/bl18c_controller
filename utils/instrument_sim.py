"""Hardware-free instruments owned by the main launcher in debug mode.

PACE reuses the real backend's signals, cache and verified high-level
operations, replacing only connection and command I/O. No sockets or VISA
resources are opened. This is a UI simulator, not a device protocol model.
"""
import time

from apps.PACE5000.pace5000_backend import Pace5000Backend
from apps.scan2d.free_2d_scan_backend import GpibReaderSim


class Pace5000BackendSim(Pace5000Backend):
    FULL_SCALE_MPA = 100.0

    def __init__(self):
        super().__init__()
        self._pressure = 0.0
        self._target = 0.0
        self._slew = 0.02
        self._output = False
        self._factor = 1.0
        self._band = 0.01
        self._dwell = self.DEFAULT_STABILITY_DWELL_S
        self._in_band_since = None
        self._last_update = time.monotonic()

    def connect_device(self):
        if self.connected:
            return
        self.connected = True
        self._last_update = time.monotonic()
        self.connection_status_changed.emit(True)
        self.poll_pressure()
        self.timer.start(500)

    def _advance(self):
        now = time.monotonic()
        if self._output:
            delta = self._target - self._pressure
            step = min(abs(delta), self._slew * (now - self._last_update))
            self._pressure += step if delta >= 0 else -step
        self._last_update = now
        if abs(self._pressure - self._target) <= self._band:
            if self._in_band_since is None:
                self._in_band_since = now
        else:
            self._in_band_since = None

    def write(self, cmd):
        if not self.connected:
            return
        with self.lock:
            self._advance()
            key, _, value = cmd.upper().partition(" ")
            if key == ":UNIT:PRES":
                self._factor = {"MPA": 1.0, "BAR": 0.1}[value]
            elif key == ":SOUR:PRES":
                self._target = float(value) * self._factor
                self._in_band_since = None
            elif key == ":SOUR:PRES:SLEW":
                self._slew = max(0.0, float(value) * self._factor)
            elif key == ":OUTP:STAT":
                self._output = bool(int(value))
            elif key == ":SOUR:PRES:INL":
                self._band = float(value) / 100 * self.FULL_SCALE_MPA
                self._in_band_since = None
            elif key == ":SOUR:PRES:INL:TIME":
                self._dwell = float(value)
                self._in_band_since = None
            elif key not in ("*CLS", ":SOUR:PRES:SLEW:MODE", ":SOUR:PRES:SLEW:OVER"):
                raise ValueError(f"Unsupported simulated PACE5000 command: {cmd}")

    def _query_line(self, cmd):
        if not self.connected:
            return None
        with self.lock:
            self._advance()
            stable = (self._in_band_since is not None and
                      time.monotonic() - self._in_band_since >= self._dwell)
            values = {
                ":SENS:PRES?": self._pressure / self._factor,
                ":SOUR:PRES?": self._target / self._factor,
                ":SOUR:PRES:SLEW?": self._slew / self._factor,
                ":OUTP:STAT?": int(self._output),
                ":SOUR:PRES:COMP1?": self.FULL_SCALE_MPA / self._factor,
                ":SOUR:PRES:COMP2?": -0.1 / self._factor,
                ":SOUR:PRES:EFF?": 0.0,
                ":INST:SENS1:FULL?": self.FULL_SCALE_MPA / self._factor,
                ":SYST:ERR?": '0,"No error"',
                ":SENS:PRES:INL?": f"{self._pressure / self._factor},{int(stable)}",
            }
            try:
                return f"{cmd.rstrip('?')} {values[cmd.upper()]}"
            except KeyError:
                raise ValueError(f"Unsupported simulated PACE5000 query: {cmd}") from None


class Keithley2000ReaderSim(GpibReaderSim):
    """Shared dummy current reader; retains the existing Gaussian scan model."""
    is_talk_only = False

    def __init__(self):
        super().__init__(um_per_pulse_x=1.0, um_per_pulse_y=1.0)
        self._closed = False

    def prepare(self):
        if self._closed:
            raise RuntimeError("Simulated Keithley is closed")

    def read_transmitted(self):
        self.prepare()
        return super().read_transmitted()

    def set_current_position(self, x_pulse, y_pulse=0):
        # Rotation scans report one translation coordinate; 2D scans report two.
        super().set_current_position(x_pulse, y_pulse)

    def set_theta(self, theta_deg):
        pass

    def query(self, command):
        self.prepare()
        key = command.strip().upper()
        if key == "*IDN?":
            return "KEITHLEY INSTRUMENTS INC.,MODEL 2000,SIMULATION,0"
        if key in (":FETCH?", ":READ?", "READ?"):
            return str(self.read_transmitted())
        if key == ":FUNC?":
            return '"CURR:DC"'
        raise ValueError(f"Unsupported simulated Keithley query: {command}")

    def write(self, command):
        self.prepare()
        raise ValueError(f"Unsupported simulated Keithley command: {command}")

    def close(self):
        self._closed = True
