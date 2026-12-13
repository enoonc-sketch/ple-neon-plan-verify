"""P2-D4 tests for ple/workspace package split, path policy, backup, and edge cases.

Covers:
- Re-export compatibility (ple.workspace, ple.workspace.inspector, ple.workspace.path_policy).
- Relative path resolution, path traversal rejection, absolute path rejection.
- Original file write protection & output directory policy & missing dir handling.
- Pre-modification backup into _harness/backup/ with SHA-256 + ledger evidence
  + restore on corrupt write or validation failure.
- Edge cases: large directory pagination (250+ files), permission-denied
  entries, symlinks (internal & escaping), special files (FIFO excluded as
  normal document by default), and 10MB chunked write + read-back size/SHA-256.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

import pytest

import ple.workspace as ws_pkg
from ple.engineering import ledger as ledger_mod
from ple.workspace.inspector import (
    LocalWorkspaceInspector,
    WorkspaceInspector,
    _normalize_rel,
    _truncate,
    kind_of,
)
from ple.workspace.path_policy import (
    BACKUP_REL_DIR,
    BackupManager,
    MissingDirectoryError,
    PathPolicy,
    PathTraversalError,
    ProtectedFileError,
    SpecialFileError,
    chunked_write_and_verify,
    sha256_file,
)


def test_workspace_reexports_preserve_legacy_symbols() -> None:
    # Canonical session-based inspector keeps its name (live harness +
    # baseline tests depend on it); the D4 pathlib inspector is exported
    # as LocalWorkspaceInspector (P2-D4 local-verification adaptation:
    # the D4 draft overwrote the canonical class with the pathlib one).
    assert ws_pkg.WorkspaceInspector is WorkspaceInspector
    assert ws_pkg.LocalWorkspaceInspector is LocalWorkspaceInspector
    assert ws_pkg.kind_of is kind_of
    assert ws_pkg._normalize_rel is _normalize_rel
    assert ws_pkg._truncate is _truncate
    assert _normalize_rel("./inputs\\sub/a.csv") == "inputs/sub/a.csv"
    assert _truncate("abcdefghij", 7) == "abcd..."
    # The package (not the .py shim) wins the import: the session-based
    # inspector still takes a taskbridge.Session, not a directory path.
    import inspect

    params = list(inspect.signature(WorkspaceInspector.__init__).parameters)
    assert params == ["self", "session"]
    local_params = list(inspect.signature(LocalWorkspaceInspector.__init__).parameters)
    assert local_params[1] == "root"


def test_path_policy_rejects_traversal_and_absolute_paths(tmp_path: Path) -> None:
    policy = PathPolicy(tmp_path)
    with pytest.raises(PathTraversalError):
        policy.resolve_safe("../outside.txt")
    with pytest.raises(PathTraversalError):
        policy.resolve_safe("sub/../../escape.txt")
    with pytest.raises(PathTraversalError):
        policy.resolve_safe("/etc/passwd")


def test_path_policy_protects_originals_and_handles_missing_dirs(tmp_path: Path) -> None:
    orig = tmp_path / "inputs" / "spec.pdf"
    orig.parent.mkdir(parents=True)
    orig.write_bytes(b"original-pdf")

    policy = PathPolicy(
        tmp_path,
        protected_originals=["inputs/spec.pdf"],
        output_dir="deliverables",
        allow_create_missing_dirs=False,
    )
    with pytest.raises(ProtectedFileError):
        policy.assert_write_allowed("inputs/spec.pdf")

    with pytest.raises(MissingDirectoryError):
        policy.resolve_output_path("report.md")

    # Allowing parent creation succeeds.
    out_path = policy.resolve_output_path("report.md", create_parents=True)
    assert out_path == tmp_path / "deliverables" / "report.md"
    assert out_path.parent.is_dir()


def test_planned_modification_requires_backup_and_records_ledger_evidence(tmp_path: Path) -> None:
    target = tmp_path / "inputs" / "schedule.csv"
    target.parent.mkdir(parents=True)
    original_bytes = b"id,value\n1,100\n"
    target.write_bytes(original_bytes)

    inspector = LocalWorkspaceInspector(tmp_path, planned_modifications=["inputs/schedule.csv"])
    inspector.snapshot()

    # Before backup, guard_write still blocks overwrite.
    with pytest.raises(ProtectedFileError):
        inspector.guard_write("inputs/schedule.csv")

    led = ledger_mod.empty_ledger()
    rec = inspector.prepare_modification("inputs/schedule.csv", ledger=led)
    assert rec.backup_rel.startswith(f"{BACKUP_REL_DIR}/")
    assert rec.backup_abs.exists()
    assert rec.sha256 == hashlib.sha256(original_bytes).hexdigest()
    assert rec.evidence_id is not None
    assert len(led["evidence"]) == 1
    assert led["evidence"][0]["grade"] == "E2"
    assert ledger_mod.validate_ledger(led) == []

    # After backup, guard_write permits planned modification.
    allowed_path = inspector.guard_write("inputs/schedule.csv")
    assert allowed_path == target.resolve()


def test_backup_restore_recovers_original_after_corrupt_write(tmp_path: Path) -> None:
    target = tmp_path / "model.json"
    original_bytes = b'{"status": "clean", "load_kw": 250}'
    target.write_bytes(original_bytes)

    policy = PathPolicy(
        tmp_path,
        protected_originals=["model.json"],
        planned_modifications=["model.json"],
    )
    bm = BackupManager(policy)
    rec = bm.backup_original("model.json")

    # Simulate corrupt/failed write.
    target.write_bytes(b"{corrupt-json")
    assert target.read_bytes() != original_bytes

    restored = bm.restore("model.json")
    assert restored.sha256 == rec.sha256
    assert target.read_bytes() == original_bytes


def test_large_directory_pagination(tmp_path: Path) -> None:
    bulk_dir = tmp_path / "bulk"
    bulk_dir.mkdir()
    total = 260
    for i in range(total):
        (bulk_dir / f"doc_{i:04d}.txt").write_text(f"item-{i}", encoding="utf-8")

    inspector = LocalWorkspaceInspector(tmp_path)
    p1 = inspector.inspect(page=1, page_size=50)
    assert p1["total_entries"] == total
    assert p1["total_pages"] == 6
    assert p1["has_more"] is True
    assert len(p1["items"]) == 50

    p6 = inspector.inspect(page=6, page_size=50)
    assert p6["has_more"] is False
    assert len(p6["items"]) == 10


def test_permission_denied_directory_handled_gracefully(tmp_path: Path) -> None:
    locked_dir = tmp_path / "restricted"
    locked_dir.mkdir()
    (locked_dir / "secret.txt").write_text("hidden", encoding="utf-8")
    (tmp_path / "public.txt").write_text("visible", encoding="utf-8")

    locked_dir.chmod(0o000)
    try:
        if os.geteuid() == 0:
            pytest.skip("Running as root bypasses chmod 000")
        inspector = LocalWorkspaceInspector(tmp_path)
        snap = inspector.snapshot()
        assert "restricted" in snap.permission_errors
        rels = {e.rel_path for e in snap.entries}
        assert "public.txt" in rels
        restricted_entry = next(e for e in snap.entries if e.rel_path == "restricted")
        assert restricted_entry.permission_denied is True
    finally:
        locked_dir.chmod(0o755)


def test_symlinks_internal_and_escaping_root(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("external", encoding="utf-8")

    inside = ws_root / "real.txt"
    inside.write_text("internal", encoding="utf-8")
    (ws_root / "link_in.txt").symlink_to(inside)
    (ws_root / "link_out.txt").symlink_to(outside)

    inspector = LocalWorkspaceInspector(ws_root)
    snap = inspector.snapshot()
    assert "link_in.txt" in snap.symlinks
    assert "link_out.txt" in snap.symlinks

    by_rel = {e.rel_path: e for e in snap.entries}
    assert by_rel["link_in.txt"].symlink_escapes_root is False
    assert by_rel["link_out.txt"].symlink_escapes_root is True

    # Policy must reject resolving an escaping symlink for read/write.
    with pytest.raises(PathTraversalError):
        inspector.policy.resolve_safe("link_out.txt")


def test_special_file_fifo_skipped_by_default_and_blocked_for_write(tmp_path: Path) -> None:
    fifo_path = tmp_path / "pipe.fifo"
    os.mkfifo(fifo_path)
    assert stat.S_ISFIFO(os.lstat(fifo_path).st_mode)
    (tmp_path / "normal.md").write_text("# Doc", encoding="utf-8")

    inspector = LocalWorkspaceInspector(tmp_path)
    snap = inspector.snapshot()
    assert "pipe.fifo" in snap.skipped_special_files
    assert all(e.rel_path != "pipe.fifo" for e in snap.entries)
    assert kind_of(fifo_path) == "special"

    with pytest.raises(SpecialFileError):
        inspector.policy.assert_write_allowed("pipe.fifo")


def test_ten_megabyte_chunked_write_and_sha256_readback(tmp_path: Path) -> None:
    target = tmp_path / "output" / "large_10mb.bin"
    one_mb = os.urandom(1024 * 1024)
    chunks = [one_mb for _ in range(10)]
    expected_size = 10 * 1024 * 1024

    expected_hash = hashlib.sha256()
    for c in chunks:
        expected_hash.update(c)

    result = chunked_write_and_verify(target, chunks, chunk_size=512 * 1024)
    assert result["verified"] is True
    assert result["size_bytes"] == expected_size
    assert result["sha256"] == expected_hash.hexdigest()
    assert result["chunks_written"] == 20

    readback_sha, readback_size = sha256_file(target)
    assert readback_size == expected_size
    assert readback_sha == expected_hash.hexdigest()


def test_unplanned_original_cannot_prepare_modification(tmp_path: Path) -> None:
    f = tmp_path / "locked.csv"
    f.write_text("a,b\n1,2\n", encoding="utf-8")
    inspector = LocalWorkspaceInspector(tmp_path, planned_modifications=[])
    with pytest.raises(ProtectedFileError):
        inspector.prepare_modification("locked.csv")
