"""Source conflict resolution for engineering ledger parameters (P3-D1).

Resolves conflicting parameter candidates from multiple sources using a
strict deterministic precedence order:
1. ``version`` (trailing revision letter such as ``Rev A/B/C`` or trailing
   number such as ``v1/v2``, higher wins; skipped if none can be parsed)
2. ``authority`` (integer 1-5, higher wins)
3. ``updated_at`` (ISO-8601 date/datetime string, newer wins)

Never averages conflicting values and never resolves by majority vote.
High-risk parameters with two or more distinct values are always returned
as ``unresolved`` for explicit confirmation.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from ple.engineering.ledger import normalize_provenance

_TRAILING_INT_RE = re.compile(r"(\d+)\s*$")
_TRAILING_ALPHA_RE = re.compile(r"([A-Za-z]+)\s*$")


def _parse_version(version: Any) -> tuple[int, int, str] | None:
    """Extract a comparable key from a version string's trailing token.

    Supports trailing numbers (e.g. ``'v1'``, ``'v2'``, ``'Rev 10'``) and
    trailing letters (e.g. ``'Rev A'``, ``'Rev B'``, ``'Rev C'``).
    Returns ``None`` when no trailing letter or number can be parsed.
    """
    if not isinstance(version, str):
        return None
    text = version.strip()
    if not text:
        return None

    m_int = _TRAILING_INT_RE.search(text)
    if m_int:
        return (1, int(m_int.group(1)), "")

    m_alpha = _TRAILING_ALPHA_RE.search(text)
    if m_alpha:
        letters = m_alpha.group(1).upper()
        return (0, len(letters), letters)

    return None


def _parse_authority(authority: Any) -> int | None:
    if isinstance(authority, bool) or authority is None:
        return None
    if isinstance(authority, int):
        return authority
    return None


def _parse_updated_at(updated_at: Any) -> datetime | None:
    if not isinstance(updated_at, str):
        return None
    text = updated_at.strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _distinct_values(items: Sequence[Mapping[str, Any]]) -> list[Any]:
    distinct: list[Any] = []
    for item in items:
        val = item.get("value")
        if not any(val == existing for existing in distinct):
            distinct.append(val)
    return distinct


def _normalize_candidate(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "value": raw.get("value"),
        "provenance": normalize_provenance(raw["provenance"]),
        "evidence_ids": [
            str(eid).strip()
            for eid in (raw.get("evidence_ids") or [])
            if str(eid).strip()
        ],
        "version": raw.get("version"),
        "authority": raw.get("authority"),
        "updated_at": raw.get("updated_at"),
    }


def resolve_source_conflict(
    candidates: Sequence[Mapping[str, Any]],
    *,
    high_risk: bool = False,
) -> dict[str, Any]:
    """Resolve conflicting parameter candidates across sources.

    Args:
        candidates: Sequence of candidate dicts, each carrying ``value``,
            ``provenance``, ``evidence_ids``, ``version``, ``authority``,
            and ``updated_at``.
        high_risk: When ``True`` and two or more distinct values exist,
            bypass automatic selection and return ``unresolved``.

    Returns:
        Dict with ``status`` (``'resolved'`` or ``'unresolved'``),
        ``value``, normalized ``candidates``, ``decision``, and
        ``needs_confirmation``.
    """
    normalized = [_normalize_candidate(c) for c in candidates]

    if not normalized:
        return {
            "status": "unresolved",
            "value": None,
            "candidates": [],
            "decision": "无可用候选值，无法解决来源冲突。",
            "needs_confirmation": True,
        }

    distinct_all = _distinct_values(normalized)
    if len(distinct_all) == 1:
        return {
            "status": "resolved",
            "value": distinct_all[0],
            "candidates": normalized,
            "decision": "所有候选值一致，无来源冲突。",
            "needs_confirmation": False,
        }

    if high_risk:
        return {
            "status": "unresolved",
            "value": None,
            "candidates": normalized,
            "decision": (
                "高风险参数不得自动取平均，也不得自动选定单一候选值；"
                f"当前存在 {len(distinct_all)} 个不同候选值，需人工确认。"
            ),
            "needs_confirmation": True,
        }

    pool = list(normalized)
    compared_steps: list[str] = []

    # 1. Compare by version (trailing letter or number, higher wins; skip if none parsed)
    version_keys = [_parse_version(c.get("version")) for c in pool]
    valid_versions = [k for k in version_keys if k is not None]
    if valid_versions:
        compared_steps.append("version")
        max_ver = max(valid_versions)
        pool = [c for c, k in zip(pool, version_keys, strict=False) if k == max_ver]
        distinct_pool = _distinct_values(pool)
        if len(distinct_pool) == 1:
            return {
                "status": "resolved",
                "value": distinct_pool[0],
                "candidates": normalized,
                "decision": (
                    f"按 version 优先选中（比较顺序：{' -> '.join(compared_steps)}），"
                    f"胜出版本：{pool[0].get('version')!r}。"
                ),
                "needs_confirmation": False,
            }

    # 2. Compare by authority (1-5 integer, higher wins)
    auth_keys = [_parse_authority(c.get("authority")) for c in pool]
    valid_auths = [k for k in auth_keys if k is not None]
    if valid_auths:
        compared_steps.append("authority")
        max_auth = max(valid_auths)
        pool = [c for c, k in zip(pool, auth_keys, strict=False) if k == max_auth]
        distinct_pool = _distinct_values(pool)
        if len(distinct_pool) == 1:
            return {
                "status": "resolved",
                "value": distinct_pool[0],
                "candidates": normalized,
                "decision": (
                    f"按 authority 优先选中（比较顺序：{' -> '.join(compared_steps)}），"
                    f"胜出权威性等级：{max_auth}。"
                ),
                "needs_confirmation": False,
            }

    # 3. Compare by updated_at (ISO date/datetime, newer wins)
    time_keys = [_parse_updated_at(c.get("updated_at")) for c in pool]
    valid_times = [k for k in time_keys if k is not None]
    if valid_times:
        compared_steps.append("updated_at")
        max_time = max(valid_times)
        pool = [c for c, k in zip(pool, time_keys, strict=False) if k == max_time]
        distinct_pool = _distinct_values(pool)
        if len(distinct_pool) == 1:
            return {
                "status": "resolved",
                "value": distinct_pool[0],
                "candidates": normalized,
                "decision": (
                    f"按 updated_at 优先选中（比较顺序：{' -> '.join(compared_steps)}），"
                    f"胜出更新时间：{pool[0].get('updated_at')!r}。"
                ),
                "needs_confirmation": False,
            }

    # Still tied across all criteria: never average or majority-vote.
    chain = " -> ".join(compared_steps) if compared_steps else "version -> authority -> updated_at"
    return {
        "status": "unresolved",
        "value": None,
        "candidates": normalized,
        "decision": (
            f"依次比较 {chain} 后仍存在 {len(_distinct_values(pool))} 个不同候选值，"
            "无法自动区分（不取平均、不按出现次数裁决），保留全部候选待人工确认。"
        ),
        "needs_confirmation": True,
    }