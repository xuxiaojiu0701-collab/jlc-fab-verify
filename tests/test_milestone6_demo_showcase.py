"""Milestone 6 tests: one-click demo showcase hub and contest compliance."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT_DIR / "scripts"
SRC_DIR = ROOT_DIR / "src"
for entry in (ROOT_DIR, SCRIPTS_DIR, SRC_DIR):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import run_demo_showcase  # noqa: E402
from jlc_fab_verify.exit_codes import (  # noqa: E402
    EXIT_DEFECT,
    EXIT_INPUT_ERROR,
    EXIT_PARSE_OR_ALIGN_ERROR,
    EXIT_PASS,
)

LOCAL_PATH_PATTERNS = (
    re.compile(r"file:///", re.IGNORECASE),
    re.compile(r"[fF]:[/\\]Gemini"),
    re.compile(r"[cC]:[/\\]Users[/\\]"),
)

MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")


class TestMilestone6DemoShowcase(unittest.TestCase):
    def test_run_demo_showcase_end_to_end_and_readonly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            demo_dir = Path(tmp) / "demo"
            manifest = run_demo_showcase.run_demo_showcase(demo_dir)

            self.assertTrue(manifest["all_passed"])
            self.assertTrue(manifest["all_inputs_unchanged"])
            self.assertEqual(len(manifest["scenarios"]), 5)
            self.assertEqual(len(manifest["sha256_integrity"]), 6)
            self.assertTrue(all(v["unchanged"] for v in manifest["sha256_integrity"].values()))

            by_id = {sc["scenario_id"]: sc for sc in manifest["scenarios"]}
            self.assertEqual(by_id["01_board_b_clean"]["exit_code"], EXIT_PASS)
            self.assertEqual(by_id["01_board_b_clean"]["finding_count"], 0)
            self.assertEqual(by_id["02_board_b_compound_defects"]["exit_code"], EXIT_DEFECT)
            self.assertGreaterEqual(by_id["02_board_b_compound_defects"]["finding_count"], 4)
            self.assertEqual(by_id["03_board_c_variant_lite_leak"]["exit_code"], EXIT_DEFECT)
            self.assertEqual(by_id["04_board_a_2layer_natural_open"]["exit_code"], EXIT_DEFECT)
            self.assertEqual(
                by_id["05_guardrails_anticheat_and_security"]["exit_code"],
                EXIT_PARSE_OR_ALIGN_ERROR,
            )

            sub_by_id = {
                sub["id"]: sub for sub in by_id["05_guardrails_anticheat_and_security"]["subchecks"]
            }
            self.assertEqual(sub_by_id["5a_scale_1pct"]["exit_code"], EXIT_PARSE_OR_ALIGN_ERROR)
            self.assertEqual(sub_by_id["5b_zip_slip"]["exit_code"], EXIT_INPUT_ERROR)
            self.assertEqual(sub_by_id["5c_output_path_conflict"]["exit_code"], EXIT_INPUT_ERROR)

            # Verify non-null alignment metrics on all 5 scenarios
            for clean_align_id in (
                "01_board_b_clean",
                "02_board_b_compound_defects",
                "03_board_c_variant_lite_leak",
                "04_board_a_2layer_natural_open",
            ):
                al = by_id[clean_align_id]["alignment"]
                self.assertIs(al["passed"], True, f"Expected alignment passed=True for {clean_align_id}")
                self.assertIsInstance(al["scale_factor"], (int, float))
                self.assertLess(abs(float(al["scale_factor"]) - 1.0), 0.001)
                self.assertIsInstance(al["max_residual_mm"], (int, float))
                self.assertLess(float(al["max_residual_mm"]), 0.01)

            al_guard = by_id["05_guardrails_anticheat_and_security"]["alignment"]
            self.assertIs(al_guard["passed"], False)
            self.assertIsInstance(al_guard["scale_factor"], (int, float))
            self.assertGreater(abs(float(al_guard["scale_factor"]) - 1.0), 0.005)

            # Verify real root_cause_codes from agent_report.json
            self.assertTrue(
                {
                    "COPPER_NET_SHORT",
                    "COPPER_NET_OPEN",
                    "MISSING_DRILL_HIT",
                    "CPL_ROTATION_MISMATCH",
                    "BOM_MISSING_COMPONENT",
                }.issubset(set(by_id["02_board_b_compound_defects"]["root_cause_codes"]))
            )
            self.assertTrue(
                {"DNP_VARIANT_LEAK_CPL", "DNP_VARIANT_LEAK_BOM"}.issubset(
                    set(by_id["03_board_c_variant_lite_leak"]["root_cause_codes"])
                )
            )
            self.assertIn(
                "COPPER_NET_OPEN",
                by_id["04_board_a_2layer_natural_open"]["root_cause_codes"],
            )
            self.assertIn(
                "ALIGNMENT_SCALE_MISMATCH",
                by_id["05_guardrails_anticheat_and_security"]["root_cause_codes"],
            )

            index_html = demo_dir / "index.html"
            manifest_json = demo_dir / "demo_manifest.json"
            summary_md = demo_dir / "DEMO_SUMMARY.md"
            locate_json = demo_dir / "02_board_b_compound_defects" / "eda_locate_preview.json"

            self.assertTrue(index_html.is_file())
            self.assertTrue(manifest_json.is_file())
            self.assertTrue(summary_md.is_file())
            self.assertTrue(locate_json.is_file())

            html_text = index_html.read_text(encoding="utf-8")
            manifest_text = manifest_json.read_text(encoding="utf-8")
            self.assertNotRegex(html_text, re.compile(r"<(?:script|link)\b[^>]+https?://", re.IGNORECASE))
            for pat in LOCAL_PATH_PATTERNS:
                self.assertIsNone(pat.search(html_text), f"Local path leak ({pat.pattern}) in index.html")
                self.assertIsNone(pat.search(manifest_text), f"Local path leak ({pat.pattern}) in demo_manifest.json")
            for sc in manifest["scenarios"]:
                rel = sc.get("report_html_rel")
                if rel:
                    self.assertTrue((demo_dir / rel).is_file(), f"Missing scenario report: {rel}")

            locate_payload = json.loads(locate_json.read_text(encoding="utf-8"))
            js_code = str(locate_payload.get("dry_run_locate_js") or "")
            self.assertIn("dmt_EditorControl", js_code)

    def test_readme_and_docs_contest_compliance(self) -> None:
        readme_path = ROOT_DIR / "README.md"
        readme_text = readme_path.read_text(encoding="utf-8")

        self.assertIn("#嘉立创EDA AI生态热身赛", readme_text)
        eval_report_path = ROOT_DIR / "docs" / "EVALUATION_REPORT.md"
        self.assertTrue(eval_report_path.is_file(), "docs/EVALUATION_REPORT.md must exist.")
        self.assertIn("docs/EVALUATION_REPORT.md", readme_text)

        files_to_scan = [readme_path] + sorted((ROOT_DIR / "docs").glob("*.md"))
        for md_file in files_to_scan:
            text = md_file.read_text(encoding="utf-8")
            for pat in LOCAL_PATH_PATTERNS:
                self.assertIsNone(
                    pat.search(text),
                    f"Local machine path leak ({pat.pattern}) found in {md_file.relative_to(ROOT_DIR)}",
                )

        # Verify all relative markdown links across README.md and docs/*.md resolve cleanly
        for md_file in files_to_scan:
            text = md_file.read_text(encoding="utf-8")
            in_fence = False
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("```"):
                    in_fence = not in_fence
                    continue
                if in_fence:
                    continue
                for match in MD_LINK_RE.finditer(line):
                    target = match.group(1)
                    if target.startswith(("http://", "https://", "mailto:", "#")):
                        continue
                    target_clean = target.split("#", 1)[0]
                    if not target_clean:
                        continue
                    resolved = (md_file.parent / target_clean).resolve()
                    self.assertTrue(
                        resolved.exists(),
                        f"Broken relative markdown link in {md_file.relative_to(ROOT_DIR)}: {target} -> {resolved}",
                    )


if __name__ == "__main__":
    unittest.main()
