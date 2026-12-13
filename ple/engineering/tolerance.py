"""四要素混合容差判定模块。

硬规则：
1. 近零量不许只用相对误差判定：当 ``max(|a|, |b|) <= (input_precision or 0.0)`` 时视为近零量，
   必须提供 ``task_abs_tol`` 或 ``standard_abs_tol`` 之一，否则抛 ``ValueError``。
2. 0.5% 不许作通用默认阈值：模块中没有任何默认容差数值；``0.005`` 只能作为任务明确写出的
   ``standard_rel_tol`` 并注明 ``standard_source`` 出处时出现。给标准容差而未注明出处时抛 ``ValueError``。

四要素组合方式：
- ``abs_component = max(给出的 task_abs_tol、standard_abs_tol，没有则 0) + (input_precision or 0)``
  ``+ (numeric_residual or 0)``，即任务/标准绝对容差取较大者，再叠加输入精度与数值残差。
- ``rel_component = max(给出的 task_rel_tol、standard_rel_tol)``，都没给出时为 0。
- ``allowed = abs_component + rel_component * max(|a|, |b|)``，``diff = |a - b|``，
  ``passed = diff <= allowed``。
- ``input_precision`` 同时承担近零阈值；``numeric_residual`` 只进入绝对分量，不单独构成近零豁免。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ToleranceSpec:
    """容差判定规格；所有字段可选，但必须至少提供一个数值判定要素。"""

    task_abs_tol: float | None = None
    task_rel_tol: float | None = None
    standard_abs_tol: float | None = None
    standard_rel_tol: float | None = None
    standard_source: str | None = None
    input_precision: float | None = None
    numeric_residual: float | None = None

    def __post_init__(self) -> None:
        numeric_fields: tuple[tuple[str, float | None], ...] = (
            ("task_abs_tol", self.task_abs_tol),
            ("task_rel_tol", self.task_rel_tol),
            ("standard_abs_tol", self.standard_abs_tol),
            ("standard_rel_tol", self.standard_rel_tol),
            ("input_precision", self.input_precision),
            ("numeric_residual", self.numeric_residual),
        )
        for field_name, value in numeric_fields:
            if value is not None and (not math.isfinite(value) or value < 0.0):
                raise ValueError(f"{field_name} 必须是非负有限数，实际为 {value!r}。")

        if self.standard_abs_tol is not None or self.standard_rel_tol is not None:
            if self.standard_source is None or not self.standard_source.strip():
                raise ValueError("给出了标准容差时，standard_source 必须非空并注明出处。")

        if all(value is None for _, value in numeric_fields):
            raise ValueError("至少须提供一个容差判定要素，不能全部为 None。")

    def to_dict(self) -> dict[str, Any]:
        """返回普通 dict，None 字段保留。"""
        return {
            "task_abs_tol": self.task_abs_tol,
            "task_rel_tol": self.task_rel_tol,
            "standard_abs_tol": self.standard_abs_tol,
            "standard_rel_tol": self.standard_rel_tol,
            "standard_source": self.standard_source,
            "input_precision": self.input_precision,
            "numeric_residual": self.numeric_residual,
        }


@dataclass(frozen=True)
class ToleranceVerdict:
    """一次容差判定的结果。"""

    passed: bool
    diff: float
    allowed: float
    abs_component: float
    rel_component: float
    near_zero: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """返回可安全 JSON 序列化的普通 dict（非有限浮点数转为字符串）。"""
        return {
            "passed": self.passed,
            "diff": _serialize_float(self.diff),
            "allowed": _serialize_float(self.allowed),
            "abs_component": _serialize_float(self.abs_component),
            "rel_component": _serialize_float(self.rel_component),
            "near_zero": self.near_zero,
            "reason": self.reason,
        }


def _serialize_float(value: float) -> float | str:
    if math.isnan(value):
        return "nan"
    if math.isinf(value):
        return "inf" if value > 0.0 else "-inf"
    return value


def check_within_tolerance(
    a: float,
    b: float,
    spec: ToleranceSpec,
) -> ToleranceVerdict:
    """按四要素混合容差判定 a 与 b 是否在容差内。"""
    abs_candidates = [v for v in (spec.task_abs_tol, spec.standard_abs_tol) if v is not None]
    rel_candidates = [v for v in (spec.task_rel_tol, spec.standard_rel_tol) if v is not None]
    abs_component = (max(abs_candidates) if abs_candidates else 0.0)
    abs_component += (spec.input_precision or 0.0) + (spec.numeric_residual or 0.0)
    rel_component = max(rel_candidates) if rel_candidates else 0.0

    participating: list[str] = []
    if spec.task_abs_tol is not None or spec.task_rel_tol is not None:
        participating.append("任务特定容差")
    if spec.standard_abs_tol is not None or spec.standard_rel_tol is not None:
        participating.append(f"标准容差（出处：{spec.standard_source}）")
    if spec.input_precision is not None:
        participating.append("输入精度")
    if spec.numeric_residual is not None:
        participating.append("数值残差")
    basis = "、".join(participating)

    if not (math.isfinite(a) and math.isfinite(b)):
        reason = (
            f"判定不通过：a 或 b 为非有限值（NaN/Inf）；参与要素为{basis}；"
            "diff 与 allowed 在 verdict 中记为 inf，to_dict 中转为字符串 \"inf\" 以保证 JSON 安全。"
        )
        return ToleranceVerdict(
            passed=False,
            diff=float("inf"),
            allowed=float("inf"),
            abs_component=abs_component,
            rel_component=rel_component,
            near_zero=False,
            reason=reason,
        )

    scale = max(abs(a), abs(b))
    near_zero = scale <= (spec.input_precision if spec.input_precision is not None else 0.0)
    if near_zero and spec.task_abs_tol is None and spec.standard_abs_tol is None:
        raise ValueError("接近零值的量必须给 abs_tol（task_abs_tol 或 standard_abs_tol），不许只用相对误差判定。")

    diff = abs(a - b)
    allowed = abs_component + rel_component * scale
    passed = diff <= allowed

    relation = "<=" if passed else ">"
    verdict_text = "通过" if passed else "不通过"
    near_zero_text = "；near_zero=True（近零量，须含绝对容差依据）" if near_zero else ""
    reason = (
        f"判定{verdict_text}：参与要素为{basis}；"
        f"diff={diff!r} {relation} allowed={allowed!r}"
        f"（abs_component={abs_component!r}，rel_component={rel_component!r}，scale={scale!r}）"
        f"{near_zero_text}。"
    )
    return ToleranceVerdict(
        passed=passed,
        diff=diff,
        allowed=allowed,
        abs_component=abs_component,
        rel_component=rel_component,
        near_zero=near_zero,
        reason=reason,
    )
