"""RunManifest, structured run metrics, and 10-category failure taxonomy.

Strictly metadata-only: manifests store hashes, counts, paths, timestamps, and
enums — never raw task instructions or hidden task file contents.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

__all__ = [
    "FailureCategory",
    "classify_failure",
    "RunMetrics",
    "RunManifest",
    "build_manifest",
]

_FORBIDDEN_KW_NAMES: frozenset[str] = frozenset(
    {
        "task_text",
        "task_prompt",
        "instruction",
        "instructions",
        "prompt",
        "prompt_text",
        "raw_task",
        "hidden_task_content",
        "task_content",
        "file_content",
        "messages",
    }
)

_ALLOWED_MANIFEST_KW: frozenset[str] = frozenset(
    {
        "harness_git_sha",
        "official_ple_git_sha",
        "dataset_commit",
        "model_api",
        "model_name",
        "prompt_version",
        "dependency_lock_hash",
        "task_session_hash",
        "started_at",
        "finished_at",
    }
)

_MAX_METADATA_STR_LEN = 256


class FailureCategory(StrEnum):
    """Canonical 10-category failure taxonomy for PLE runs."""

    TASK_PARSE = "TASK_PARSE"
    WORKSPACE = "WORKSPACE"
    TOOL_SELECT = "TOOL_SELECT"
    TOOL_EXEC = "TOOL_EXEC"
    ENGINEERING_DATA = "ENGINEERING_DATA"
    CALCULATION = "CALCULATION"
    VISION_READ = "VISION_READ"
    DELIVERABLE = "DELIVERABLE"
    TIME_RESOURCE = "TIME_RESOURCE"
    RULES_COMPLIANCE = "RULES_COMPLIANCE"


_KEYWORD_RULES: tuple[tuple[FailureCategory, tuple[str, ...]], ...] = (
    (
        FailureCategory.RULES_COMPLIANCE,
        (
            "policy",
            "compliance",
            "forbidden",
            "guard",
            "disallowed",
            "exaggerat",
            "untrusted",
            "injection",
            "rules_compliance",
            "majority_vote",
            "model_vote",
            "规范违规",
            "合规",
        ),
    ),
    (
        FailureCategory.TIME_RESOURCE,
        (
            "timeout",
            "timed out",
            "budget",
            "cancelled",
            "canceled",
            "wrap_up",
            "wrap-up",
            "memory",
            "oom",
            "rate limit",
            "429",
            "context_full",
            "context overflow",
            "超时",
            "预算",
        ),
    ),
    (
        FailureCategory.VISION_READ,
        (
            "vision",
            "image",
            "pillow",
            "pil",
            "ocr",
            "drawing",
            "roi",
            "crop",
            "png",
            "jpeg",
            "视觉",
            "识图",
        ),
    ),
    (
        FailureCategory.CALCULATION,
        (
            "calc",
            "replay",
            "tolerance",
            "mismatch",
            "nan",
            "inf",
            "unit",
            "dimension",
            "solver",
            "arbitrat",
            "formula",
            "计算",
            "容差",
            "量纲",
        ),
    ),
    (
        FailureCategory.DELIVERABLE,
        (
            "deliverable",
            "artifact",
            "docx",
            "xlsx",
            "pdf",
            "dxf",
            "ifc",
            "dwg",
            "missing section",
            "uncached",
            "finalizer",
            "交付",
        ),
    ),
    (
        FailureCategory.ENGINEERING_DATA,
        (
            "ledger",
            "parameter",
            "code clause",
            "standard",
            "table",
            "datasheet",
            "reference",
            "evidence",
            "台账",
            "规范条文",
        ),
    ),
    (
        FailureCategory.TOOL_SELECT,
        (
            "no tool named",
            "unknown tool",
            "wrong tool",
            "tool_select",
            "not allowed tool",
            "工具选择",
        ),
    ),
    (
        FailureCategory.TOOL_EXEC,
        (
            "exit code",
            "subprocess",
            "mcp",
            "tool_call",
            "bash",
            "exec",
            "stderr",
            "tool_exec",
            "工具执行",
        ),
    ),
    (
        FailureCategory.WORKSPACE,
        (
            "workspace",
            "workdir",
            "file not found",
            "permission",
            "enoent",
            "symlink",
            "outside workdir",
            "directory",
            "工作区",
        ),
    ),
    (
        FailureCategory.TASK_PARSE,
        (
            "parse",
            "requirement",
            "plan",
            "cycle",
            "dag",
            "unmapped",
            "ambiguous",
            "解析",
            "需求",
        ),
    ),
)

_STAGE_FALLBACK: dict[str, FailureCategory] = {
    "received": FailureCategory.TASK_PARSE,
    "discover": FailureCategory.WORKSPACE,
    "parse": FailureCategory.TASK_PARSE,
    "plan": FailureCategory.TASK_PARSE,
    "execute": FailureCategory.TOOL_EXEC,
    "work": FailureCategory.TOOL_EXEC,
    "calc": FailureCategory.CALCULATION,
    "replay": FailureCategory.CALCULATION,
    "vision": FailureCategory.VISION_READ,
    "verify": FailureCategory.DELIVERABLE,
    "repair": FailureCategory.TOOL_EXEC,
    "finalize": FailureCategory.DELIVERABLE,
    "budget": FailureCategory.TIME_RESOURCE,
    "cancelled": FailureCategory.TIME_RESOURCE,
}


def classify_failure(
    *,
    stage: str = "",
    error: str = "",
    detail: str = "",
) -> FailureCategory:
    """Classify a failure into one of the 10 canonical FailureCategory values."""
    blob = f"{error} {detail}".lower()
    for category, keywords in _KEYWORD_RULES:
        if any(kw in blob for kw in keywords):
            return category

    stage_key = stage.strip().lower()
    if stage_key in _STAGE_FALLBACK:
        return _STAGE_FALLBACK[stage_key]
    for prefix, category in _STAGE_FALLBACK.items():
        if prefix and prefix in stage_key:
            return category

    return FailureCategory.TOOL_EXEC


@dataclass
class RunMetrics:
    """Six-category run metrics (startup, model, tool/MCP, deliverable, quality, score)."""

    startup_s: float = 0.0
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_tokens: int = 0
    tool_calls: int = 0
    mcp_calls: int = 0
    deliverable_files: int = 0
    deliverable_bytes: int = 0
    critic_findings: int = 0
    arbitration_pairs: int = 0
    local_score: float | None = None
    retries: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "startup_s": self.startup_s,
            "model_calls": self.model_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_tokens": self.cache_tokens,
            "tool_calls": self.tool_calls,
            "mcp_calls": self.mcp_calls,
            "deliverable_files": self.deliverable_files,
            "deliverable_bytes": self.deliverable_bytes,
            "critic_findings": self.critic_findings,
            "arbitration_pairs": self.arbitration_pairs,
            "local_score": self.local_score,
            "retries": self.retries,
        }


@dataclass
class RunManifest:
    """Metadata-only manifest for a single PLE run."""

    run_id: str
    harness_git_sha: str = ""
    official_ple_git_sha: str = ""
    dataset_commit: str = ""
    model_api: str = ""
    model_name: str = ""
    prompt_version: str = ""
    dependency_lock_hash: str = ""
    task_session_hash: str = ""
    started_at: str = ""
    finished_at: str = ""
    outcome: str = ""
    metrics: RunMetrics = field(default_factory=RunMetrics)
    deliverable_hashes: dict[str, str] = field(default_factory=dict)
    failure_categories: tuple[FailureCategory, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "harness_git_sha": self.harness_git_sha,
            "official_ple_git_sha": self.official_ple_git_sha,
            "dataset_commit": self.dataset_commit,
            "model_api": self.model_api,
            "model_name": self.model_name,
            "prompt_version": self.prompt_version,
            "dependency_lock_hash": self.dependency_lock_hash,
            "task_session_hash": self.task_session_hash,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "outcome": self.outcome,
            "metrics": self.metrics.to_dict(),
            "deliverable_hashes": dict(self.deliverable_hashes),
            "failure_categories": [c.value for c in self.failure_categories],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2, sort_keys=True)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_manifest(
    *,
    run_id: str,
    outcome: str,
    metrics: RunMetrics | None = None,
    deliverable_paths: Sequence[str | Path] = (),
    failures: Iterable[tuple[str, ...]] = (),
    **kw: Any,
) -> RunManifest:
    """Build a RunManifest with deliverable SHA-256 hashes and classified failures.

    Raises:
        ValueError: If forbidden or unknown raw-text keyword arguments (such as
            ``task_text``) or overly long metadata strings are supplied.
    """
    for key, val in kw.items():
        if key in _FORBIDDEN_KW_NAMES or key not in _ALLOWED_MANIFEST_KW:
            raise ValueError(
                f"Disallowed manifest field {key!r}: raw task text or unknown "
                "fields must not be stored in RunManifest."
            )
        if isinstance(val, str) and (
            len(val) > _MAX_METADATA_STR_LEN or "\n" in val
        ):
            raise ValueError(
                f"Manifest field {key!r} looks like raw text (len={len(val)}); "
                "store only short metadata or hashes."
            )

    run_metrics = metrics if metrics is not None else RunMetrics()
    hashes: dict[str, str] = {}
    categories: list[FailureCategory] = []

    for raw_path in deliverable_paths:
        p = Path(raw_path)
        if p.is_file():
            hashes[str(raw_path)] = _sha256_file(p)
        else:
            categories.append(FailureCategory.DELIVERABLE)

    for entry in failures:
        if len(entry) >= 3:
            stage, error, detail = str(entry[0]), str(entry[1]), str(entry[2])
        elif len(entry) == 2:
            stage, error, detail = str(entry[0]), str(entry[1]), ""
        elif len(entry) == 1:
            stage, error, detail = "", str(entry[0]), ""
        else:
            stage, error, detail = "", "", ""
        categories.append(classify_failure(stage=stage, error=error, detail=detail))

    if outcome.strip().lower() != "done" and not categories:
        categories.append(classify_failure(stage=outcome, error=outcome))

    deduped = tuple(dict.fromkeys(categories))
    return RunManifest(
        run_id=run_id,
        outcome=outcome,
        metrics=run_metrics,
        deliverable_hashes=hashes,
        failure_categories=deduped,
        **kw,
    )