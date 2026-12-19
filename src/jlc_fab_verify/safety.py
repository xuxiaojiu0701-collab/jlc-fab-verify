"""Read-only safety invariants: SHA-256 verification, path isolation, and Zip Slip/Bomb protection."""

from __future__ import annotations

import hashlib
import os
import posixpath
import zipfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath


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
