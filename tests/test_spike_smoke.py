"""Smoke tests for Phase 0 Spike scripts using synthetic read-only fixtures."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import openpyxl

ROOT_DIR = Path(__file__).resolve().parents[1]
SPIKE_DIR = ROOT_DIR / "scripts" / "spike"
SRC_DIR = ROOT_DIR / "src"
for p in (SPIKE_DIR, SRC_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from jlc_fab_verify.safety import compute_path_sha256
from spike_00_env_check import run_env_check
from spike_01_inspect_eprj3 import inspect_eprj3_project
from spike_02_inspect_fab_package import inspect_fab_package
from spike_03_raster_connectivity_bench import run_benchmark


class TestPhase0Spikes(unittest.TestCase):
    def test_spike_00_env_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = run_env_check(Path(tmp))
            installed_map = {p["import_name"]: p["installed"] for p in report["packages"]}
            for pkg in ("jsonschema", "openpyxl", "numpy", "PIL"):
                self.assertTrue(installed_map.get(pkg), msg=f"Expected package {pkg} installed")
            self.assertTrue((Path(tmp) / "spike_00_env_report.json").is_file())

    def test_spike_01_inspect_eprj3_readonly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj = base / "demo_proj"
            (proj / "pcb").mkdir(parents=True)
            (proj / "sch" / "sheet1").mkdir(parents=True)
            (proj / "demo.eprj3").write_text(json.dumps({"name": "demo"}), encoding="utf-8")
            epcb_lines = [
                json.dumps(["HEAD", {"unit": "10mil"}]),
                json.dumps(["PAD", "p1", 100.0, 200.0]),
                json.dumps(["VIA", "v1", 150.0, 250.0]),
            ]
            (proj / "pcb" / "main.epcb2").write_text("\n".join(epcb_lines), encoding="utf-8")
            (proj / "sch" / "sheet1" / "lite.evar").write_text(
                json.dumps({"dnp": ["R9"]}), encoding="utf-8"
            )

            sha_before = compute_path_sha256(proj)
            out_dir = base / "spike_out"
            report = inspect_eprj3_project(proj, out_dir)
            sha_after = compute_path_sha256(proj)

            self.assertEqual(sha_before, sha_after)
            self.assertEqual(report["epcb2_files"]["pcb/main.epcb2"]["record_count"], 3)
            self.assertIn("sch/sheet1/lite.evar", report["evar_files"])

    def test_spike_02_inspect_fab_package_zip_xlsx_g85(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bom_xlsx = base / "BOM_BoardA.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["Comment", "Designator", "Footprint", "LCSC Part"])
            ws.append(["100nF", "C1, C2, C3", "C0603", "C14663"])
            wb.save(bom_xlsx)
            wb.close()

            pkg_zip = base / "fab_clean.zip"
            with zipfile.ZipFile(pkg_zip, "w") as zf:
                zf.writestr(
                    "Gerber_TopLayer.GTL",
                    "%TF.FileFunction,Copper,L1,Top*%\n%MOMM*%\n%FSLAX36Y36*%\n%LPD*%\nG36*\n%LPC*%\nM02*\n",
                )
                zf.writestr(
                    "Drill_PTH_Through.DRL",
                    "M48\nMETRIC,TZ\nT1C0.300\n%\nT1\nX010000Y010000\nX012000Y012000G85X013500Y012000\nM30\n",
                )
                zf.writestr(
                    "PickPlace_BoardA.csv",
                    "Designator,Mid X,Mid Y,Layer,Rotation\nU1,25.0mm,18.0mm,Top,0\nR1,10.0mm,5.0mm,Bottom,90\n",
                )
                zf.write(bom_xlsx, arcname="BOM_BoardA.xlsx")

            sha_before = compute_path_sha256(pkg_zip)
            out_dir = base / "spike_out"
            report = inspect_fab_package(pkg_zip, out_dir)
            sha_after = compute_path_sha256(pkg_zip)

            self.assertEqual(sha_before, sha_after)
            self.assertEqual(report["gerber_details"]["Gerber_TopLayer.GTL"]["lpc_clear_count"], 1)
            self.assertEqual(report["drill_details"]["Drill_PTH_Through.DRL"]["g85_slot_count"], 1)
            self.assertEqual(
                report["bom_details"]["BOM_BoardA.xlsx"]["expanded_designator_count"], 3
            )
            self.assertEqual(
                report["cpl_details"]["PickPlace_BoardA.csv"]["rotation_distribution"],
                {"0.0": 1, "90.0": 1},
            )

    def test_spike_01_epcb2_piped_multidoc_and_tombstones(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj = base / "piped_proj"
            (proj / "pcb").mkdir(parents=True)
            (proj / "demo.eprj3").write_text(json.dumps({"format": "folder"}), encoding="utf-8")
            epcb_lines = [
                json.dumps({"type": "DOCHEAD", "ticket": 1, "id": "fp1"})
                + "||"
                + json.dumps({"docType": "FOOTPRINT", "uuid": "fp1"})
                + "|",
                json.dumps({"type": "CANVAS", "ticket": 2, "id": "c1"})
                + "||"
                + json.dumps({"unit": "mm"})
                + "|",
                json.dumps({"type": "PAD", "ticket": 3, "id": "p1"})
                + "||"
                + json.dumps({"num": "1", "centerX": -16.54, "centerY": 0})
                + "|",
                json.dumps({"type": "DOCHEAD", "ticket": 4, "id": "pcb1"})
                + "||"
                + json.dumps({"docType": "PCB", "uuid": "pcb1"})
                + "|",
                json.dumps({"type": "CANVAS", "ticket": 5, "id": "c2"})
                + "||"
                + json.dumps({"unit": "mil"})
                + "|",
                json.dumps({"type": "COMPONENT", "ticket": 6, "id": "u1"})
                + "||"
                + json.dumps({"layerId": 1, "x": 100, "y": -200, "angle": 0})
                + "|",
                json.dumps({"type": "VIA", "ticket": 7, "id": "v_dead"}) + "||{}|",
                json.dumps({"type": "LINE", "ticket": 8, "id": "l_dead"}) + "|||",
            ]
            (proj / "pcb" / "PCB1.epcb2").write_text("\n".join(epcb_lines), encoding="utf-8")

            sha_before = compute_path_sha256(proj)
            report = inspect_eprj3_project(proj, base / "spike_out")
            sha_after = compute_path_sha256(proj)

            self.assertEqual(sha_before, sha_after)
            epcb = report["epcb2_files"]["pcb/PCB1.epcb2"]
            self.assertEqual(epcb["parse_mode"], "epcb2_piped")
            self.assertEqual(epcb["record_count"], 6)
            self.assertEqual(epcb["tombstone_count"], 2)
            self.assertEqual(epcb["doc_type_counts"], {"FOOTPRINT": 1, "PCB": 1})
            self.assertEqual(epcb["canvas_units"], {"FOOTPRINT": ["mm"], "PCB": ["mil"]})
            self.assertNotIn("<unparsed_line>", epcb["record_types"])

    def test_spike_02_easyeda_v4_real_quirks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bom_xlsx = base / "BOM_Board1.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["", None, "Bill of Materials", "BOM_Board1"])
            ws.append([])
            ws.append([None, None, "Project Title：", "Demo"])
            ws.append([None, None, "Variant:", ""])
            ws.append([None, None, "Report Time：", "2026-12-09"])
            ws.append(["No.", "Quantity", "Comment", "Designator", "Footprint", "Supplier Part"])
            ws.append([1, 2, "100nF", "C1, C2", "C0402", "C1525"])
            ws.append([2, 1, "10k", "R1", "R0402", "C25744"])
            ws.append([None, None, None, None, None, None])
            wb.save(bom_xlsx)
            wb.close()

            inner_zip = base / "Gerber_PCB1.zip"
            with zipfile.ZipFile(inner_zip, "w") as zf:
                zf.writestr(
                    "Gerber_TopLayer.GTL",
                    "G04 Layer: TopLayer*\n%FSLAX45Y45*%\n%MOMM*%\n%ADD10C,0.2*%\nM02*\n",
                )
                zf.writestr(
                    "Gerber_InnerLayer1.G1",
                    "G04 Layer: InnerLayer1*\n%FSLAX45Y45*%\n%MOMM*%\nG36*\nX0Y0D02*\nG37*\nM02*\n",
                )
                zf.writestr(
                    "Drill_PTH_Through.DRL",
                    "M48\nMETRIC,LZ,0000.00000\nT01C0.30480\n%\nT01\n"
                    "X10.000Y-10.000\nX20.000Y-20.000G85X21.000Y-20.000\nM30\n",
                )
                zf.writestr(
                    "Drill_PTH_Through_Via.DRL",
                    "M48\nMETRIC,LZ,0000.00000\nT01C0.30480\n%\nT01\nX10.000Y-10.000\nM30\n",
                )
                zf.writestr(
                    "PCB下单必读.txt",
                    "如何进行PCB下单\n请查看：https://prodocs.lceda.cn/\n",
                )

            cpl_bytes = (
                'Designator\tFootprint\tMid X\tMid Y\tRef X\tRef Y\tPad X\tPad Y\tLayer\tRotation\tSMD\n'
                '"C1"\t"C0402"\t"10.0mm"\t"-10.0mm"\t"10.0mm"\t"-10.0mm"\t"10.0mm"\t"-9.5mm"\t"T"\t"270"\t"Yes"\n'
                '"R1"\t"R0402"\t"20.0mm"\t"-20.0mm"\t"20.0mm"\t"-20.0mm"\t"20.4mm"\t"-20.0mm"\t"T"\t"0"\t"Yes"\n'
            ).encode("utf-16")

            pkg_zip = base / "fab_clean.zip"
            with zipfile.ZipFile(pkg_zip, "w") as zf:
                zf.write(inner_zip, arcname="Gerber_PCB1.zip")
                zf.write(bom_xlsx, arcname="BOM_Board1.xlsx")
                zf.writestr("PickAndPlace_PCB1.csv", cpl_bytes)

            sha_zip_before = compute_path_sha256(pkg_zip)
            report = inspect_fab_package(pkg_zip, base / "out_zip")
            sha_zip_after = compute_path_sha256(pkg_zip)
            self.assertEqual(sha_zip_before, sha_zip_after)

            self.assertIn("Gerber_PCB1.zip/Gerber_TopLayer.GTL", report["gerber_details"])
            self.assertIn("Gerber_PCB1.zip/Gerber_InnerLayer1.G1", report["gerber_details"])
            self.assertNotIn("Gerber_PCB1.zip/PCB下单必读.txt", report["drill_details"])
            self.assertEqual(
                report["classified_files"].get("drill_pth_via"),
                ["Gerber_PCB1.zip/Drill_PTH_Through_Via.DRL"],
            )
            self.assertTrue(report["drill_summary"]["pth_via_is_subset_of_pth"])
            self.assertEqual(report["bom_details"]["BOM_Board1.xlsx"]["expanded_designator_count"], 3)
            cpl_info = report["cpl_details"]["PickAndPlace_PCB1.csv"]
            self.assertEqual(cpl_info["row_count"], 2)
            self.assertEqual(cpl_info["rotation_distribution"], {"270.0": 1, "0.0": 1})
            self.assertTrue(cpl_info["has_ref_and_pad_coords"])

            # Also test directory input containing a nested .zip without modifying the directory
            pkg_dir = base / "fab_dir"
            pkg_dir.mkdir()
            (pkg_dir / "Gerber_PCB1.zip").write_bytes(inner_zip.read_bytes())
            (pkg_dir / "PickAndPlace_PCB1.csv").write_bytes(cpl_bytes)
            sha_dir_before = compute_path_sha256(pkg_dir)
            dir_report = inspect_fab_package(pkg_dir, base / "out_dir")
            sha_dir_after = compute_path_sha256(pkg_dir)
            self.assertEqual(sha_dir_before, sha_dir_after)
            self.assertIn("Gerber_PCB1.zip/Gerber_TopLayer.GTL", dir_report["gerber_details"])

    def test_spike_03_connectivity_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = run_benchmark(Path(tmp), board_mm=30.0, coarse_um=25.0, fine_um=5.0)
            self.assertTrue(report["all_assertions_passed"], msg=json.dumps(report, indent=2))
            self.assertLess(report["tracemalloc_peak_mb"], 500.0)


if __name__ == "__main__":
    unittest.main()
