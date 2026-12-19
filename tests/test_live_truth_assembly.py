"""Regression tests for live truth assembly, 0-pad guard, and beginner Chinese explanations."""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify.agent_report import _REMEDIATION_TEMPLATES  # noqa: E402
from jlc_fab_verify.eda_bridge import (  # noqa: E402
    _assemble_live_truth_project,
    _split_stream_docs,
    create_bridge_server,
)
from jlc_fab_verify.exit_codes import EXIT_PASS  # noqa: E402
from jlc_fab_verify.explain_zh import CHECK_NAME_ZH, ROOT_CAUSE_ZH  # noqa: E402
from jlc_fab_verify.runner import run_verification  # noqa: E402
from jlc_fab_verify.safety import compute_path_sha256  # noqa: E402
from jlc_fab_verify.truth_extractor import extract_design_truth  # noqa: E402

BOARD_B_DIR = ROOT_DIR / "examples" / "board_b_4layer"
BOARD_B_EPCB2 = BOARD_B_DIR / "project" / "pcb" / "PCB1.epcb2"
BOARD_B_FAB = BOARD_B_DIR / "fab_clean.zip"


def _section_text(sec: dict) -> str:
    return "\n".join([sec["head_line"], *sec["lines"]]) + "\n"


def _load_board_b_sections() -> tuple[str, list[dict], list[dict]]:
    text = BOARD_B_EPCB2.read_text(encoding="utf-8")
    secs = [s for s in _split_stream_docs(text) if s.get("doc_type") is not None]
    pcb_secs = [s for s in secs if s["doc_type"] == "PCB"]
    fp_secs = [s for s in secs if s["doc_type"] == "FOOTPRINT"]
    lib_secs = [s for s in secs if s["doc_type"] != "PCB"]
    pcb_only_text = "\n".join(_section_text(s).strip() for s in pcb_secs) + "\n"
    return pcb_only_text, fp_secs, lib_secs


class LiveTruthAssemblyAndExplainZhTests(unittest.TestCase):
    """Tests for multi-source live truth merging, 0-pad guard, and Chinese findings UX."""

    def test_live_truth_assembly_variants_and_zero_pad_guard(self) -> None:
        sha_before = compute_path_sha256(BOARD_B_DIR)
        pcb_only_text, fp_secs, lib_secs = _load_board_b_sections()
        self.assertGreater(len(fp_secs), 0)

        # Case 1: PCB-only + footprint_sources WITHOUT DOCHEAD lines -> 721 pads & clean PASS
        fp_sources_no_dochead = [
            {
                "footprintUuid": sec["uuid"],
                "documentSource": "\n".join(sec["lines"]),
            }
            for sec in fp_secs
        ]
        with tempfile.TemporaryDirectory() as tmp1:
            live_root1 = Path(tmp1) / "root1"
            live_root1.mkdir()
            truth_path1, diag1 = _assemble_live_truth_project(
                live_root1,
                epcb2_source=pcb_only_text,
                footprint_sources=fp_sources_no_dochead,
                project_zip_bytes=None,
            )
            self.assertEqual(diag1["mode"], "merged")
            self.assertEqual(diag1["missing_footprints"], 0)
            truth1 = extract_design_truth(truth_path1, variant="default")
            self.assertEqual(len(truth1["components"]), 294)
            self.assertEqual(len(truth1["pads"]), 721)

            rc1, vf1, _ = run_verification(
                project_path=truth_path1,
                truth_path=None,
                package_path=BOARD_B_FAB,
                out_dir=Path(tmp1) / "out1",
                variant="default",
                overlay_format="none",
            )
            self.assertEqual(rc1, EXIT_PASS)
            self.assertEqual(vf1["summary"]["status"], "pass")
            self.assertEqual(vf1["findings"], [])
            self.assertFalse(
                any(
                    "truth_incomplete_footprints" in str(dc.get("fallback_applied") or "")
                    for dc in vf1["summary"]["degraded_checks"]
                )
            )

        # Case 2: DOCHEAD kept with deliberately wrong uuid, overridden by footprintUuid -> 721 pads
        fp_sources_wrong_uuid = []
        for idx, sec in enumerate(fp_secs):
            head_str, rest = sec["head_line"].split("||", 1)
            body_obj = json.loads(rest[:-1] if rest.endswith("|") else rest)
            body_obj["uuid"] = f"wrong_uuid_{idx}"
            wrong_head = f"{head_str}||{json.dumps(body_obj, separators=(',', ':'))}|"
            fp_sources_wrong_uuid.append(
                {
                    "footprintUuid": sec["uuid"],
                    "documentSource": "\n".join([wrong_head, *sec["lines"]]),
                }
            )
        with tempfile.TemporaryDirectory() as tmp2:
            live_root2 = Path(tmp2) / "root2"
            live_root2.mkdir()
            truth_path2, diag2 = _assemble_live_truth_project(
                live_root2,
                epcb2_source=pcb_only_text,
                footprint_sources=fp_sources_wrong_uuid,
                project_zip_bytes=None,
            )
            self.assertEqual(diag2["missing_footprints"], 0)
            truth2 = extract_design_truth(truth_path2, variant="default")
            self.assertEqual(len(truth2["pads"]), 721)

        # Case 3: Non-standard project zip (FOOTPRINT/a.efoo + PCB/b.epcb, no .eprj3, no epcb2_source) -> 721 pads, mode=merged
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("FOOTPRINT/a.efoo", "\n".join(_section_text(s).strip() for s in lib_secs) + "\n")
            zf.writestr("PCB/b.epcb", pcb_only_text)
        zip_bytes = buf.getvalue()
        with tempfile.TemporaryDirectory() as tmp3:
            live_root3 = Path(tmp3) / "root3"
            live_root3.mkdir()
            truth_path3, diag3 = _assemble_live_truth_project(
                live_root3,
                epcb2_source=None,
                footprint_sources=None,
                project_zip_bytes=zip_bytes,
            )
            self.assertEqual(diag3["mode"], "merged")
            self.assertEqual(diag3["missing_footprints"], 0)
            truth3 = extract_design_truth(truth_path3, variant="default")
            self.assertEqual(len(truth3["pads"]), 721)

        # Case 4: PCB-only with zero footprint sources -> PASS, 0 EXTRA_DRILL_HIT, 4 degraded_checks, missing_footprints > 0
        with tempfile.TemporaryDirectory() as tmp4:
            live_root4 = Path(tmp4) / "root4"
            live_root4.mkdir()
            truth_path4, diag4 = _assemble_live_truth_project(
                live_root4,
                epcb2_source=pcb_only_text,
                footprint_sources=None,
                project_zip_bytes=None,
            )
            self.assertGreater(diag4["missing_footprints"], 0)
            rc4, vf4, _ = run_verification(
                project_path=truth_path4,
                truth_path=None,
                package_path=BOARD_B_FAB,
                out_dir=Path(tmp4) / "out4",
                variant="default",
                overlay_format="none",
            )
            self.assertEqual(rc4, EXIT_PASS)
            self.assertEqual(vf4["summary"]["status"], "pass")
            self.assertEqual(vf4["findings"], [])
            degraded_names = {dc["check_name"] for dc in vf4["summary"]["degraded_checks"]}
            self.assertTrue({"drill", "pad_mask", "stencil", "connectivity"} <= degraded_names)
            for dc in vf4["summary"]["degraded_checks"]:
                if dc["check_name"] in {"drill", "pad_mask", "stencil", "connectivity"}:
                    self.assertIn("truth_incomplete_footprints", dc["fallback_applied"])

        self.assertEqual(sha_before, compute_path_sha256(BOARD_B_DIR))

    def test_http_verify_live_with_footprint_sources_and_zh_explain_completeness(self) -> None:
        # Case 6: Explainability dictionary completeness check
        self.assertTrue(set(_REMEDIATION_TEMPLATES) <= set(ROOT_CAUSE_ZH))
        self.assertIn("UNKNOWN", ROOT_CAUSE_ZH)
        for code, entry in ROOT_CAUSE_ZH.items():
            title = str(entry.get("title") or "").strip()
            what = str(entry.get("what") or "").strip()
            impact = str(entry.get("impact") or "").strip()
            fix = entry.get("fix") or []
            self.assertTrue(title, f"{code} empty title")
            self.assertLessEqual(len(title), 16, f"{code} title exceeds 16 chars: {title}")
            self.assertTrue(what, f"{code} empty what")
            self.assertTrue(impact, f"{code} empty impact")
            self.assertGreaterEqual(len(fix), 2, f"{code} needs at least 2 fix steps")
        for key in ("alignment", "outline_layers", "drill", "pad_mask", "stencil", "cpl", "bom_cpl", "connectivity"):
            self.assertIn(key, CHECK_NAME_ZH)

        # Case 5: HTTP POST /verify-live with footprint_sources -> 200 pass & live_truth_diagnostics
        pcb_only_text, fp_secs, _ = _load_board_b_sections()
        fp_sources = [
            {"footprintUuid": sec["uuid"], "documentSource": _section_text(sec)}
            for sec in fp_secs
        ]
        with zipfile.ZipFile(BOARD_B_FAB, "r") as zf:
            names = zf.namelist()
            gname = next(n for n in names if n.lower().endswith(".zip"))
            bname = next(n for n in names if "bom" in n.lower() and n.lower().endswith((".xlsx", ".csv")))
            cname = next(n for n in names if ("cpl" in n.lower() or "pickandplace" in n.lower()) and n.lower().endswith((".csv", ".xlsx")))
            gerber_b64 = base64.b64encode(zf.read(gname)).decode("ascii")
            bom_b64 = base64.b64encode(zf.read(bname)).decode("ascii")
            cpl_bytes = zf.read(cname)
            cpl_b64 = base64.b64encode(cpl_bytes).decode("ascii")

        srv = create_bridge_server(host="127.0.0.1", port=0)
        br_url = f"http://127.0.0.1:{srv.server_port}"
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            clean_body = json.dumps(
                {
                    "variant": "default",
                    "overlay_format": "none",
                    "epcb2_source": pcb_only_text,
                    "footprint_sources": fp_sources,
                    "gerber_zip_b64": gerber_b64,
                    "bom_filename": "BOM_live",
                    "bom_b64": bom_b64,
                    "cpl_filename": "PickAndPlace_live",
                    "cpl_b64": cpl_b64,
                }
            ).encode("utf-8")
            req_clean = urllib.request.Request(
                f"{br_url}/verify-live",
                data=clean_body,
                headers={"Content-Type": "application/json", "X-JLC-Fab-Verify": "1"},
                method="POST",
            )
            with urllib.request.urlopen(req_clean, timeout=30.0) as resp:
                self.assertEqual(int(resp.status), 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data["ok"])
                rep = data["report"]
                self.assertEqual(rep["status"], "pass")
                self.assertEqual(rep["findings"], [])
                self.assertIn("live_truth_diagnostics", rep)
                self.assertEqual(rep["live_truth_diagnostics"]["missing_footprints"], 0)
                self.assertEqual(rep["live_truth_diagnostics"]["mode"], "merged")
                self.assertIn("zh_summary", rep)

            # Defect POST /verify-live (empty CPL yields CPL_MISSING_COMPONENT findings) -> verify zh_* fields
            cpl_header_only = cpl_bytes.decode("utf-8", errors="replace").splitlines()[0] + "\n"
            defect_body = json.dumps(
                {
                    "variant": "default",
                    "overlay_format": "none",
                    "epcb2_source": pcb_only_text,
                    "footprint_sources": fp_sources,
                    "gerber_zip_b64": gerber_b64,
                    "bom_filename": "BOM_live",
                    "bom_b64": bom_b64,
                    "cpl_filename": "PickAndPlace_live",
                    "cpl_b64": base64.b64encode(cpl_header_only.encode("utf-8")).decode("ascii"),
                }
            ).encode("utf-8")
            req_def = urllib.request.Request(
                f"{br_url}/verify-live",
                data=defect_body,
                headers={"Content-Type": "application/json", "X-JLC-Fab-Verify": "1"},
                method="POST",
            )
            with urllib.request.urlopen(req_def, timeout=30.0) as resp2:
                self.assertEqual(int(resp2.status), 200)
                data2 = json.loads(resp2.read().decode("utf-8"))
                rep2 = data2["report"]
                self.assertEqual(rep2["status"], "fail")
                self.assertGreater(len(rep2["findings"]), 0)
                first_f = rep2["findings"][0]
                for key in ("zh_title", "zh_what", "zh_impact", "zh_fix_steps", "zh_severity"):
                    self.assertTrue(first_f.get(key), f"Missing {key} in live finding")
                self.assertIn("发现", rep2["zh_summary"])
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)

    def test_safe_extract_zip_wraps_bad_zip_and_verify_live_corrupt_zip(self) -> None:
        import urllib.error

        from jlc_fab_verify.safety import UnsafeArchiveError, safe_extract_zip

        with tempfile.TemporaryDirectory() as tmp:
            bad_zip = Path(tmp) / "corrupt.zip"
            bad_zip.write_bytes(b"not-a-zip-archive")
            with self.assertRaises(UnsafeArchiveError):
                safe_extract_zip(bad_zip, Path(tmp) / "out")

        pcb_only_text, fp_secs, _ = _load_board_b_sections()
        fp_sources = [
            {"footprintUuid": sec["uuid"], "documentSource": _section_text(sec)}
            for sec in fp_secs
        ]
        with zipfile.ZipFile(BOARD_B_FAB, "r") as zf:
            names = zf.namelist()
            gname = next(n for n in names if n.lower().endswith(".zip"))
            bname = next(n for n in names if "bom" in n.lower() and n.lower().endswith((".xlsx", ".csv")))
            cname = next(n for n in names if ("cpl" in n.lower() or "pickandplace" in n.lower()) and n.lower().endswith((".csv", ".xlsx")))
            gerber_b64 = base64.b64encode(zf.read(gname)).decode("ascii")
            bom_b64 = base64.b64encode(zf.read(bname)).decode("ascii")
            cpl_b64 = base64.b64encode(zf.read(cname)).decode("ascii")
        corrupt_b64 = base64.b64encode(b"definitely-not-a-zip").decode("ascii")

        srv = create_bridge_server(host="127.0.0.1", port=0)
        br_url = f"http://127.0.0.1:{srv.server_port}"
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            # 1. Corrupt project_zip_b64 with NO epcb2_source -> clean JSON 400 (not dropped conn / raw 500)
            req_bad = urllib.request.Request(
                f"{br_url}/verify-live",
                data=json.dumps(
                    {
                        "variant": "default",
                        "overlay_format": "none",
                        "project_zip_b64": corrupt_b64,
                        "gerber_zip_b64": gerber_b64,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-JLC-Fab-Verify": "1"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cm_bad:
                urllib.request.urlopen(req_bad, timeout=15.0)
            self.assertEqual(cm_bad.exception.code, 400)
            err_body = json.loads(cm_bad.exception.read().decode("utf-8"))
            self.assertFalse(err_body["ok"])
            self.assertTrue(err_body["error"])

            # 2. Corrupt project_zip_b64 WITH valid epcb2_source + footprint_sources -> gracefully ignored & 200 pass
            req_ok = urllib.request.Request(
                f"{br_url}/verify-live",
                data=json.dumps(
                    {
                        "variant": "default",
                        "overlay_format": "none",
                        "project_zip_b64": corrupt_b64,
                        "epcb2_source": pcb_only_text,
                        "footprint_sources": fp_sources,
                        "gerber_zip_b64": gerber_b64,
                        "bom_filename": "BOM_live",
                        "bom_b64": bom_b64,
                        "cpl_filename": "PickAndPlace_live",
                        "cpl_b64": cpl_b64,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-JLC-Fab-Verify": "1"},
                method="POST",
            )
            with urllib.request.urlopen(req_ok, timeout=30.0) as resp:
                self.assertEqual(int(resp.status), 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertEqual(data["report"]["status"], "pass")
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)

    def test_live_epcb2_not_discarded_by_complete_zip(self) -> None:
        full_epcb2_bytes = BOARD_B_EPCB2.read_bytes()
        pcb_only_text, _fp_secs, _lib_secs = _load_board_b_sections()
        # Mutate the live PCB section (add a marker ATTR) while zip holds the unmodified complete .epcb2
        marker_line = '{"type":"ATTR","id":"live_marker_attr","ticket":999999}||{"parentId":"live_test","key":"LiveMarker","value":"YES"}|'
        live_epcb2 = pcb_only_text + marker_line + "\n"

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("project.json", json.dumps({"name": "board_b_zip"}))
            zf.writestr("pcb/PCB1.epcb2", full_epcb2_bytes)
        zip_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            live_root = Path(tmp) / "live_root"
            live_root.mkdir()
            assembled, diag = _assemble_live_truth_project(
                live_root,
                epcb2_source=live_epcb2,
                footprint_sources=None,
                project_zip_bytes=zip_bytes,
            )
            self.assertEqual(diag["mode"], "merged")
            self.assertEqual(diag["missing_footprints"], 0)
            merged_epcb2 = (assembled / "pcb" / "PCB1.epcb2").read_text(encoding="utf-8")
            self.assertIn("live_marker_attr", merged_epcb2)


if __name__ == "__main__":
    unittest.main()
