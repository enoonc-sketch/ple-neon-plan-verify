"""Workspace path policy, pre-modification backup, and verified chunked I/O.

Implements Rev 4.0 §9 and §21.4 WP-03:
- Safe relative path normalization and path-traversal rejection.
- Protection of existing original workspace files against accidental overwrite.
- Output directory policy and missing-directory handling.
- Symlink escape detection and special-file (FIFO/device/socket) filtering.
- Pre-modification backup into ``_harness/backup/`` with SHA-256 verification,
  rollback/restore on corrupt write or validation failure, and optional ledger
  evidence recording.
- Chunked large-file writes (e.g., 10MB+) with post-write size and SHA-256
  read-back verification.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ple.engineering.ledger import record_backup_evidence

BACKUP_REL_DIR = "_harness/backup"
DEFAULT_CHUNK_BYTES = 1024 * 1024  # 1 MiB


class PathPolicyError(ValueError):
    """Base error for workspace path policy violations."""


class PathTraversalError(PathPolicyError):
    """Raised when a path attempts to escape the workspace root."""


class ProtectedFileError(PathPolicyError):
    """Raised when writing to a protected original file without planned backup."""


class MissingDirectoryError(PathPolicyError):
    """Raised when a required parent directory does not exist and auto-create is off."""


class SpecialFileError(PathPolicyError):
    """Raised when a special file (FIFO/device/socket) is treated as a regular document."""


class WriteVerificationError(RuntimeError):
    """Raised when post-write read-back size or SHA-256 verification fails."""


def normalize_rel(rel_path: str | Path) -> str:
    """Normalize a relative path to POSIX forward-slash form without leading ``./``."""
    raw = str(rel_path).strip().replace("\\", "/")
    if not raw or raw == ".":
        return ""
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        raise PathTraversalError(f"Absolute path is forbidden in workspace policy: {rel_path!r}")
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise PathTraversalError(f"Path traversal ('..') is forbidden: {rel_path!r}")
        parts.append(part)
    return "/".join(parts)


def is_special_mode(mode: int) -> bool:
    """Return True for FIFO, char/block devices, and Unix domain sockets."""
    return bool(
        stat.S_ISFIFO(mode)
        or stat.S_ISCHR(mode)
        or stat.S_ISBLK(mode)
        or stat.S_ISSOCK(mode)
    )


def is_special_file(path: Path) -> bool:
    """Return True if ``path`` (without following symlinks) is a special file."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return is_special_mode(st.st_mode)


def sha256_file(path: Path, chunk_size: int = DEFAULT_CHUNK_BYTES) -> tuple[str, int]:
    """Compute (sha256_hex, total_bytes) of a regular file in bounded chunks."""
    if is_special_file(path):
        raise SpecialFileError(f"Refusing to hash special file: {path}")
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            buf = fh.read(chunk_size)
            if not buf:
                break
            digest.update(buf)
            total += len(buf)
    return digest.hexdigest(), total


@dataclass(frozen=True)
class BackupRecord:
    """Metadata for a pre-modification backup stored under ``_harness/backup/``."""

    source_rel: str
    backup_rel: str
    backup_abs: Path
    sha256: str
    size_bytes: int
    created_at: str
    evidence_id: str | None = None


class PathPolicy:
    """Enforces workspace root confinement, original-file protection, and output dirs."""

    def __init__(
        self,
        root: str | Path,
        *,
        protected_originals: Iterable[str] = (),
        planned_modifications: Iterable[str] = (),
        output_dir: str = "output",
        allow_create_missing_dirs: bool = True,
    ) -> None:
        self.root = Path(root).resolve()
        self.protected_originals: set[str] = {normalize_rel(p) for p in protected_originals if p}
        self.planned_modifications: set[str] = {normalize_rel(p) for p in planned_modifications if p}
        self.output_dir = normalize_rel(output_dir) if output_dir else ""
        self.allow_create_missing_dirs = allow_create_missing_dirs

    def resolve_safe(self, rel_path: str | Path, *, check_symlink_escape: bool = True) -> Path:
        """Resolve ``rel_path`` safely inside ``self.root``."""
        norm = normalize_rel(rel_path)
        candidate = self.root / norm if norm else self.root

        if check_symlink_escape:
            resolved = candidate.resolve()
            try:
                resolved.relative_to(self.root)
            except ValueError as exc:
                raise PathTraversalError(
                    f"Resolved path {resolved} escapes workspace root {self.root}"
                ) from exc
            return resolved

        return candidate

    def is_protected_original(self, rel_path: str | Path) -> bool:
        norm = normalize_rel(rel_path)
        return norm in self.protected_originals

    def is_planned_modification(self, rel_path: str | Path) -> bool:
        norm = normalize_rel(rel_path)
        return norm in self.planned_modifications

    def assert_write_allowed(
        self,
        rel_path: str | Path,
        *,
        has_backup: bool = False,
        create_parents: bool | None = None,
    ) -> Path:
        """Validate whether writing to ``rel_path`` is permitted by policy."""
        norm = normalize_rel(rel_path)
        if not norm:
            raise PathPolicyError("Target write path must not be workspace root")

        target = self.resolve_safe(norm)

        if target.exists() and is_special_file(target):
            raise SpecialFileError(f"Refusing to write special file: {norm!r}")

        if norm in self.protected_originals:
            if norm not in self.planned_modifications:
                raise ProtectedFileError(
                    f"Refusing to overwrite protected original file {norm!r} "
                    f"(not listed in planned_modifications)"
                )
            if not has_backup:
                raise ProtectedFileError(
                    f"Planned modification of original {norm!r} requires a pre-edit backup first"
                )

        should_create = self.allow_create_missing_dirs if create_parents is None else create_parents
        parent = target.parent
        if not parent.exists():
            if should_create:
                parent.mkdir(parents=True, exist_ok=True)
            else:
                raise MissingDirectoryError(
                    f"Parent directory does not exist for {norm!r}: {parent}"
                )

        return target

    def resolve_output_path(
        self,
        filename: str | Path,
        *,
        create_parents: bool | None = None,
    ) -> Path:
        """Resolve an output deliverable path under the configured ``output_dir``."""
        norm_name = normalize_rel(filename)
        if not norm_name:
            raise PathPolicyError("Output filename must be non-empty")
        combined = f"{self.output_dir}/{norm_name}" if self.output_dir else norm_name
        return self.assert_write_allowed(combined, has_backup=False, create_parents=create_parents)


class BackupManager:
    """Manages pre-modification backups under ``<workspace>/_harness/backup/``."""

    def __init__(self, policy: PathPolicy, *, backup_rel_dir: str = BACKUP_REL_DIR) -> None:
        self.policy = policy
        self.backup_rel_dir = normalize_rel(backup_rel_dir)
        self._records: dict[str, list[BackupRecord]] = {}

    @property
    def backup_root(self) -> Path:
        return self.policy.resolve_safe(self.backup_rel_dir)

    def backup_original(
        self,
        rel_path: str | Path,
        *,
        ledger: dict[str, Any] | None = None,
    ) -> BackupRecord:
        """Hash and copy an original file to ``_harness/backup/`` before modification."""
        norm = normalize_rel(rel_path)
        src = self.policy.resolve_safe(norm)
        if not src.exists():
            raise FileNotFoundError(f"Cannot back up non-existent file: {norm!r}")
        if is_special_file(src):
            raise SpecialFileError(f"Cannot back up special file: {norm!r}")
        if not src.is_file():
            raise PathPolicyError(f"Backup target must be a regular file: {norm!r}")

        digest, size_bytes = sha256_file(src)
        seq = len(self._records.get(norm, [])) + 1
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        safe_leaf = norm.replace("/", "__")
        backup_rel = f"{self.backup_rel_dir}/{stamp}_v{seq:02d}__{safe_leaf}"
        backup_abs = self.policy.resolve_safe(backup_rel)
        backup_abs.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, backup_abs)

        # Verify backup integrity immediately.
        b_digest, b_size = sha256_file(backup_abs)
        if b_digest != digest or b_size != size_bytes:
            raise WriteVerificationError(
                f"Backup verification failed for {norm!r}: "
                f"src=({size_bytes}, {digest}) vs backup=({b_size}, {b_digest})"
            )

        evidence_id: str | None = None
        if ledger is not None:
            ev = record_backup_evidence(
                ledger,
                source_path=norm,
                backup_path=backup_rel,
                sha256=digest,
                size_bytes=size_bytes,
            )
            evidence_id = str(ev["evidence_id"])

        rec = BackupRecord(
            source_rel=norm,
            backup_rel=backup_rel,
            backup_abs=backup_abs,
            sha256=digest,
            size_bytes=size_bytes,
            created_at=datetime.now(UTC).isoformat(),
            evidence_id=evidence_id,
        )
        self._records.setdefault(norm, []).append(rec)
        return rec

    def has_backup(self, rel_path: str | Path) -> bool:
        norm = normalize_rel(rel_path)
        return bool(self._records.get(norm))

    def latest_backup(self, rel_path: str | Path) -> BackupRecord | None:
        norm = normalize_rel(rel_path)
        items = self._records.get(norm)
        return items[-1] if items else None

    def restore(self, rel_path: str | Path) -> BackupRecord:
        """Restore the latest backed-up copy of ``rel_path`` and verify SHA-256."""
        rec = self.latest_backup(rel_path)
        if rec is None:
            raise FileNotFoundError(f"No backup recorded for {rel_path!r}")
        if not rec.backup_abs.exists():
            raise FileNotFoundError(f"Backup artifact missing on disk: {rec.backup_abs}")

        dest = self.policy.resolve_safe(rec.source_rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(rec.backup_abs, dest)

        restored_sha, restored_size = sha256_file(dest)
        if restored_sha != rec.sha256 or restored_size != rec.size_bytes:
            raise WriteVerificationError(
                f"Restored file verification failed for {rec.source_rel!r}: "
                f"expected=({rec.size_bytes}, {rec.sha256}) "
                f"got=({restored_size}, {restored_sha})"
            )
        return rec

    def list_backups(self) -> list[BackupRecord]:
        out: list[BackupRecord] = []
        for items in self._records.values():
            out.extend(items)
        return out


def chunked_write_and_verify(
    path: Path,
    chunks: bytes | bytearray | Iterable[bytes],
    *,
    chunk_size: int = DEFAULT_CHUNK_BYTES,
) -> dict[str, Any]:
    """Write data in bounded chunks, flush, and verify size + SHA-256 by read-back."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be > 0")
    if path.exists() and is_special_file(path):
        raise SpecialFileError(f"Refusing chunked write to special file: {path}")

    path.parent.mkdir(parents=True, exist_ok=True)

    expected_hash = hashlib.sha256()
    expected_bytes = 0
    chunks_written = 0

    with path.open("wb") as fh:
        if isinstance(chunks, (bytes, bytearray)):
            view = memoryview(chunks)
            for offset in range(0, len(view), chunk_size):
                piece = view[offset : offset + chunk_size]
                fh.write(piece)
                expected_hash.update(piece)
                expected_bytes += len(piece)
                chunks_written += 1
        else:
            for raw_piece in chunks:
                if not raw_piece:
                    continue
                view = memoryview(raw_piece)
                for offset in range(0, len(view), chunk_size):
                    piece = view[offset : offset + chunk_size]
                    fh.write(piece)
                    expected_hash.update(piece)
                    expected_bytes += len(piece)
                    chunks_written += 1
        fh.flush()
        os.fsync(fh.fileno())

    actual_sha, actual_bytes = sha256_file(path, chunk_size=chunk_size)
    expected_sha = expected_hash.hexdigest()
    if actual_bytes != expected_bytes or actual_sha != expected_sha:
        raise WriteVerificationError(
            f"Post-write verification mismatch for {path}: "
            f"expected=({expected_bytes}, {expected_sha}) got=({actual_bytes}, {actual_sha})"
        )

    return {
        "path": str(path),
        "size_bytes": actual_bytes,
        "sha256": actual_sha,
        "chunks_written": chunks_written,
        "verified": True,
    }


def list_policy_summary(policy: PathPolicy, backups: Sequence[BackupRecord] = ()) -> Mapping[str, Any]:
    """Return a concise diagnostic snapshot of the active workspace policy."""
    return {
        "root": str(policy.root),
        "protected_originals": sorted(policy.protected_originals),
        "planned_modifications": sorted(policy.planned_modifications),
        "output_dir": policy.output_dir,
        "backup_count": len(backups),
    }
