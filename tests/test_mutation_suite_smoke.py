"""Unit and end-to-end smoke tests for tests/mutation_suite.py (G6)."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import unittest
from pathlib import Path

import openpyxl

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
TESTS_DIR = ROOT_DIR / "tests"
for entry in (ROOT_DIR, SRC_DIR, TESTS_DIR):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import mutation_suite as ms  # noqa: E402
from jlc_fab_verify.runner import get_peak_working_set_mb  # noqa: E402
from jlc_fab_verify.safety import compute_path_sha256  # noqa: E402

BOARD_B_DIR = ROOT_DIR / "examples" / "board_b_4layer"

SAMPLE_EXCELLON = """\
;TYPE=PLATED
M48
METRIC,LZ,0000.0000
T01C0.30000
T02C1.10000
%
G05
G90
T01
X10.00000Y20.00000
X15.00000Y20.00000
T02
X30.00000Y40.00000G85X30.00000Y41.00000
M30
"""

SAMPLE_NPTH = """\
;TYPE=NON_PLATED
M48
METRIC,LZ,0000.0000
T01C0.70000
%
G05
G90
T01
X5.00000Y6.00000
M30
"""

SAMPLE_GERBER = """\
G04 Layer: TopLayer*
%FSLAX45Y45*%
%MOMM*%
%ADD10C,0.254*%
%ADD11R,1.0X1.0*%
D11*
G01X1000000Y2000000D03*
G01X3000000Y2000000D03*
G36*
G01X5000000Y1000000D02*
G01X5200000Y1000000D01*
G01X5200000Y1200000D01*
G01X5000000Y1200000D01*
G01X5000000Y1000000D01*
G37*
G01X6000000D03*
M02*
"""


class TestMutationSuiteSmoke(unittest.TestCase):
    def test_peak_working_set_helper(self) -> None:
        mb = get_peak_working_set_mb()
        self.assertGreater(mb, 0.0)
        self.assertLess(mb, 4096.0)

        env = os.environ.copy()
        existing_pp = env.get("PYTHONPATH")
        env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "from jlc_fab_verify.runner import get_peak_working_set_mb; print(get_peak_working_set_mb())",
            ],
            cwd=str(ROOT_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        fresh_mb = float(proc.stdout.strip())
        self.assertGreater(fresh_mb, 0.0)
        self.assertLess(fresh_mb, 500.0)

    def test_excellon_mutators_roundtrip_and_errors(self) -> None:
        deleted, cnt = ms.mutate_excellon_delete_hole(SAMPLE_EXCELLON, 30.0, 40.5, tol_mm=0.05)
        self.assertEqual(cnt, 1)
        self.assertNotIn("G85", deleted)
        self.assertIn("X10.00000Y20.00000", deleted)

        no_hit, cnt0 = ms.mutate_excellon_delete_hole(SAMPLE_EXCELLON, 99.0, 99.0, tol_mm=0.05)
        self.assertEqual(cnt0, 0)
        self.assertEqual(no_hit, SAMPLE_EXCELLON)

        enlarged, ecnt = ms.mutate_excellon_enlarge_hole(SAMPLE_EXCELLON, 10.0, 20.0, 0.25, tol_mm=0.05)
        self.assertEqual(ecnt, 1)
        self.assertIn("T03C0.55000", enlarged)
        self.assertIn("T03\nX10.00000Y20.00000\nT01", enlarged)

        new_npth, new_pth = ms.mutate_excellon_move_npth_to_pth(SAMPLE_NPTH, SAMPLE_EXCELLON, 5.0, 6.0)
        self.assertNotIn("X5.00000Y6.00000", new_npth)
        self.assertIn("T03C0.70000", new_pth)
        self.assertIn("X5.00000Y6.00000", new_pth)
        with self.assertRaises(ValueError):
            ms.mutate_excellon_move_npth_to_pth(SAMPLE_NPTH, SAMPLE_EXCELLON, 99.0, 99.0)

    def test_gerber_mutators_and_errors(self) -> None:
        cut = ms.mutate_gerber_clear_cutout(SAMPLE_GERBER, 10.0, 20.0, 1.5)
        self.assertIn("%ADD12C,1.50000*%", cut)
        self.assertIn("%LPC*%", cut)
        self.assertIn("D12*", cut)
        self.assertIn("G01X1000000Y2000000D03*", cut)
        self.assertIn("%LPD*%", cut)

        bridge = ms.mutate_gerber_add_bridge(SAMPLE_GERBER, 10.0, 20.0, 10.5, 20.0, 0.20)
        self.assertIn("%ADD12C,0.20000*%", bridge)
        self.assertIn("G01X1050000Y2000000D01*", bridge)

        # Delete D03* flash at (30, 20)
        del_flash = ms.mutate_gerber_delete_flash_or_region(SAMPLE_GERBER, 30.0, 20.0, tol_mm=0.05)
        self.assertNotIn("X3000000Y2000000D03*", del_flash)

        # Delete G36..G37 region centered at (51, 11) and verify following modal D03* keeps Y1200000
        del_reg = ms.mutate_gerber_delete_flash_or_region(SAMPLE_GERBER, 51.0, 11.0, tol_mm=0.05)
        self.assertNotIn("G36*", del_reg)
        self.assertNotIn("G37*", del_reg)
        self.assertIn("X6000000Y1000000D03*", del_reg)

        with self.assertRaises(ValueError):
            ms.mutate_gerber_delete_flash_or_region(SAMPLE_GERBER, 99.0, 99.0, tol_mm=0.05)

        scaled = ms.mutate_gerber_scale_outline(
            "%FSLAX45Y45*%\n%MOMM*%\nG02X1000000Y0I500000J0D01*\nM02*\n",
            1.01,
        )
        self.assertIn("G02X1010000Y0I505000J0D01*", scaled)

        for candidate in (cut, bridge, del_flash, del_reg):
            ok, note = ms.validate_gerber_with_pygerber(candidate)
            if ok:
                self.assertIsNone(note)
            else:
                self.assertEqual(note, "pygerber_not_installed")

    def test_cpl_and_bom_mutators_and_errors(self) -> None:
        cpl_raw = (
            'Designator\tMid X\tMid Y\tLayer\tRotation\n'
            '"U1"\t"10mm"\t"20mm"\t"T"\t"270"\n'
        ).encode("utf-16")
        mut_cpl = ms.mutate_cpl_rotate_component(cpl_raw, "U1", 90.0).decode("utf-16")
        self.assertIn('"0"', mut_cpl)
        with self.assertRaises(ValueError):
            ms.mutate_cpl_rotate_component(cpl_raw, "MISSING", 90.0)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Project", "Demo"])
        ws.append(["No.", "Quantity", "Designator", "Supplier Part"])
        ws.append([1, 2, "R1, R2", "C12345"])
        ws.append([2, 1, "C14", "C67890"])
        buf = io.BytesIO()
        wb.save(buf)
        bom_bytes = buf.getvalue()

        bom_minus_r1 = ms.mutate_bom_xlsx_remove_designator(bom_bytes, "R1")
        wb1 = openpyxl.load_workbook(io.BytesIO(bom_minus_r1))
        ws1 = wb1.active
        self.assertEqual(ws1.cell(3, 2).value, 1)
        self.assertEqual(ws1.cell(3, 3).value, "R2")

        bom_minus_c14 = ms.mutate_bom_xlsx_remove_designator(bom_bytes, "C14")
        wb2 = openpyxl.load_workbook(io.BytesIO(bom_minus_c14))
        self.assertEqual(wb2.active.max_row, 3)

        with self.assertRaises(ValueError):
            ms.mutate_bom_xlsx_remove_designator(bom_bytes, "NONEXISTENT")

    def test_evaluate_mutation_summary_gates(self) -> None:
        def _res(idx: int, cls: str, *, recalled: bool = True, fp: int = 0, core: bool = True) -> ms.MutationCaseResult:
            return ms.MutationCaseResult(
                case_id=f"M{idx:02d}",
                defect_class=cls,
                description="test",
                is_core_fatal=core,
                exit_code=1 if recalled else 0,
                expected_exit_code=1,
                recalled=recalled,
                primary_hits=1 if recalled else 0,
                causal_hits=0,
                unexpected_fp_count=fp,
                unexpected_fps=["fp"] * fp,
                contract_valid=True,
                runtime_ms=100.0,
                pygerber_checked_files=1,
                findings_total=1,
            )

        clean_ok = {
            "case_id": "N00",
            "passed": True,
            "exit_code": 0,
            "findings_count": 0,
            "runtime_ms": 100.0,
            "peak_memory_mb": 120.0,
            "contracts_valid": True,
        }
        all_ok = [_res(i, ms.DEFECT_CLASSES[i % len(ms.DEFECT_CLASSES)]) for i in range(24)]
        guards_ok = [_res(90 + i, "structural_guard", core=False) for i in range(3)]

        passed_summary = ms.evaluate_mutation_summary(
            board_name="demo",
            clean_baseline=clean_ok,
            case_results=all_ok,
            guard_results=guards_ok,
            project_unchanged=True,
            package_unchanged=True,
            peak_working_set_mb=180.0,
            total_suite_wall_ms=3000.0,
            pygerber_available=True,
        )
        self.assertTrue(passed_summary["passed"])

        # Core fatal miss -> core_fatal_recall_100 fails
        bad_core = list(all_ok)
        bad_core[0] = _res(0, "drill_delete", recalled=False, core=True)
        fail_core = ms.evaluate_mutation_summary(
            board_name="demo",
            clean_baseline=clean_ok,
            case_results=bad_core,
            guard_results=guards_ok,
            project_unchanged=True,
            package_unchanged=True,
            peak_working_set_mb=180.0,
            total_suite_wall_ms=3000.0,
            pygerber_available=True,
        )
        self.assertFalse(fail_core["passed"])
        self.assertFalse(fail_core["gates"]["core_fatal_recall_100"])

        # Memory >= 500 MB -> peak_memory_lt_500mb fails
        fail_mem = ms.evaluate_mutation_summary(
            board_name="demo",
            clean_baseline=clean_ok,
            case_results=all_ok,
            guard_results=guards_ok,
            project_unchanged=True,
            package_unchanged=True,
            peak_working_set_mb=512.0,
            total_suite_wall_ms=3000.0,
            pygerber_available=True,
        )
        self.assertFalse(fail_mem["passed"])
        self.assertFalse(fail_mem["gates"]["peak_memory_lt_500mb"])

        # Unexpected FP -> zero_unexpected_fp fails
        bad_fp = list(all_ok)
        bad_fp[1] = _res(1, "drill_enlarge", fp=1)
        fail_fp = ms.evaluate_mutation_summary(
            board_name="demo",
            clean_baseline=clean_ok,
            case_results=bad_fp,
            guard_results=guards_ok,
            project_unchanged=True,
            package_unchanged=True,
            peak_working_set_mb=180.0,
            total_suite_wall_ms=3000.0,
            pygerber_available=True,
        )
        self.assertFalse(fail_fp["passed"])
        self.assertFalse(fail_fp["gates"]["zero_unexpected_fp"])

    def test_end_to_end_smoke_two_cases(self) -> None:
        proj_before = compute_path_sha256(BOARD_B_DIR / "project")
        pkg_before = compute_path_sha256(BOARD_B_DIR / "fab_clean.zip")

        cases, _ = ms._make_board_b_cases(BOARD_B_DIR)
        by_id = {c.case_id: c for c in cases}

        for cid in ("M07_copper_open_boot0", "M23_dnp_in_cpl_r1"):
            res = ms.run_single_mutation_case(BOARD_B_DIR, by_id[cid], pygerber_mode="auto")
            self.assertTrue(res.recalled, f"{cid} failed recall: {res}")
            self.assertEqual(res.unexpected_fp_count, 0, f"{cid} had unexpected FPs: {res.unexpected_fps}")
            self.assertTrue(res.contract_valid, f"{cid} produced invalid verify_findings.json")

        self.assertEqual(proj_before, compute_path_sha256(BOARD_B_DIR / "project"))
        self.assertEqual(pkg_before, compute_path_sha256(BOARD_B_DIR / "fab_clean.zip"))


if __name__ == "__main__":
    unittest.main()
