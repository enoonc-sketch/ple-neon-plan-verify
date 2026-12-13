"""Workspace package (Rev 4.0 §21.4 WP-03).

Splits workspace inspection (``inspector.py``) and path/backup policy
(``path_policy.py``) while re-exporting all legacy ``ple.workspace`` symbols so
existing imports and tests continue to work without modification.

The canonical ``WorkspaceInspector`` is the session-based inspector
(``taskbridge.Session``); the host-side pathlib inspector is exported
as ``LocalWorkspaceInspector``.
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
