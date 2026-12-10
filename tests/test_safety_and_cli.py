"""Safety invariant and CLI validation tests."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify.cli import main as cli_main
from jlc_fab_verify.exit_codes import (
    EXIT_INPUT_ERROR,
    EXIT_PARSE_OR_ALIGN_ERROR,
    EXIT_PASS,
)
from jlc_fab_verify.safety import (
    OutputPathConflictError,
    UnsafeArchiveError,
    assert_output_dir_isolated,
    compute_path_sha256,
    safe_extract_zip,
)


class TestSafetyAndCLI(unittest.TestCase):
    def test_compute_path_sha256_detects_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            f1 = root / "a.txt"
            f1.write_text("hello", encoding="utf-8")
            h1 = compute_path_sha256(root)
            h2 = compute_path_sha256(root)
            self.assertEqual(h1, h2)

            f1.write_text("hello!", encoding="utf-8")
            h3 = compute_path_sha256(root)
            self.assertNotEqual(h1, h3)

    def test_output_dir_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj = base / "proj"
            pkg = base / "pkg.zip"
            proj.mkdir()
            pkg.write_bytes(b"PK")

            assert_output_dir_isolated(base / "report_out", [proj, pkg])

            with self.assertRaises(OutputPathConflictError):
                assert_output_dir_isolated(proj / "sub_report", [proj, pkg])

            with self.assertRaises(OutputPathConflictError):
                assert_output_dir_isolated(proj, [proj, pkg])

    def test_safe_extract_zip_blocks_zip_slip_and_zip_bomb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            good_zip = base / "good.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("gerber/Top.GTL", "G04 OK*\n")
            extracted = safe_extract_zip(good_zip, base / "out_good")
            self.assertEqual(len(extracted), 1)
            self.assertTrue(extracted[0].is_file())

            slip_zip = base / "slip.zip"
            with zipfile.ZipFile(slip_zip, "w") as zf:
                zf.writestr("../evil.txt", "pwned")
            with self.assertRaises(UnsafeArchiveError):
                safe_extract_zip(slip_zip, base / "out_slip")

            bomb_zip = base / "bomb.zip"
            with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("big.txt", "A" * 4096)
            with self.assertRaises(UnsafeArchiveError):
                safe_extract_zip(bomb_zip, base / "out_bomb", max_total_bytes=1024)

    def test_cli_validation_and_exit_codes(self) -> None:
        with self.assertRaises(SystemExit) as cm:
            cli_main(["--version"])
        self.assertEqual(cm.exception.code, EXIT_PASS)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj = base / "board"
            proj.mkdir()
            (proj / "board.eprj3").write_text("{}", encoding="utf-8")
            legacy = base / "old.eprj"
            legacy.write_text("sqlite", encoding="utf-8")
            pkg = base / "fab"
            pkg.mkdir()

            code_legacy = cli_main(
                ["--project", str(legacy), "--package", str(pkg), "--out", str(base / "out1")]
            )
            self.assertEqual(code_legacy, EXIT_PARSE_OR_ALIGN_ERROR)

            code_conflict = cli_main(
                ["--project", str(proj), "--package", str(pkg), "--out", str(proj / "inside")]
            )
            self.assertEqual(code_conflict, EXIT_INPUT_ERROR)

            slip_zip = base / "cli_slip.zip"
            with zipfile.ZipFile(slip_zip, "w") as zf:
                zf.writestr("../evil_cli.txt", "pwned")
            code_slip = cli_main(
                [
                    "--project",
                    str(ROOT_DIR / "examples" / "board_b_4layer" / "project"),
                    "--package",
                    str(slip_zip),
                    "--out",
                    str(base / "out_slip_cli"),
                    "--report-format",
                    "json",
                    "--overlay-format",
                    "none",
                ]
            )
            self.assertEqual(code_slip, EXIT_INPUT_ERROR)
            self.assertFalse((base / "evil_cli.txt").exists())


if __name__ == "__main__":
    unittest.main()
