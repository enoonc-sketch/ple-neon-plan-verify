"""Thin re-export shim for ``ple.workspace`` (kept for backwards compatibility).

Note: When both ``ple/workspace/`` package and ``ple/workspace.py`` coexist,
Python resolves ``import ple.workspace`` via ``ple/workspace/__init__.py``.
Both modules export the exact same public and legacy symbols. This file is
kept so the old single-module layout still documents the same surface; it
is not loaded while the package exists.
"""

from __future__ import annotations

from ple.workspace.inspector import (
    MAX_HASH_BYTES,
    TOO_LARGE,
    LocalWorkspaceInspector,
    LocalWorkspaceSnapshot,
    WorkspaceEntry,
    WorkspaceInspector,
    WorkspaceSnapshot,
    _normalize_rel,
    _truncate,
    kind_of,
)
from ple.workspace.path_policy import (
    BACKUP_REL_DIR,
    BackupManager,
    BackupRecord,
    MissingDirectoryError,
    PathPolicy,
    PathPolicyError,
    PathTraversalError,
    ProtectedFileError,
    SpecialFileError,
    WriteVerificationError,
    chunked_write_and_verify,
    is_special_file,
    is_special_mode,
    normalize_rel,
    sha256_file,
)

__all__ = [
    "BACKUP_REL_DIR",
    "BackupManager",
    "BackupRecord",
    "LocalWorkspaceInspector",
    "LocalWorkspaceSnapshot",
    "MAX_HASH_BYTES",
    "MissingDirectoryError",
    "PathPolicy",
    "PathPolicyError",
    "PathTraversalError",
    "ProtectedFileError",
    "SpecialFileError",
    "TOO_LARGE",
    "WorkspaceEntry",
    "WorkspaceInspector",
    "WorkspaceSnapshot",
    "WriteVerificationError",
    "_normalize_rel",
    "_truncate",
    "chunked_write_and_verify",
    "is_special_file",
    "is_special_mode",
    "kind_of",
    "normalize_rel",
    "sha256_file",
]
