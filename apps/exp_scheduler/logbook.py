"""Compact experiment notebooks, rendered with the app's existing Qt runtime.

The runner owns the data until QThread.finished. PDF rendering is then done on
its GUI thread, after hardware cleanup. No report code queries an instrument.
"""
from __future__ import annotations

import copy
import math
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PureWindowsPath

from utils.pressure_mean import PressureReading, error_parts, mean_pressure

from . import ruby_pressure
from .run_files import run_filename


def stamp() -> str:
    return datetime.now().isoformat(timespec="seconds")


def number(value, digits=3) -> str:
    if value is None or isinstance(value, bool):
        return "n/a"
    try:
        return f"{float(value):.{digits}f}" if math.isfinite(float(value)) else "n/a"
    except (TypeError, ValueError):
        return "n/a"


def filename(path: str, *, stem=False) -> str:
    # Also handles a Windows run inspected from a development machine.
    name = PureWindowsPath(str(path)).name
    return str(Path(name).stem) if stem else name


@dataclass
class Notebook:
    name: str
    settings: dict = field(default_factory=dict)
    positions: dict = field(default_factory=dict)
    diamond_mm: float | None = None
    started: str = field(default_factory=stamp)
    steps: list[dict] = field(default_factory=list)
    ended: str = ""
    outcome: str = ""

    def begin(self, index: int, action: dict, variables: dict) -> None:
        action = copy.deepcopy(action)
        for key in list(action):
            if key.endswith("_var"):
                action[key[:-4]] = variables.get(action.pop(key))
        self.steps.append(dict(index=index, action=action, started=stamp(),
                               finished="", entries=[], status="running"))

    def record(self, index: int, kind: str, **values) -> None:
        step = next((s for s in reversed(self.steps) if s["index"] == index), None)
        if step is not None:
            step["entries"].append(dict(kind=kind, time=stamp(), **copy.deepcopy(values)))

    def finish(self, index: int, status: str) -> None:
        step = next((s for s in reversed(self.steps) if s["index"] == index), None)
        if step is not None:
            step.update(finished=stamp(), status=status)


# Plain, bold and boxed fragments share one wrapping/pagination implementation.
@dataclass
class Fragment:
    text: str
    bold: bool = False
    boxed: bool = False


@dataclass
class Paragraph:
    parts: list[Fragment]


@dataclass
class Table:
    headings: list[str]
    rows: list[list[str]]
    pressure_column: int | None = None


@dataclass
class Operation:
    started: str
    finished: str
    blocks: list


@dataclass
class Photo:
    path: str
    data: bytes | None = None


def paragraph(text: str) -> Paragraph:
    return Paragraph([Fragment(text)])


def _clock(value: str) -> str:
    return value[11:19] if len(value) >= 19 else value


def _change(old, new, digits=3) -> str:
    return ((number(old, digits) + " → ") if old is not None else "") + number(new, digits)


def _ruby_scales(settings: dict) -> tuple[str, str]:
    pressure = settings.get("pressure_scale_label") or ruby_pressure.pressure_scale_label(settings.get("pressure_scale", ""))
    temperature = ""
    if settings.get("temperature_correction_enabled"):
        temperature = settings.get("temperature_scale_label") or ruby_pressure.temperature_scale_label(settings.get("temperature_scale", ""))
    return pressure, temperature


def _ruby_blocks(step: dict, default_scales: tuple[str, str]) -> list:
    action = step["action"]
    compression = "using_ruby" in action["type"]
    entries = [e for e in step["entries"] if e["kind"] == "ruby"]
    pressure = any(e.get("pressure") for e in entries)
    correction = any(e.get("pressure", {}).get("temperature_correction_enabled") for e in entries)
    title = "Ruby fluorescence"
    if compression:
        title = ("Relative " if "relative" in action["type"] else "")
        title += "Decompression" if action["type"].startswith("decompress") else "Compression"
        target = next((e["target"] for e in step["entries"] if e["kind"] == "ruby_target"),
                      action.get("target_sample_pressure_gpa"))
        title += f' using {action.get("position_name", "Default")}; Target Psample = {number(target)} GPa'
    blocks = [paragraph(title)]
    if not entries:
        return blocks
    headings = (["Time"] if compression else []) + ["Ruby"]
    if compression:
        headings += ["Pgas / MPa"]
    headings += ["R1 / nm"]
    pressure_column = len(headings) if pressure else None
    if pressure:
        headings += ["Psample / GPa"]
    headings += ["R²"]
    if correction:
        headings += ["Tcorr / K"]
    rows = []
    valid = []
    pressure_labels, temperature_labels = [], []
    for entry in entries:
        p = entry.get("pressure") or {}
        row = ([_clock(entry.get("end_time") or entry["time"])] if compression else []) + [entry["ruby"]]
        if compression:
            row += [number(entry.get("gas_pressure"))]
        row += [number(entry.get("peak_nm"))]
        if pressure:
            measured = p.get("status") == "valid"
            value = number(p.get("pressure_gpa")) if measured else "n/a"
            if measured:
                valid.append(PressureReading(p["pressure_gpa"], *error_parts(p), p.get("pressure_scale", "")))
                if p.get("pressure_err_gpa") is not None:
                    value += " ± " + number(p["pressure_err_gpa"])
            row += [value]
        row += [number(entry.get("r_squared"))]
        if correction:
            row += [number(p.get("measured_temperature_k"), 2)
                    if p.get("temperature_correction_enabled") else "—"]
        rows.append(row)
        label, temperature_label = _ruby_scales(p)
        if label and label != default_scales[0] and label not in pressure_labels:
            pressure_labels.append(label)
        if p and temperature_label != default_scales[1]:
            label = temperature_label or "Off"
            if label not in temperature_labels:
                temperature_labels.append(label)
    blocks.append(Table(headings, rows, pressure_column))
    formula = []
    if pressure_labels:
        formula.append("Pressure: " + ", ".join(pressure_labels))
    if temperature_labels:
        formula.append("Temperature correction: " + ", ".join(temperature_labels))
    if formula:
        blocks.append(paragraph("; ".join(formula)))
    if valid and not compression:
        mean = mean_pressure(valid)
        blocks.append(paragraph(f'Mean Psample = {number(mean.mean_gpa)} ± {number(mean.err_gpa)} GPa (n = {mean.count})'))
    warnings = list(dict.fromkeys(e.get("pressure", {}).get("error", "") for e in entries
                                 if e.get("pressure", {}).get("status") != "valid"))
    for warning in filter(None, warnings):
        blocks.append(paragraph("Pressure unavailable: " + warning))
    return blocks


def logbook_blocks(book: Notebook) -> list:
    blocks = [paragraph(f'Experiment: {book.name}    Date: {book.started[:10]}')]
    pos = dict(book.positions)
    for key, operation, parameter in (("ch9_in", "microscope_out_and_fpd_in", "fpd_in_pos"),
                                      ("ch8", "fpd_out_and_microscope_in", "microscope_in_pos")):
        values = []
        for step in book.steps:
            if step["action"]["type"] == operation:
                value = step["action"].get(parameter)
                value = book.positions.get(key, "n/a") if value is None else value
                if str(value) not in values:
                    values.append(str(value))
        if values:
            pos[key] = " / ".join(values)
    blocks += [paragraph(f'FPD IN (pulse): Ch9 = {pos.get("ch9_in", "n/a")}'),
               paragraph('Microscope IN (pulse): ' + "; ".join(
                   f'Ch{ch} = {pos.get(f"ch{ch}", "n/a")}' for ch in (6, 7, 8)))]
    if book.diamond_mm is not None:
        blocks.append(paragraph(f'Diamond thickness correction: {book.diamond_mm:g} mm'))
    pressure_records = [e["pressure"] for step in book.steps for e in step["entries"]
                        if e["kind"] == "ruby" and e.get("pressure")]
    settings = book.settings.get("global_spectrum", {})
    default_scales = _ruby_scales(settings if settings.get("pressure_scale") else
                                  pressure_records[0] if pressure_records else {})
    if pressure_records:
        formula = []
        if default_scales[0]:
            formula.append("Pressure: " + default_scales[0])
        if default_scales[1]:
            formula.append("Temperature correction: " + default_scales[1])
        if formula:
            blocks.append(paragraph("; ".join(formula)))
    blocks = [Operation(book.started, "", blocks)]
    date = book.started[:10]
    for step in book.steps:
        a, entries = step["action"], step["entries"]
        op = a["type"]
        if op in {"move_absolute", "move_relative", "microscope_out_and_fpd_in", "fpd_out_and_microscope_in",
                  "start_following", "stop_following", "follow_sample_position", "align_to_reference", "autofocus_ch7"}:
            continue
        if step["started"][:10] != date:
            date = step["started"][:10]
            blocks.append(Operation("", "", [paragraph("Date: " + date)]))
        first_block = len(blocks)
        if op == "take_spectrum" or "using_ruby" in op:
            blocks.extend(_ruby_blocks(step, default_scales))
        elif op == "take_xrd":
            for e in entries:
                if e["kind"] != "xrd":
                    continue
                parts = [Fragment("XRD "),
                         Fragment(filename(e["file"], stem=True), boxed=True) if e["file"] else Fragment("Image not saved")]
                detail = f'Exposure: {e["exposure_ms"] / 1000:g} s; binning: {e["binning"]}'
                parts.append(Fragment("  " + detail))
                blocks.append(Paragraph(parts))
                if e["oscillate"]:
                    blocks.append(paragraph(f'Oscillation: {e["osc_a"]:g}° ↔ {e["osc_b"]:g}°'))
                start, end = e["start"], e["end"]
                coordinates = "; ".join(f'CH{ch} = {start[f"Ch{ch}_pulse"]}'
                                        for ch in (3, 4, 5) if start.get(f"Ch{ch}_pulse") is not None)
                if coordinates:
                    blocks.append(paragraph(coordinates))
                env = []
                if any(x.get("pressure_MPa") is not None for x in (start, end)):
                    env.append(f'Pgas = {number(start.get("pressure_MPa"))} → {number(end.get("pressure_MPa"))} MPa')
                if e.get("tset") is not None:
                    env.append(f'Tset = {number(e["tset"], 2)} K')
                if env:
                    blocks.append(paragraph("; ".join(env)))
                temps = []
                for axis in ("a", "b"):
                    first, last = start.get(f"temperature_{axis}_K"), end.get(f"temperature_{axis}_K")
                    if first is not None or last is not None:
                        mean = (first + last) / 2 if first is not None and last is not None else None
                        temps.append(f'T{axis.upper()} = {number(first, 2)} → {number(last, 2)} K (Mean: {number(mean, 2)} K)')
                if temps:
                    blocks.append(paragraph("; ".join(temps)))
            rings = [e for e in entries if e["kind"] == "ring"]
            if rings:
                labels = {4: "User", 5: "User Top-UP"}
                blocks.append(paragraph("BC = " + " → ".join(number(e["current"], 1) for e in rings)
                                        + " mA (" + " → ".join(labels.get(e["status"], str(e["status"])) for e in rings) + ")"))
        elif op in {"set_pressure", "set_and_wait_pressure", "set_temperature", "set_and_wait_temperature"}:
            kind = "pressure_set" if "pressure" in op else "temperature_set"
            for e in entries:
                if e["kind"] == kind:
                    label, unit, digits = ("Pgas,set", "MPa", 3) if kind == "pressure_set" else ("Tset", "K", 2)
                    rate = "Ramp off" if e["rate"] == 0 else f'ramp: {number(e["rate"], digits)} {unit}/min'
                    blocks.append(paragraph(f'{label}: {_change(e.get("old"), e["value"], digits)} {unit} ({rate})'))
                elif e["kind"] == "temperature_reached":
                    blocks.append(paragraph(f'T{e["channel"]} reached {number(e["value"], 2)} K.'))
        elif op in {"wait_pressure", "wait_temperature"}:
            for e in entries:
                if e["kind"] == "pressure_reached":
                    blocks.append(paragraph(f'Pgas reached {number(e["value"])} MPa.'))
                elif e["kind"] == "temperature_reached":
                    blocks.append(paragraph(f'T{e["channel"]} reached {number(e["value"], 2)} K.'))
        elif op in {"save_snapshot", "save_reference_image"}:
            for e in entries:
                if e["kind"] == "photo":
                    label = "Microscope photograph" if op == "save_snapshot" else "Reference photograph"
                    blocks.append(Paragraph([Fragment(f'{label} '), Fragment(filename(e["file"]), boxed=True)]))
                    blocks.append(Photo(e["file"], e.get("image")))
        elif op == "wait":
            seconds = a["duration_s"]
            duration = f'{seconds / 60:g} min' if seconds >= 60 and seconds % 60 == 0 else f'{seconds:g} s'
            blocks.append(paragraph(f'Wait: {duration}'))
        elif op == "log_message":
            message = next((e["message"] for e in entries if e["kind"] == "message"), a["message"])
            blocks.append(paragraph(f'Note: {message}'))
        elif step["status"] != "completed" and op not in {"wait", "log_message"}:
            pass
        elif op == "set_control_mode":
            blocks.append(paragraph(f'PACE5000: {"Control" if a["enabled"] else "Measure"}'))
        elif op == "set_heater":
            blocks.append(paragraph(f'LakeShore heater range: ' + {0: "Off", 1: "Low", 2: "Medium", 3: "High"}.get(a["range_index"], str(a["range_index"]))))
        elif op == "all_heaters_off":
            blocks.append(paragraph(f'LakeShore: All heaters OFF'))
        elif op == "set_speed":
            blocks.append(paragraph(f'Stage speed: CH{a["ch"]} = {a["speed"]}'))
        elif op in {"normal_stop", "emergency_stop"}:
            blocks.append(paragraph(f'Stage {op.replace("_", " ")} issued'))
        elif op == "take_dark":
            blocks.append(paragraph(f'Dark acquisition (exposure: {a["exposure_ms"] / 1000:g} s; image not saved)'))
        if step["status"] != "completed":
            blocks.append(paragraph(f'{op}: {step["status"]}.'))
        contents = blocks[first_block:]
        if op != "wait" and step["finished"] and step["finished"][:10] != step["started"][:10]:
            contents.append(paragraph("Finished on " + step["finished"][:10]))
        if contents:
            blocks[first_block:] = [Operation(step["started"], "" if op == "wait" else step["finished"], contents)]
    blocks.append(Operation(book.ended, "", [paragraph(f'{book.outcome or "Sequence outcome unavailable"}.')]))
    return blocks


def conditions_blocks(book: Notebook) -> list:
    blocks = [paragraph(f'Experiment conditions: {book.name}    {book.started.replace("T", " ")}')]

    def add_values(data: dict, prefix=""):
        for key, value in data.items():
            if key in {"api_key", "api_key_configured", "base_url", "schema", "version"}:
                continue
            label = (prefix + key).replace("_", " ")
            if isinstance(value, dict):
                add_values(value, prefix + key + ".")
            elif value is not None:
                rendered = ", ".join(map(str, value)) if isinstance(value, (tuple, list)) else str(value)
                blocks.append(paragraph(f'{label}: {rendered}'))
    add_values(book.settings)
    # Per-step overrides and pressure-control limits belong here, not in the notebook.
    seen = set()
    for step in book.steps:
        action = step["action"]
        key = repr(action)
        if key not in seen:
            seen.add(key)
            blocks.append(paragraph(f'Step {step["index"] + 1}: {action["type"]}'))
            add_values({k: v for k, v in action.items() if k != "type"})
    return blocks


class _Pdf:
    """Point-based A4 painter; repeated table headers and bounded image size."""
    def __init__(self, path: Path, title: str):
        from PyQt6.QtCore import QMarginsF
        from PyQt6.QtGui import QFont, QPageSize, QPainter, QPdfWriter
        self.writer = QPdfWriter(str(path))
        self.writer.setResolution(72)
        self.writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        self.writer.setPageMargins(QMarginsF(12, 12, 12, 12))
        self.writer.setTitle(title)
        self.painter = QPainter(self.writer)
        if not self.painter.isActive():
            raise OSError("Could not start PDF painter")
        self.font = QFont("Arial")
        self.font.setPointSizeF(9)
        self.painter.setFont(self.font)
        self.page_width, self.height = self.writer.width(), self.writer.height()
        self.left = 0.0
        self.width = self.page_width
        self._operation = None
        self._operation_min_y = 0.0
        self.y = 0.0
        self.page = 1

    def new_page(self):
        self.footer()
        if not self.writer.newPage():
            raise OSError("Could not add PDF page")
        self.page += 1
        self.y = 0.0
        if self._operation is not None:
            self._draw_times(self._operation)

    def footer(self):
        from PyQt6.QtCore import QRectF, Qt
        self.painter.drawText(QRectF(0, self.height - 12, self.page_width, 12), Qt.AlignmentFlag.AlignRight, str(self.page))

    def ensure(self, height):
        if self.y + height > self.height - 22:
            self.new_page()

    def paragraph(self, block: Paragraph):
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QFontMetricsF
        # Wrap ordinary text at spaces, long filenames at character boundaries.
        x = 0.0
        line_height = 15.0
        self.ensure(line_height)
        for part in block.parts:
            font = self.font
            font.setBold(part.bold)
            self.painter.setFont(font)
            metrics = QFontMetricsF(font, self.writer)
            tokens = part.text.splitlines(keepends=True)
            for line in tokens:
                words = [line.rstrip("\n")] if part.boxed else line.rstrip("\n").split(" ")
                for i, word in enumerate(words):
                    text = word + (" " if not part.boxed and i < len(words) - 1 else "")
                    while text:
                        padding = 4 if part.boxed else 0
                        available = self.width - x - padding
                        if metrics.horizontalAdvance(text) > available and x > 0:
                            self.y += line_height
                            self.ensure(line_height)
                            x = 0
                            continue
                        count = len(text)
                        while count > 1 and metrics.horizontalAdvance(text[:count]) > self.width - x - padding:
                            count -= 1
                        chunk, text = text[:count], text[count:]
                        width = metrics.horizontalAdvance(chunk) + padding
                        if part.boxed:
                            self.painter.drawRect(QRectF(self.left + x, self.y, width, 13))
                        self.painter.drawText(QRectF(self.left + x + (2 if part.boxed else 0), self.y, width, line_height), chunk)
                        x += width
                        if text:
                            self.y += line_height
                            self.ensure(line_height)
                            x = 0
                if line.endswith("\n"):
                    self.y += line_height
                    self.ensure(line_height)
                    x = 0
        self.y += line_height

    def table(self, block: Table):
        from PyQt6.QtCore import QRectF, Qt
        from PyQt6.QtGui import QFont, QFontMetricsF, QTextDocument, QTextOption
        header_font = QFont("Arial")
        header_font.setPixelSize(8)
        header_font.setBold(True)
        metrics = QFontMetricsF(header_font, self.writer)
        widths = []
        for heading in block.headings:
            minimum = {"Time": 45, "Ruby": 45, "Pgas / MPa": 52, "R1 / nm": 46,
                       "Psample / GPa": 90, "R²": 34, "Tcorr / K": 48}.get(heading, 0)
            widths.append(max(minimum, metrics.horizontalAdvance(heading) + 10))
        spare = self.width - sum(widths)
        widths = ([width + spare / len(widths) for width in widths] if spare >= 0 else
                  [width * self.width / sum(widths) for width in widths])

        def row(cells, header=False):
            docs = []
            for index, cell in enumerate(cells):
                doc = QTextDocument()
                doc.documentLayout().setPaintDevice(self.writer)
                font = QFont("Arial")
                font.setPixelSize(8)
                font.setBold(header or index == block.pressure_column)
                doc.setDefaultFont(font)
                option = QTextOption()
                option.setWrapMode(QTextOption.WrapMode.WrapAnywhere)
                doc.setDefaultTextOption(option)
                doc.setDocumentMargin(0)
                doc.setTextWidth(widths[index] - 8)
                doc.setPlainText(cell)
                docs.append(doc)
            height = max(d.size().height() for d in docs) + 8
            if self.y + height > self.height - 22:
                self.new_page()
                if not header:
                    row(block.headings, True)
            x = self.left
            for index, doc in enumerate(docs):
                rect = QRectF(x, self.y, widths[index], height)
                if header:
                    self.painter.fillRect(rect, Qt.GlobalColor.lightGray)
                self.painter.save()
                self.painter.translate(x + 4, self.y + 4)
                doc.drawContents(self.painter)
                self.painter.restore()
                x += widths[index]
            self.y += height
        self.ensure(50)
        row(block.headings, True)
        for cells in block.rows:
            row(cells)
        self.y += 3

    def photo(self, block: Photo):
        from PyQt6.QtCore import QRectF, Qt
        from PyQt6.QtGui import QImage
        image = QImage.fromData(block.data) if block.data is not None else QImage(block.path)
        if image.isNull():
            self.paragraph(paragraph("Photograph unavailable"))
            return
        size = image.size().scaled(210, 130, Qt.AspectRatioMode.KeepAspectRatio)
        self.ensure(size.height() + 5)
        self.painter.drawImage(QRectF(self.left, self.y, size.width(), size.height()), image)
        self.y += size.height() + 5

    def _draw_times(self, block: Operation):
        from PyQt6.QtCore import QRectF, Qt
        from PyQt6.QtGui import QFont, QFontMetricsF
        font = QFont(self.font)
        font.setBold(False)
        self.painter.setFont(font)
        # Exactly one timestamp plus small cell padding, independent of page width.
        self.time_width = QFontMetricsF(font, self.writer).horizontalAdvance("00:00:00") + 6
        times = [_clock(block.started)] if block.started else []
        if block.finished:
            times += ["|", _clock(block.finished)]
        for index, value in enumerate(times):
            self.painter.drawText(QRectF(0, self.y + index * 13, self.time_width, 13),
                                  Qt.AlignmentFlag.AlignHCenter, value)
        self._operation_min_y = self.y + max(15, len(times) * 13)

    def operation(self, block: Operation):
        from PyQt6.QtCore import QLineF
        from PyQt6.QtGui import QColor, QPen
        # Keep the heading with the first table row or photograph when possible.
        minimum = 140 if any(isinstance(b, (Table, Photo)) for b in block.blocks) else 65
        self.ensure(minimum)
        self._operation = block
        self._draw_times(block)
        origin = self.time_width + 12
        self.left, self.width = origin, self.page_width - origin
        for index, child in enumerate(block.blocks):
            # Operation name stays at the column edge; its details are indented.
            self.left = origin + (10 if index else 0)
            self.width = self.page_width - self.left
            self.draw_block(child)
        self.y = max(self.y, self._operation_min_y) + 5
        self.painter.save()
        self.painter.setPen(QPen(QColor("#b8b8b8"), 0.4))
        self.painter.drawLine(QLineF(0, self.y, self.page_width, self.y))
        self.painter.restore()
        self.y += 7
        self._operation = None
        self.left, self.width = 0.0, self.page_width

    def draw_block(self, block):
        if isinstance(block, Operation):
            self.operation(block)
        elif isinstance(block, Table):
            self.table(block)
        elif isinstance(block, Photo):
            self.photo(block)
        else:
            self.paragraph(block)

    def close(self):
        self.footer()
        self.painter.end()


def write_pdf(path: Path, blocks: list, title: str) -> None:
    temporary = path.with_name(path.stem + ".tmp.pdf")
    pdf = None
    try:
        pdf = _Pdf(temporary, title)
        for block in blocks:
            pdf.draw_block(block)
        pdf.close()
        pdf = None
        if not temporary.is_file() or not temporary.stat().st_size:
            raise OSError("Qt did not create the PDF")
        os.replace(temporary, path)
    finally:
        if pdf is not None:
            pdf.painter.end()
        temporary.unlink(missing_ok=True)


def save_reports(book: Notebook, log_dir: Path) -> list[tuple[Path, Exception]]:
    """Independent exports: a failed report never suppresses the other report."""
    failures = []
    for suffix, build in (("logbook.pdf", logbook_blocks), ("conditions.pdf", conditions_blocks)):
        path = log_dir / run_filename(book.name, suffix)
        try:
            write_pdf(path, build(book), book.name)
        except Exception as exc:
            failures.append((path, exc))
    return failures
