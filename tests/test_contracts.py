"""Contract validation tests for Schema v1.0 schemas, golden fixtures, and invariants."""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import validate_contracts


class TestSchemaContracts(unittest.TestCase):
    def _write_temp_json(self, tmp_dir: str, name: str, payload: dict) -> Path:
        p = Path(tmp_dir) / name
        p.write_text(json.dumps(payload), encoding="utf-8")
        return p

    def test_builtin_schemas_and_golden_samples_pass(self) -> None:
        ok, messages = validate_contracts.validate_all_builtin()
        self.assertTrue(ok, msg="\n".join(messages))

    def test_rejects_bad_schema_version_and_rotation_360(self) -> None:
        base = validate_contracts.load_json(validate_contracts.GOLDEN_MAP["design_truth"])
        with tempfile.TemporaryDirectory() as tmp:
            bad_ver = copy.deepcopy(base)
            bad_ver["schema_version"] = "2.0"
            errs = validate_contracts.validate_instance(
                "design_truth", self._write_temp_json(tmp, "bad_ver.json", bad_ver)
            )
            self.assertTrue(errs)

            bad_rot = copy.deepcopy(base)
            bad_rot["components"][0]["rotation_deg"] = 360.0
            errs_rot = validate_contracts.validate_instance(
                "design_truth", self._write_temp_json(tmp, "bad_rot.json", bad_rot)
            )
            self.assertTrue(errs_rot)

    def test_rejects_arc_without_radius_and_dangling_net_ref(self) -> None:
        base = validate_contracts.load_json(validate_contracts.GOLDEN_MAP["design_truth"])
        with tempfile.TemporaryDirectory() as tmp:
            bad_arc = copy.deepcopy(base)
            bad_arc["outline_segments"][0].pop("radius_mm")
            errs_arc = validate_contracts.validate_instance(
                "design_truth", self._write_temp_json(tmp, "bad_arc.json", bad_arc)
            )
            self.assertTrue(errs_arc)

            bad_net = copy.deepcopy(base)
            bad_net["nets"][0]["pad_ids"].append("pad_nonexistent")
            errs_net = validate_contracts.validate_instance(
                "design_truth", self._write_temp_json(tmp, "bad_net.json", bad_net)
            )
            self.assertTrue(any("pad_nonexistent" in e for e in errs_net))

    def test_rejects_scale_cheat_marked_passed(self) -> None:
        base = validate_contracts.load_json(validate_contracts.GOLDEN_MAP["fab_package_index"])
        with tempfile.TemporaryDirectory() as tmp:
            bad_align = copy.deepcopy(base)
            bad_align["alignment"]["scale_factor"] = 1.01
            bad_align["alignment"]["passed"] = True
            errs = validate_contracts.validate_instance(
                "fab_package_index", self._write_temp_json(tmp, "bad_align.json", bad_align)
            )
            self.assertTrue(errs)

    def test_rejects_findings_count_mismatch(self) -> None:
        base = validate_contracts.load_json(validate_contracts.GOLDEN_MAP["verify_findings"])
        with tempfile.TemporaryDirectory() as tmp:
            bad_counts = copy.deepcopy(base)
            bad_counts["summary"]["counts_by_severity"]["fatal"] = 0
            errs = validate_contracts.validate_instance(
                "verify_findings", self._write_temp_json(tmp, "bad_counts.json", bad_counts)
            )
            self.assertTrue(errs)


if __name__ == "__main__":
    unittest.main()
