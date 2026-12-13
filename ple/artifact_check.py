"""Thin re-export shim for the moved artifact check (Rev 3.0 section 5.1).

The implementation now lives in ``ple.quality.artifact_check``
(module M-08). This module only re-exports its names so existing
imports (``ple.artifact_check``, ``solve.py``, ``test_artifact_check.py``)
keep working unchanged.
"""

from .quality.artifact_check import (
    ArtifactFinalizer,
    CheckResult,
    build_final_message,
)

__all__ = ["ArtifactFinalizer", "CheckResult", "build_final_message"]
