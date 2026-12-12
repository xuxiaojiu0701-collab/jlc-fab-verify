"""Regression tests for native EasyEDA Pro .evar variants and multi-board coverage."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify.exit_codes import EXIT_INPUT_ERROR
from jlc_fab_verify.runner import run_verification
from jlc_fab_verify.truth_extractor import UnknownVariantError, _parse_evar_dnp_sets, extract_design_truth

BOARD_A_PROJECT = ROOT_DIR / "examples" / "board_a_2layer" / "project"
BOARD_A_FAB_ZIP = ROOT_DIR / "examples" / "board_a_2layer" / "fab_clean.zip"
BOARD_C_PROJECT = ROOT_DIR / "examples" / "board_c_variant" / "project"
BOARD_C_FAB_ZIP = ROOT_DIR / "examples" / "board_c_variant" / "fab_default_clean.zip"


class TestNativeEvarAndMultiboard(unittest.TestCase):
    def test_board_c_native_evar_extracts_lite_dnp_designators(self) -> None:
        dnp_sets = _parse_evar_dnp_sets(BOARD_C_PROJECT)
        self.assertIn("lite", dnp_sets)
        self.assertEqual(dnp_sets["lite"], {"R1", "R2", "C1"})

        truth_lite = extract_design_truth(BOARD_C_PROJECT, variant="lite")
        status_lite = {c["designator"]: c["bom_status"] for c in truth_lite["components"]}
        for ref in ("R1", "R2", "C1"):
            self.assertEqual(status_lite.get(ref), "dnp")

        truth_default = extract_design_truth(BOARD_C_PROJECT, variant="default")
        status_default = {c["designator"]: c["bom_status"] for c in truth_default["components"]}
        for ref in ("R1", "R2", "C1"):
            self.assertEqual(status_default.get(ref), "in_bom")

    def test_board_c_default_clean_and_lite_mismatch_e2e(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            exit_def, _, _ = run_verification(
                project_path=BOARD_C_PROJECT,
                truth_path=None,
                package_path=BOARD_C_FAB_ZIP,
                out_dir=tmp_path / "out_default",
                variant="default",
                report_format="json",
                overlay_format="none",
            )
            self.assertEqual(exit_def, 0)
            rep_def = json.loads((tmp_path / "out_default" / "verify_findings.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_def["findings"], [])

            exit_lite, _, _ = run_verification(
                project_path=BOARD_C_PROJECT,
                truth_path=None,
                package_path=BOARD_C_FAB_ZIP,
                out_dir=tmp_path / "out_lite",
                variant="lite",
                report_format="json",
                overlay_format="none",
            )
            self.assertEqual(exit_lite, 1)
            rep_lite = json.loads((tmp_path / "out_lite" / "verify_findings.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_lite["summary"]["counts_by_severity"], {"fatal": 3, "error": 3, "warn": 0})
            found_refs = sorted({ref for f in rep_lite["findings"] for ref in f.get("designators", [])})
            self.assertEqual(found_refs, ["C1", "R1", "R2"])
            self.assertTrue(all(f["check_type"] == "bom_cpl" for f in rep_lite["findings"]))

    def test_board_a_2layer_e2e_catches_natural_net_open_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out_a"
            exit_code, _, _ = run_verification(
                project_path=BOARD_A_PROJECT,
                truth_path=None,
                package_path=BOARD_A_FAB_ZIP,
                out_dir=out_dir,
                report_format="json",
                overlay_format="none",
            )
            self.assertEqual(exit_code, 1)
            rep = json.loads((out_dir / "verify_findings.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["layer_count"], 2)
            self.assertEqual(rep["summary"]["counts_by_severity"], {"fatal": 2, "error": 0, "warn": 0})
            self.assertEqual([f["check_type"] for f in rep["findings"]], ["net_open", "net_open"])
            nets = sorted(n for f in rep["findings"] for n in f.get("net_names", []))
            self.assertEqual(nets, ["GND", "VCC"])
            # Board-A's Variant1 substitutes Device only and does not mark any DNP parts
            self.assertEqual(_parse_evar_dnp_sets(BOARD_A_PROJECT).get("Variant1", set()), set())

    def test_native_evar_stream_tombstones_override_and_nested_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            sch_dir = tmp_root / "sch" / "Schematic1"
            sch_dir.mkdir(parents=True, exist_ok=True)
            (sch_dir / "P1.esch2").write_text(
                "\n".join(
                    [
                        '{"type":"ATTR","id":"attr_1"}||{"key":"Designator","parentId":"id_r1","value":"R_OLD"}|',
                        '{"type":"ATTR","id":"attr_1"}|||',
                        '{"type":"ATTR","id":"attr_2"}||{"key":"Designator","parentId":"id_r1","value":"R1"}|',
                        '{"type":"ATTR","id":"attr_3"}||{"key":"Designator","parentId":"id_r2","value":"R2"}|',
                        '{"type":"ATTR","id":"attr_4"}||{"key":"Designator","parentId":"id_r3","value":"R3"}|',
                        '{"type":"ATTR","id":"attr_5"}||{"key":"Designator","parentId":"id_r4","value":"R4"}|',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (sch_dir / "Schematic1.evar").write_text(
                "\n".join(
                    [
                        '{"type":"DOCHEAD"}||{"docType":"VARIANT","uuid":"v1"}|',
                        '{"type":"META","id":"META"}||{"title":"eco","schematicId":"s1"}|',
                        '{"type":"DOCHEAD"}||{"docType":"COMPONENT_GROUP","uuid":"g_root"}|',
                        '{"type":"META","id":"META"}||{"title":"Root","belong":"v1","parent":""}|',
                        '{"type":"DOCHEAD"}||{"docType":"COMPONENT_GROUP","uuid":"g_sub"}|',
                        '{"type":"META","id":"META"}||{"title":"Sub","belong":"","parent":"g_root"}|',
                        '{"type":"DOCHEAD"}||{"docType":"COMPONENT_GROUP_DATA","uuid":"d1@g_sub"}|',
                        '{"type":"GROUP_DATA","id":"id_r1"}||{"Add into BOM":"no"}|',
                        '{"type":"GROUP_DATA","id":"id_r2"}||{"Add into BOM":"no"}|',
                        '{"type":"GROUP_DATA","id":"id_r2"}||{"Add into BOM":"yes"}|',
                        '{"type":"GROUP_DATA","id":"id_r3"}||{"Add into BOM":"no"}|',
                        '{"type":"GROUP_DATA","id":"id_r3"}|||',
                        '{"type":"GROUP_DATA","id":"id_r4"}||{"Convert to PCB":"no"}|',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            dnp_sets = _parse_evar_dnp_sets(tmp_root)
            self.assertEqual(dnp_sets.get("eco"), {"R1", "R4"})

    def test_unknown_variant_rejected_explicitly_while_empty_dnp_variant_allowed(self) -> None:
        # Board-A Variant1 substitutes Device only (0 DNP parts) -> must still succeed
        truth_v1 = extract_design_truth(BOARD_A_PROJECT, variant="Variant1")
        self.assertEqual(truth_v1["meta"]["variant"], "Variant1")

        # Typo 'Lite' vs 'lite' on Board-C must raise UnknownVariantError and return EXIT_INPUT_ERROR
        with self.assertRaises(UnknownVariantError) as cm:
            extract_design_truth(BOARD_C_PROJECT, variant="Lite")
        self.assertIn("Did you mean 'lite'", str(cm.exception))

        with tempfile.TemporaryDirectory() as tmp:
            err_lines: list[str] = []
            code, vf, _ = run_verification(
                project_path=BOARD_C_PROJECT,
                truth_path=None,
                package_path=BOARD_C_FAB_ZIP,
                out_dir=Path(tmp) / "bad_var",
                variant="nonexistent_var",
                report_format="json",
                overlay_format="none",
                error_sink=err_lines,
            )
            self.assertEqual(code, EXIT_INPUT_ERROR)
            self.assertIsNone(vf)
            self.assertTrue(any("nonexistent_var" in line for line in err_lines))


if __name__ == "__main__":
    unittest.main()
