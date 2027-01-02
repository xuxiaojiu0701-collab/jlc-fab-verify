"""Read-only safety invariants: SHA-256 verification, path isolation, and Zip Slip/Bomb protection."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import time
import zipfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any


class SafetyError(Exception):
    """Base exception for read-only and archive safety violations."""


class OutputPathConflictError(SafetyError):
    """Raised when --out overlaps with or resides inside an input directory."""


class UnsafeArchiveError(SafetyError):
    """Raised on Zip Slip path traversal, symlinks, or Zip Bomb limits."""


def compute_path_sha256(path: Path) -> str:
    """Compute a deterministic SHA-256 digest of a file or recursive directory."""
    resolved = path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Path does not exist for hashing: {resolved}")

    hasher = hashlib.sha256()
    if resolved.is_file():
        hasher.update(b"FILE:")
        _update_hash_from_file(hasher, resolved)
        return hasher.hexdigest()

    files = sorted(
        (p for p in resolved.rglob("*") if p.is_file()),
        key=lambda p: p.relative_to(resolved).as_posix(),
    )
    for file_path in files:
        rel_posix = file_path.relative_to(resolved).as_posix()
        hasher.update(b"ENTRY:")
        hasher.update(rel_posix.encode("utf-8"))
        hasher.update(b"\0")
        _update_hash_from_file(hasher, file_path)
        hasher.update(b"\n")
    return hasher.hexdigest()


def _update_hash_from_file(hasher: "hashlib._Hash", file_path: Path) -> None:
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            hasher.update(chunk)


def _effective_input_root(input_path: Path) -> Path | None:
    resolved = input_path.resolve()
    if resolved.is_dir():
        return resolved
    # An .eprj3 index file lives directly inside the project root directory.
    if resolved.suffix.lower() == ".eprj3":
        return resolved.parent
    # A standalone .epcb2 PCB document typically lives under <project_root>/pcb/.
    if resolved.suffix.lower() == ".epcb2":
        return resolved.parent.parent if resolved.parent.name.lower() == "pcb" else resolved.parent
    return None


def assert_output_dir_isolated(out_dir: Path, input_paths: Iterable[Path]) -> None:
    """Ensure out_dir is neither equal to nor inside any input root directory."""
    out_resolved = out_dir.resolve()
    for raw_input in input_paths:
        if raw_input is None:
            continue
        resolved_input = raw_input.resolve()
        if resolved_input.is_file() and out_resolved == resolved_input:
            raise OutputPathConflictError(
                f"Output directory '{out_resolved}' conflicts with input file '{resolved_input}'."
            )
        input_root = _effective_input_root(resolved_input)
        if input_root is None:
            continue
        try:
            out_resolved.relative_to(input_root)
        except ValueError:
            continue
        raise OutputPathConflictError(
            f"Output directory '{out_resolved}' cannot be equal to or inside "
            f"input directory '{input_root}'."
        )


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    unix_mode = (info.external_attr >> 16) & 0o170000
    return unix_mode == 0o120000


def safe_extract_zip(
    zip_path: Path,
    dest_dir: Path,
    *,
    max_total_bytes: int = 200 * 1024 * 1024,
    max_files: int = 2000,
) -> list[Path]:
    """Safely extract a zip archive while blocking Zip Slip, symlinks, and Zip Bombs."""
    dest_resolved = dest_dir.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    total_written = 0

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_files:
                raise UnsafeArchiveError(
                    f"Archive entry count {len(infos)} exceeds max_files={max_files}."
                )

            declared_total = sum(max(0, info.file_size) for info in infos)
            if declared_total > max_total_bytes:
                raise UnsafeArchiveError(
                    f"Archive declared uncompressed size {declared_total} bytes exceeds "
                    f"max_total_bytes={max_total_bytes}."
                )

            for info in infos:
                raw_name = info.filename
                if not raw_name:
                    continue
                normalized = raw_name.replace("\\", "/")
                if normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
                    raise UnsafeArchiveError(f"Absolute path blocked in archive: {raw_name!r}")
                if _is_zip_symlink(info):
                    raise UnsafeArchiveError(f"Symlink entry blocked in archive: {raw_name!r}")

                pure = PurePosixPath(posixpath.normpath(normalized))
                if ".." in pure.parts or ".." in Path(raw_name).parts:
                    raise UnsafeArchiveError(f"Path traversal blocked in archive: {raw_name!r}")

                target_path = (dest_resolved / Path(*pure.parts)).resolve()
                try:
                    target_path.relative_to(dest_resolved)
                except ValueError as exc:
                    raise UnsafeArchiveError(
                        f"Archive entry escapes destination directory: {raw_name!r}"
                    ) from exc

                if info.is_dir():
                    target_path.mkdir(parents=True, exist_ok=True)
                    continue

                target_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target_path.open("wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        total_written += len(chunk)
                        if total_written > max_total_bytes:
                            raise UnsafeArchiveError(
                                f"Actual uncompressed bytes exceeded max_total_bytes={max_total_bytes}."
                            )
                        dst.write(chunk)

                if os.path.islink(target_path):
                    target_path.unlink(missing_ok=True)
                    raise UnsafeArchiveError(f"Extracted symlink blocked: {raw_name!r}")

                extracted.append(target_path)
    except (zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise UnsafeArchiveError(
            f"Invalid or corrupted zip archive '{zip_path.name}': {exc}"
        ) from exc

    return extracted


EVIDENCE_MANIFEST_NAME = "evidence_manifest.json"


def _sha256_file_hex(file_path: Path) -> str:
    hasher = hashlib.sha256()
    _update_hash_from_file(hasher, file_path)
    return hasher.hexdigest()


def write_evidence_manifest(
    out_dir: Path,
    *,
    tool_version: str,
    verdict: str,
    variant: str = "default",
    project_sha256: str = "",
    package_sha256: str = "",
    extra_inputs: dict[str, str] | None = None,
) -> Path:
    """Write an unkeyed SHA-256 tamper-evident evidence_manifest.json covering all files in out_dir.

    Note: manifest_sha256 covers the entire manifest payload (metadata, inputs, and files list)
    to detect accidental corruption or partial tampering of report files or summary fields.
    """
    root = out_dir.resolve()
    entries: list[dict[str, Any]] = []
    for file_path in sorted(
        (
            p
            for p in root.rglob("*")
            if p.is_file() and p.relative_to(root).as_posix() != EVIDENCE_MANIFEST_NAME
        ),
        key=lambda p: p.relative_to(root).as_posix(),
    ):
        rel = file_path.relative_to(root).as_posix()
        entries.append(
            {
                "path": rel,
                "size_bytes": int(file_path.stat().st_size),
                "sha256": _sha256_file_hex(file_path),
            }
        )
    inputs_map: dict[str, str] = {
        "project_sha256": str(project_sha256 or ""),
        "package_sha256": str(package_sha256 or ""),
    }
    if extra_inputs:
        for k, v in extra_inputs.items():
            inputs_map[str(k)] = str(v or "")
    manifest_body: dict[str, Any] = {
        "schema_version": "1.0",
        "integrity_mode": "sha256_manifest",
        "tool_version": str(tool_version),
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "verdict": str(verdict).upper(),
        "variant": str(variant),
        "inputs": inputs_map,
        "file_count": len(entries),
        "files": entries,
    }
    canonical_body = json.dumps(manifest_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest_digest = hashlib.sha256(canonical_body).hexdigest()
    manifest: dict[str, Any] = dict(manifest_body)
    manifest["manifest_sha256"] = manifest_digest
    manifest_path = root / EVIDENCE_MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def verify_evidence_pack(pack_dir: Path) -> dict[str, Any]:
    """Independently verify integrity of a report directory against its evidence_manifest.json."""
    root = pack_dir.resolve()
    manifest_path = root / EVIDENCE_MANIFEST_NAME
    if not root.is_dir() or not manifest_path.is_file():
        return {
            "ok": False,
            "code": "MANIFEST_MISSING",
            "pack_dir": str(root),
            "error": f"Evidence manifest '{EVIDENCE_MANIFEST_NAME}' not found in '{root}'.",
        }
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "ok": False,
            "code": "MANIFEST_CORRUPT",
            "pack_dir": str(root),
            "error": f"Failed to parse '{EVIDENCE_MANIFEST_NAME}': {exc}",
        }
    if not isinstance(manifest, dict):
        return {
            "ok": False,
            "code": "MANIFEST_INVALID",
            "pack_dir": str(root),
            "error": "Evidence manifest root must be a JSON object.",
        }
    raw_files = manifest.get("files")
    if not isinstance(raw_files, list):
        return {
            "ok": False,
            "code": "MANIFEST_INVALID",
            "pack_dir": str(root),
            "error": "Manifest missing valid 'files' list.",
        }
    raw_file_count = manifest.get("file_count")
    if raw_file_count is not None and (type(raw_file_count) is not int or raw_file_count != len(raw_files)):
        return {
            "ok": False,
            "code": "MANIFEST_INVALID",
            "pack_dir": str(root),
            "error": "Manifest 'file_count' does not match 'files' length.",
        }

    body_without_digest = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    canonical_body = json.dumps(body_without_digest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    expected_digest = hashlib.sha256(canonical_body).hexdigest()
    recorded_digest = str(manifest.get("manifest_sha256") or "")
    manifest_digest_ok = bool(recorded_digest and recorded_digest == expected_digest)

    missing: list[str] = []
    mismatched: list[dict[str, Any]] = []
    listed_paths: set[str] = set()
    verified_count = 0

    for item in raw_files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"].strip():
            return {
                "ok": False,
                "code": "MANIFEST_INVALID",
                "pack_dir": str(root),
                "error": "Invalid entry inside manifest 'files'.",
            }
        raw_sz = item.get("size_bytes")
        if type(raw_sz) is not int or raw_sz < 0:
            return {
                "ok": False,
                "code": "MANIFEST_INVALID",
                "pack_dir": str(root),
                "error": f"Invalid size_bytes for manifest entry '{item.get('path')}'.",
            }
        raw_rel = item["path"]
        rel = raw_rel.replace("\\", "/")
        pure = PurePosixPath(rel)
        if (
            rel.startswith("/")
            or (len(rel) >= 2 and rel[1] == ":")
            or ".." in pure.parts
            or "." in pure.parts
            or rel == EVIDENCE_MANIFEST_NAME
            or rel != pure.as_posix()
        ):
            mismatched.append({"path": raw_rel, "reason": "invalid_path"})
            continue
        if rel in listed_paths:
            mismatched.append({"path": rel, "reason": "duplicate_entry"})
            continue
        listed_paths.add(rel)
        target = (root / Path(*pure.parts)).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            mismatched.append({"path": rel, "reason": "path_escape"})
            continue
        if not target.is_file():
            missing.append(rel)
            continue
        actual_sha = _sha256_file_hex(target)
        actual_sz = int(target.stat().st_size)
        if actual_sha != str(item.get("sha256") or "") or actual_sz != raw_sz:
            mismatched.append(
                {
                    "path": rel,
                    "expected_sha256": str(item.get("sha256") or ""),
                    "actual_sha256": actual_sha,
                    "expected_size": raw_sz,
                    "actual_size": actual_sz,
                }
            )
        else:
            verified_count += 1

    actual_files = {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and p.relative_to(root).as_posix() != EVIDENCE_MANIFEST_NAME
    }
    unexpected = sorted(actual_files - listed_paths)
    ok = manifest_digest_ok and not missing and not mismatched and not unexpected
    return {
        "ok": ok,
        "code": "VERIFIED" if ok else "TAMPERED_OR_INCOMPLETE",
        "pack_dir": str(root),
        "integrity_mode": str(manifest.get("integrity_mode") or "sha256_manifest"),
        "tool_version": str(manifest.get("tool_version") or ""),
        "verdict": str(manifest.get("verdict") or ""),
        "variant": str(manifest.get("variant") or ""),
        "manifest_digest_ok": manifest_digest_ok,
        "verified_files": verified_count,
        "expected_files": len(raw_files),
        "missing": missing,
        "mismatched": mismatched,
        "unexpected": unexpected,
        "inputs": manifest.get("inputs") or {},
    }
