"""Experiment-notebook content, PDF rendering and hardware-free runner capture."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# Qt's Windows offscreen plugin has no system fonts for PDF text rendering.
os.environ.setdefault("QT_QPA_PLATFORM", "windows" if os.name == "nt" else "offscreen")
from PyQt6.QtWidgets import QApplication
from PyQt6.QtPdf import QPdfDocument
from PyQt6.QtGui import QImage, QColor

from apps.exp_scheduler.actions import (
    TakeSpectrumAction, TakeXrdAction,
)
from apps.exp_scheduler.device_context import DeviceContext
from apps.exp_scheduler.logbook import (
    Notebook, Operation, Paragraph, Table, conditions_blocks, logbook_blocks, save_reports, write_pdf,
)
from apps.exp_scheduler.runner import SequenceRunner
from apps.exp_scheduler.scheduler_settings import GlobalShutterSettings
from apps.exp_scheduler.sequence import Sequence
from tests.test_exp_scheduler_xrd_master import _Pace, _LakeShore, _Radicon
from tests import test_exp_scheduler_spectrum as spectrum_tests
from tests.exp_scheduler_fakes import FakeStageController

_app = QApplication.instance() or QApplication([])


def flat_blocks(blocks):
    return [child for block in blocks
            for child in (flat_blocks(block.blocks) if isinstance(block, Operation) else [block])]


def text_of(blocks):
    blocks = flat_blocks(blocks)
    return "\n".join("".join(p.text for p in b.parts) if isinstance(b, Paragraph)
                     else "\n".join(" | ".join(row) for row in [b.headings, *b.rows])
                     if isinstance(b, Table) else "[photo]" for b in blocks)


class LogbookTests(unittest.TestCase):
    def book(self, op="take_spectrum", **action):
        book = Notebook("sample", {"global_spectrum": {"pressure_scale": "ruby_shen_2020",
                         "temperature_correction_enabled": True, "temperature_scale": "ruby_yen_nicol_1992",
                         "api_key": "SECRET"}}, {"ch9_in": 1779, "ch6": 1, "ch7": 2, "ch8": 3},
                        started="2026-12-04T18:00:00")
        book.begin(0, {"type": op, **action}, {})
        book.steps[0]["started"] = book.started
        book.finish(0, "completed")
        book.steps[0]["finished"] = book.started
        book.ended, book.outcome = "2026-12-04T19:00:00", "Sequence completed"
        return book

    def ruby(self, book, *, pressure=True, correction=True, file="spectrum.npz"):
        p = dict(status="valid", pressure_gpa=0.51, pressure_err_gpa=.001,
                 pressure_scale="ruby_shen_2020", temperature_correction_enabled=correction,
                 temperature_scale="ruby_yen_nicol_1992", measured_temperature_k=250.1) if pressure else {}
        book.record(0, "ruby", ruby="Ruby 1", peak_nm=694.325, r_squared=.998,
                    file=file, pressure=p, gas_pressure=1.1, gas_setpoint=1.0)

    def test_ruby_columns_shared_formula_and_pressure_bold(self):
        book = self.book()
        self.ruby(book)
        blocks = flat_blocks(logbook_blocks(book))
        table = next(b for b in blocks if isinstance(b, Table))
        self.assertNotIn("Pgas / MPa", table.headings)
        self.assertNotIn("Time", table.headings)
        self.assertEqual(table.rows[0][0], "Ruby 1")
        self.assertIn("Tcorr / K", table.headings)
        self.assertEqual(table.headings[table.pressure_column], "Psample / GPa")
        self.assertNotIn("File", table.headings)
        self.assertNotIn("spectrum", table.rows[0])
        text = text_of(blocks)
        self.assertIn("Pressure: Shen et al. 2020; Temperature correction: Yen and Nicol 1992", text)
        self.assertNotIn("Temperature used", text)
        self.assertNotIn(".npz", text)
        self.assertNotIn("SECRET", text_of(conditions_blocks(book)))

    def test_disabled_pressure_and_temperature_do_not_create_columns(self):
        book = self.book()
        self.ruby(book, pressure=False)
        table = next(b for b in flat_blocks(logbook_blocks(book)) if isinstance(b, Table))
        self.assertNotIn("Psample / GPa", table.headings)
        self.assertNotIn("Tcorr / K", table.headings)
        book = self.book()
        self.ruby(book, correction=False)
        table = next(b for b in flat_blocks(logbook_blocks(book)) if isinstance(b, Table))
        self.assertNotIn("Tcorr / K", table.headings)

    def test_compression_only_target_and_measurements_no_duplicate_summary(self):
        book = self.book("compress_by_relative_pressure_using_ruby", position_name="Ruby 1",
                         gas_pressure_increment=.1, max_allowed_gas_pressure=3.)
        self.ruby(book, file="")
        book.record(0, "ruby_target", target=.71)
        blocks = flat_blocks(logbook_blocks(book))
        table = next(b for b in blocks if isinstance(b, Table))
        self.assertIn("Pgas / MPa", table.headings)
        self.assertEqual(table.headings[0], "Time")
        self.assertNotIn("Pgas,set / MPa", table.headings)
        self.assertEqual(table.rows[0][table.headings.index("Pgas / MPa")], "1.100")
        self.assertNotIn("File", table.headings)
        self.assertNotIn("Not saved", table.rows[0])
        text = text_of(blocks)
        self.assertIn("Target Psample = 0.710 GPa", text)
        for unwanted in ("Target reached", "Mean Psample", "Accepted spectra", "increment", "limit"):
            self.assertNotIn(unwanted, text)
        self.assertIn("gas pressure increment: 0.1", text_of(conditions_blocks(book)))

    def test_invalid_pressure_is_not_presented_as_a_measurement(self):
        book = self.book()
        self.ruby(book)
        book.steps[0]["entries"][0]["pressure"].update(status="temperature_out_of_range", error="Outside range")
        text = text_of(logbook_blocks(book))
        self.assertNotIn("0.510", text)
        self.assertIn("Pressure unavailable: Outside range", text)

    def test_xrd_layout_and_header_exceptions(self):
        book = self.book("take_xrd")
        book.diamond_mm = 1.25
        book.record(0, "xrd", start_time=book.started,end_time=book.ended,file="scan.001.tif",
                    start={"Ch3_pulse":3,"Ch4_pulse":4,"Ch5_pulse":5,"Ch9_pulse":9,
                           "pressure_MPa":1.,"temperature_a_K":249.8,"temperature_b_K":250.1},
                    end={"pressure_MPa":1.002,"temperature_a_K":249.82,"temperature_b_K":250.14},
                    tset=250,exposure_ms=1000,binning="1×1",oscillate=False)
        blocks = flat_blocks(logbook_blocks(book))
        text = text_of(blocks)
        self.assertIn("TA = 249.80 → 249.82 K (Mean: 249.81 K); TB = 250.10 → 250.14 K (Mean: 250.12 K)", text)
        self.assertIn("Pgas = 1.000 → 1.002 MPa; Tset = 250.00 K", text)
        self.assertIn("Diamond thickness correction: 1.25 mm", text)
        self.assertNotIn("Psample", text)
        self.assertNotIn(".tif", text)
        self.assertEqual([f.text for b in blocks if isinstance(b, Paragraph) for f in b.parts if f.boxed], ["scan.001"])
        self.assertNotIn("CH9", text)
        self.assertIn("XRD scan.001  Exposure: 1 s; binning: 1×1", text)

    def test_scales_only_in_header_unless_step_uses_an_override(self):
        book = self.book()
        self.ruby(book)
        template = book.steps[0]["entries"][0]
        for index in range(1, 4):
            book.begin(index, {"type": "take_spectrum"}, {})
            book.record(index, **{key: value for key, value in template.items() if key != "time"})
            book.finish(index, "completed")
            book.steps[-1].update(started=book.started, finished=book.started)
        override = book.steps[2]["entries"][0]["pressure"]
        override.update(pressure_scale="ruby_mao_1986", temperature_scale="ruby_ragan_1992")
        blocks = logbook_blocks(book)
        header = text_of(blocks[0].blocks)
        self.assertIn("Pressure: Shen et al. 2020; Temperature correction: Yen and Nicol 1992", header)
        text = text_of(blocks)
        self.assertEqual(text.count("Shen et al. 2020"), 1)
        self.assertEqual(text.count("Yen and Nicol 1992"), 1)
        self.assertIn("Pressure: Mao et al. 1986; Temperature correction: Ragan et al. 1992",
                      text_of(blocks[3].blocks))
        self.assertNotIn("Pressure:", text_of(blocks[4].blocks))

    def test_mean_pressure_error_preserves_shared_scale_uncertainty(self):
        book = self.book()
        for value in (1., 3.):
            self.ruby(book)
            book.steps[0]["entries"][-1]["pressure"].update(
                pressure_gpa=value, pressure_err_peak_gpa=.03, pressure_err_scale_gpa=.04)
        self.assertIn("Mean Psample = 2.000 ± 0.045 GPa (n = 2)", text_of(logbook_blocks(book)))
        book.steps[0]["entries"][-1]["pressure"]["pressure_err_peak_gpa"] = None
        self.assertIn("Mean Psample = 2.000 ± n/a GPa (n = 2)", text_of(logbook_blocks(book)))
        book.steps[0]["entries"].pop()
        self.assertIn("Mean Psample = 1.000 ± 0.050 GPa (n = 1)", text_of(logbook_blocks(book)))

    def test_wait_only_has_start_time_and_renders_on_one_line(self):
        from apps.exp_scheduler.logbook import _Pdf
        book = self.book("wait", duration_s=60)
        book.steps[0]["finished"] = "2026-12-05T00:00:30"
        operation = logbook_blocks(book)[1]
        self.assertEqual(operation.started, book.started)
        self.assertEqual(operation.finished, "")
        self.assertEqual(text_of(operation.blocks), "Wait: 1 min")
        with tempfile.TemporaryDirectory() as directory:
            pdf = _Pdf(Path(directory, "wait.pdf"), "wait")
            pdf.operation(operation)
            pdf.close()
            self.assertLess(pdf.y, 30)

    def test_widest_ruby_table_header_renders_on_one_line(self):
        from apps.exp_scheduler.logbook import _Pdf
        book = self.book("compress_by_relative_pressure_using_ruby")
        self.ruby(book)
        table = next(b for b in flat_blocks(logbook_blocks(book)) if isinstance(b, Table))
        table.rows = []
        with tempfile.TemporaryDirectory() as directory:
            pdf = _Pdf(Path(directory, "header.pdf"), "header")
            # Match the inset used for measurement tables within an operation.
            pdf.left = 70
            pdf.width = pdf.page_width - pdf.left
            pdf.table(table)
            pdf.close()
            self.assertLess(pdf.y, 25)

    def test_movement_omitted_and_loop_values_resolved(self):
        book = self.book("move_absolute")
        book.begin(1, {"type":"set_pressure","pressure_var":"p"}, {"p":1.2})
        book.record(1, "pressure_set",old=1.,value=1.2,rate=.2)
        book.finish(1, "completed")
        text = text_of(logbook_blocks(book))
        self.assertNotIn("move_absolute", text)
        self.assertIn("Pgas,set: 1.000 → 1.200 MPa (ramp: 0.200 MPa/min)", text)
        self.assertEqual(book.steps[1]["action"]["pressure"], 1.2)

    def test_combined_pressure_suppresses_arrival_temperature_retains_arrival(self):
        book = self.book("set_and_wait_pressure")
        book.record(0,"pressure_set",old=1.,value=1.2,rate=.2)
        book.record(0,"pressure_reached",value=1.199)
        self.assertNotIn("reached",text_of(logbook_blocks(book)))
        book = self.book("set_and_wait_temperature")
        book.record(0,"temperature_set",old=300,value=250,rate=-2)
        book.record(0,"temperature_reached",channel="B",value=250.45)
        text = text_of(logbook_blocks(book))
        self.assertIn("Tset: 300.00 → 250.00 K (ramp: -2.00 K/min)",text)
        self.assertIn("TB reached 250.45 K.",text)
        self.assertNotIn("TA =",text)

    def test_real_xrd_runner_records_values_without_saving_image(self):
        pace,lake=_Pace(),_LakeShore()
        runner=SequenceRunner(Sequence([TakeXrdAction(save=False,exposure_ms=1)]),
            DeviceContext(controller=FakeStageController(),pace5000=pace,lakeshore=lake,
                          radicon=_Radicon(pace,lake)),
            global_shutter=GlobalShutterSettings(stop_on_ring_fault=False))
        runner._execute_actions(runner.run_plan)
        record=next(e for e in runner.notebook.steps[0]["entries"] if e["kind"]=="xrd")
        self.assertEqual(record["file"],"")
        self.assertEqual(record["start"]["temperature_b_K"],200.)
        self.assertEqual(record["end"]["temperature_b_K"],204.)
        self.assertEqual(runner.notebook.steps[0]["status"],"completed")

    def test_simulated_ruby_retries_omit_rejected_attempt_and_passed_only_records_file(self):
        from apps.exp_scheduler.spectrum_quality import SpectrumQuality
        helper=spectrum_tests.SpectrumActionTests()
        self.addCleanup(helper.doCleanups)
        with tempfile.TemporaryDirectory() as directory:
            runner,_=helper._quality_runner(directory)
            action=TakeSpectrumAction(save=False)
            runner._sequence=Sequence([action])
            with patch("apps.exp_scheduler.runner.assess_spectrum", side_effect=[
                    SpectrumQuality(False,True,r_squared=.5), SpectrumQuality(False,True,r_squared=.99)]):
                runner._execute_actions(runner.run_plan)
            entries=[e for e in runner.notebook.steps[0]["entries"] if e["kind"]=="ruby"]
            self.assertEqual(len(entries),1)
            self.assertEqual(entries[0]["r_squared"],.99)
            self.assertEqual(entries[0]["peak_nm"],694.2)
            self.assertTrue(Path(entries[0]["file"]).is_file())

    def test_render_multipage_repeat_headers_and_keep_conditions_separate(self):
        book=self.book()
        for i in range(65):
            self.ruby(book,file="sample_spectrum_Ruby1_"+"long_filename_"*8+f"{i}.npz")
        with tempfile.TemporaryDirectory() as directory:
            failures=save_reports(book,Path(directory))
            self.assertEqual(failures,[])
            doc=QPdfDocument(None)
            self.assertEqual(doc.load(str(Path(directory,"sample_logbook.pdf"))),QPdfDocument.Error.None_)
            self.assertGreater(doc.pageCount(),1)
            texts=[doc.getAllText(i).text() for i in range(doc.pageCount())]
            doc.close()
            del doc
            self.assertTrue(all("Psample" in t for t in texts[:-1]))
            self.assertIn("Sequence completed",texts[-1])
            self.assertNotIn("global spectrum", "\n".join(texts))
            self.assertFalse(list(Path(directory).glob("*.tmp.pdf")))

    def test_operations_have_separate_time_column_and_indented_details(self):
        from apps.exp_scheduler.logbook import _Pdf
        book = self.book()
        self.ruby(book)
        book.steps[0]["finished"] = "2026-12-04T18:01:00"
        blocks = logbook_blocks(book)
        operation = next(b for b in blocks if isinstance(b, Operation)
                         and any(isinstance(child, Table) for child in b.blocks))
        self.assertEqual(operation.started, "2026-12-04T18:00:00")
        self.assertEqual(operation.finished, "2026-12-04T18:01:00")
        self.assertEqual(operation.blocks[0].parts[0].text, "Ruby fluorescence")
        positions = []
        with tempfile.TemporaryDirectory() as directory:
            pdf = _Pdf(Path(directory, "layout.pdf"), "layout")
            with patch.object(pdf, "draw_block", side_effect=lambda b: positions.append((type(b), pdf.left))):
                pdf.operation(operation)
            pdf.close()
        self.assertEqual(positions[1][1] - positions[0][1], 10)
        # The conditions report keeps its independent, full-width layout.
        self.assertFalse(any(isinstance(b, Operation) for b in conditions_blocks(book)))

    def test_reference_photo_keeps_the_image_from_each_capture(self):
        runner = SequenceRunner(Sequence(), DeviceContext())
        runner.notebook.begin(0, {"type": "save_reference_image"}, {})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "reference.png")
            image = QImage(30, 20, QImage.Format.Format_RGB32)
            image.fill(QColor("red"))
            image.save(str(path))
            runner._note_photo(path)
            image.fill(QColor("blue"))
            image.save(str(path))
            recorded = runner.notebook.steps[0]["entries"][0]["image"]
            self.assertEqual(QImage.fromData(recorded).pixelColor(0, 0), QColor("red"))

    def test_header_snapshots_diamond_and_configured_positions(self):
        from types import SimpleNamespace
        from apps.exp_scheduler.scheduler_settings import GlobalPositions, GlobalXrdSettings
        poni = SimpleNamespace(ai=None, integration_ai=None, correct_diamond_thickness=True,
                               diamond_thickness_mm=1.25, poni_path=None)
        with patch("apps.exp_scheduler.runner.load_stage_settings", return_value={"ch6": "6", "ch7": "7"}):
            runner = SequenceRunner(Sequence(), DeviceContext(poni_state=poni),
                global_positions=GlobalPositions(ch9_in=900, ch8_in=800),
                global_xrd=GlobalXrdSettings(instant1d_enabled=True))
        poni.diamond_thickness_mm = 9
        self.assertEqual(runner.notebook.diamond_mm, 1.25)
        runner.notebook.begin(0, {"type": "microscope_out_and_fpd_in", "fpd_in_pos": 901}, {})
        runner.notebook.finish(0, "completed")
        text = text_of(logbook_blocks(runner.notebook))
        self.assertIn("FPD IN (pulse): Ch9 = 901", text)
        self.assertIn("Microscope IN (pulse): Ch6 = 6; Ch7 = 7; Ch8 = 800", text)
        off = SequenceRunner(Sequence(), DeviceContext(poni_state=poni))
        self.assertIsNone(off.notebook.diamond_mm)

    def test_render_failure_preserves_previous_pdf_and_cleans_temporary_file(self):
        from apps.exp_scheduler.logbook import _Pdf, paragraph
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "notebook.pdf")
            path.write_bytes(b"previous PDF")
            with patch.object(_Pdf, "paragraph", side_effect=OSError("render failed")):
                with self.assertRaises(OSError):
                    write_pdf(path, [paragraph("test")], "test")
            self.assertEqual(path.read_bytes(), b"previous PDF")
            self.assertFalse(list(Path(directory).glob("*.tmp.pdf")))

    def test_report_failure_does_not_suppress_other_export(self):
        book=self.book()
        with tempfile.TemporaryDirectory() as directory:
            original=write_pdf
            def fail_one(path,blocks,title):
                if path.name.endswith("logbook.pdf"):
                    raise OSError("disk full")
                return original(path,blocks,title)
            with patch("apps.exp_scheduler.logbook.write_pdf",side_effect=fail_one):
                failures=save_reports(book,Path(directory))
            self.assertEqual(len(failures),1)
            self.assertTrue(Path(directory,"sample_conditions.pdf").is_file())


if __name__=="__main__":
    unittest.main()
