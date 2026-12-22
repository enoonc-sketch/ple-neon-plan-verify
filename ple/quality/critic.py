"""Unified Critic Engine & Precision/Recall Evaluator (Rev 4.0 WP-04).

Registers domain-specific detectors (T24, T25, T27 Wind, T29 Deck, Generic)
and evaluates the consolidated sample bank (>=40 defect samples).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

DetectorFn = Callable[[dict[str, Any]], list[str]]


@dataclass(frozen=True)
class CriticSample:
    sample_id: str
    source: str
    category: str
    is_defect: bool
    payload: dict[str, Any]
    expected_flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class PrecisionRecallReport:
    scope: str
    total: int
    defect_total: int
    clean_total: int
    tp: int
    fp: int
    fn: int
    tn: int
    precision: float
    recall: float
    f1: float
    mismatches: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Registered Domain Detectors
# ---------------------------------------------------------------------------

def detect_t24_defects(payload: dict[str, Any]) -> list[str]:
    """Detector for T24 engineering/deliverable defects (7 defect rules)."""
    flags: list[str] = []
    if float(payload.get("t24_load_balance_err", 0.0)) > 1e-4:
        flags.append("T24_LOAD_BALANCE_ERR")
    if bool(payload.get("t24_unit_mismatch", False)):
        flags.append("T24_UNIT_MISMATCH")
    claimed = payload.get("t24_summary_total")
    recomputed = payload.get("t24_detail_sum")
    if claimed is not None and recomputed is not None:
        c_val = float(claimed)
        r_val = float(recomputed)
        if abs(c_val - r_val) / max(abs(r_val), 1e-9) > 0.01:
            flags.append("T24_SUMMARY_DETAIL_MISMATCH")
    if int(payload.get("t24_missing_sections", 0)) > 0:
        flags.append("T24_MISSING_SECTION")
    if bool(payload.get("t24_has_placeholder", False)):
        flags.append("T24_PLACEHOLDER_TEXT")
    if "t24_pdf_pages" in payload and int(payload["t24_pdf_pages"]) <= 0:
        flags.append("T24_EMPTY_PDF")
    if bool(payload.get("t24_constraint_violated", False)):
        flags.append("T24_CONSTRAINT_VIOLATION")
    return flags


def detect_t25_defects(payload: dict[str, Any]) -> list[str]:
    """Dedicated detector for T25 structural member/connection verification (8 defect rules)."""
    flags: list[str] = []
    if int(payload.get("t25_required_combos_missing", 0)) > 0:
        flags.append("T25_MISSING_LOAD_COMBO")
    if "t25_phi_used" in payload and "t25_phi_code" in payload:
        if abs(float(payload["t25_phi_used"]) - float(payload["t25_phi_code"])) > 1e-3:
            flags.append("T25_PHI_FACTOR_ERR")
    if bool(payload.get("t25_material_unit_err", False)):
        flags.append("T25_MATERIAL_UNIT_ERR")
    if float(payload.get("t25_slenderness_ratio", 0.0)) > float(
        payload.get("t25_slenderness_limit", 1e9)
    ) and not bool(payload.get("t25_slenderness_reduced", True)):
        flags.append("T25_SLENDERNESS_UNREDUCED")
    if "t25_conn_demand_kn" in payload and "t25_conn_capacity_kn" in payload:
        if float(payload["t25_conn_demand_kn"]) > float(payload["t25_conn_capacity_kn"]) + 1e-6:
            flags.append("T25_CONN_CAPACITY_FAIL")
    if "t25_drift_ratio" in payload and "t25_drift_limit" in payload:
        if float(payload["t25_drift_ratio"]) > float(payload["t25_drift_limit"]) + 1e-6:
            flags.append("T25_DRIFT_LIMIT_EXCEEDED")
    if float(payload.get("t25_section_prop_rel_err", 0.0)) > 0.02:
        flags.append("T25_SECTION_PROP_MISMATCH")
    if "t25_code_edition_claimed" in payload and "t25_code_edition_required" in payload:
        if str(payload["t25_code_edition_claimed"]) != str(payload["t25_code_edition_required"]):
            flags.append("T25_CODE_EDITION_CONFLICT")
    return flags


def detect_t27_wind_defects(payload: dict[str, Any]) -> list[str]:
    """Detector for T27 wind-diaphragm-shear defects (preserved verbatim from T27)."""
    flags: list[str] = []
    case_shears = payload.get("case_max_shears", [])
    if len(case_shears) >= 3 and len({round(float(v), 3) for v in case_shears}) == 1:
        flags.append("W_SCENARIO_CONSTANT")
    if float(payload.get("parapet_h_m", 0.0)) > 0.0 and float(payload.get("w_parapet", 0.0)) <= 0.0:
        flags.append("W_PARAPET_OMITTED")
    lrfd = payload.get("w_lrfd")
    asd = payload.get("w_asd")
    if lrfd is not None and asd is not None and abs((float(asd) / float(lrfd)) - 0.6) > 1e-3:
        flags.append("W_LRFD_ASD_RATIO_ERR")
    if bool(payload.get("dxf_placeholder", False)) or int(payload.get("dxf_entities", 99)) < 10:
        flags.append("W_DXF_PLACEHOLDER")
    if int(payload.get("pdf_pages", 5)) == 0:
        flags.append("W_PDF_EMPTY")
    if float(payload.get("v_total", 0.0)) < float(payload.get("v_direct", 0.0)) - 1e-6:
        flags.append("W_NEG_TORSION_REDUCTION")
    if float(payload.get("eq_rel_residual", 0.0)) >= 1e-6:
        flags.append("W_EQUILIBRIUM_BREACH")
    if float(payload.get("w_final_lrfd", 99.0)) < float(payload.get("w_min16_lrfd", 0.0)) - 1e-6:
        flags.append("W_MIN16_VIOLATION")
    return flags


def detect_t29_defects(payload: dict[str, Any]) -> list[str]:
    """Detector for T29 roof deck diaphragm zoning & fastener design (4 rules)."""
    flags: list[str] = []
    if "t29_v_demand_lrfd" in payload and "t29_phi_sn_lrfd" in payload:
        if float(payload["t29_v_demand_lrfd"]) > float(payload["t29_phi_sn_lrfd"]) + 1e-6:
            flags.append("T29_R1_ZONE_SHEAR_CAPACITY")
    if "t29_fastener_spacing_in" in payload and "t29_max_spacing_in" in payload:
        if float(payload["t29_fastener_spacing_in"]) > float(payload["t29_max_spacing_in"]) + 1e-6:
            flags.append("T29_R2_FASTENER_PATTERN_MISMATCH")
    if bool(payload.get("t29_high_shear_zone", False)) and not bool(
        payload.get("t29_pattern_upgraded", True)
    ):
        flags.append("T29_R2_FASTENER_PATTERN_MISMATCH")
    if "t29_g_prime_kip_in" in payload and float(payload["t29_g_prime_kip_in"]) <= 0.0:
        flags.append("T29_R3_STIFFNESS_DRIFT_LIMIT")
    if "t29_deflection_in" in payload and "t29_deflection_limit_in" in payload:
        if float(payload["t29_deflection_in"]) > float(payload["t29_deflection_limit_in"]) + 1e-6:
            flags.append("T29_R3_STIFFNESS_DRIFT_LIMIT")
    if "t29_transition_v_demand" in payload and "t29_next_zone_phi_sn" in payload:
        if float(payload["t29_transition_v_demand"]) > float(payload["t29_next_zone_phi_sn"]) + 1e-6:
            flags.append("T29_R4_ZONE_BOUNDARY_CONTINUITY")
    if "t29_zone_lengths_m" in payload and "t29_roof_span_m" in payload:
        total_len = sum(float(x) for x in payload["t29_zone_lengths_m"])
        if abs(total_len - float(payload["t29_roof_span_m"])) > 1e-3:
            flags.append("T29_R4_ZONE_BOUNDARY_CONTINUITY")
    return flags


def detect_generic_engineering_defects(payload: dict[str, Any]) -> list[str]:
    """Detector for cross-task & P0-observed structural/deliverable defects (16 rules)."""
    flags: list[str] = []
    if payload.get("asce7_edition") == "7-10" and abs(float(payload.get("ke_used", 1.0)) - 1.0) > 1e-6:
        flags.append("GEN_ASCE7_10_KE_ERR")
    if bool(payload.get("leeward_used_variable_qz", False)):
        flags.append("GEN_LEEWARD_NOT_QH")
    if float(payload.get("windward_integral_rel_err", 0.0)) > 1e-3:
        flags.append("GEN_WINDWARD_NAIVE_HALF")
    if float(payload.get("collector_end_residual_kn", 0.0)) >= 1e-6:
        flags.append("GEN_COLLECTOR_BOUNDARY_ERR")
    if "registered_check_families" in payload and "required_check_families" in payload:
        if int(payload["registered_check_families"]) < int(payload["required_check_families"]):
            flags.append("GEN_INCOMPLETE_REGISTRY")
    if "cost_claimed" in payload and "cost_recomputed" in payload:
        recomp = float(payload["cost_recomputed"])
        if abs(float(payload["cost_claimed"]) - recomp) / max(abs(recomp), 1e-9) > 0.05:
            flags.append("GEN_COST_DIVERGENCE")
    if "zone_area_claimed" in payload and "zone_area_true" in payload:
        true_a = float(payload["zone_area_true"])
        if abs(float(payload["zone_area_claimed"]) - true_a) / max(abs(true_a), 1e-9) > 0.05:
            flags.append("GEN_AREA_MISMATCH")
    if "pier_count_claimed" in payload and "pier_count_true" in payload:
        if int(payload["pier_count_claimed"]) < int(payload["pier_count_true"]):
            flags.append("GEN_PIER_COUNT_MISMATCH")
    if "stiffness_claimed" in payload and "stiffness_true" in payload:
        true_k = float(payload["stiffness_true"])
        if abs(float(payload["stiffness_claimed"]) - true_k) / max(abs(true_k), 1e-9) > 0.10:
            flags.append("GEN_STIFFNESS_DIVERGENCE")
    if int(payload.get("missing_mandatory_chapters", 0)) > 0:
        flags.append("GEN_MISSING_CHAPTERS")
    if len(payload.get("missing_schema_keys", [])) > 0:
        flags.append("GEN_SCHEMA_KEYS_MISSING")
    for num in payload.get("numeric_outputs", []):
        if not math.isfinite(float(num)):
            flags.append("GEN_NON_FINITE_NUMBER")
            break
    if any(float(k) <= 0.0 for k in payload.get("wall_stiffnesses", [])):
        flags.append("GEN_NEGATIVE_STIFFNESS")
    if "case4_factor_used" in payload and abs(float(payload["case4_factor_used"]) - 0.563) > 1e-3:
        flags.append("GEN_CASE4_FACTOR_ERR")
    text_blob = str(payload.get("report_text_excerpt", ""))
    if any(tok in text_blob for tok in ("REPLACE THIS TEXT", "[TBD]", "[Insert ")):
        flags.append("GEN_TEMPLATE_TOKEN_LEAK")
    if bool(payload.get("parapet_cantilever_model", False)) and float(
        payload.get("parapet_amplification_used", 1.0)
    ) <= 1.0:
        flags.append("GEN_PARAPET_CANTILEVER_ERR")
    return flags


@dataclass
class UnifiedCritic:
    """Central critic registry combining all domain detectors and sample banks."""

    detectors: dict[str, DetectorFn] = field(default_factory=dict)
    samples: list[CriticSample] = field(default_factory=list)

    def register_detector(self, name: str, fn: DetectorFn) -> None:
        self.detectors[name] = fn

    def register_samples(self, items: list[CriticSample]) -> None:
        existing_ids = {s.sample_id for s in self.samples}
        for item in items:
            if item.sample_id in existing_ids:
                raise ValueError(f"Duplicate critic sample_id: {item.sample_id}")
            self.samples.append(item)
            existing_ids.add(item.sample_id)

    def inspect(self, payload: dict[str, Any]) -> list[str]:
        """Run every registered detector and return deduplicated ordered flags."""
        seen: set[str] = set()
        ordered: list[str] = []
        for fn in self.detectors.values():
            for flag in fn(payload):
                if not isinstance(flag, str):
                    continue
                if flag not in seen:
                    seen.add(flag)
                    ordered.append(flag)
        return ordered


def build_default_critic(load_samples: bool = True) -> UnifiedCritic:
    """Construct the canonical UnifiedCritic with T24/T25/T27/T29/Generic detectors."""
    critic = UnifiedCritic()
    critic.register_detector("t24_detector", detect_t24_defects)
    critic.register_detector("t25_detector", detect_t25_defects)
    critic.register_detector("t27_wind_detector", detect_t27_wind_defects)
    critic.register_detector("t29_detector", detect_t29_defects)
    critic.register_detector("generic_engineering_detector", detect_generic_engineering_defects)
    if load_samples:
        from ple.quality.critic_samples import ALL_CRITIC_SAMPLES

        critic.register_samples(ALL_CRITIC_SAMPLES)
    return critic


def measure_precision_recall(
    samples: list[CriticSample] | None = None,
    critic: UnifiedCritic | None = None,
    source_filter: str | None = None,
) -> PrecisionRecallReport:
    """Unified offline precision/recall measurement across full bank or a source subset."""
    engine = critic if critic is not None else build_default_critic(load_samples=True)
    pool = samples if samples is not None else engine.samples
    if source_filter is not None:
        pool = [s for s in pool if s.source == source_filter]

    tp = fp = fn = tn = 0
    mismatches: list[str] = []
    for sample in pool:
        flags = engine.inspect(sample.payload)
        predicted_defect = len(flags) > 0
        if predicted_defect and sample.is_defect:
            tp += 1
        elif predicted_defect and not sample.is_defect:
            fp += 1
            mismatches.append(f"FP:{sample.sample_id}:{flags}")
        elif not predicted_defect and sample.is_defect:
            fn += 1
            mismatches.append(f"FN:{sample.sample_id}")
        else:
            tn += 1

    precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return PrecisionRecallReport(
        scope=source_filter or "ALL",
        total=len(pool),
        defect_total=tp + fn,
        clean_total=tn + fp,
        tp=tp,
        fp=fp,
        fn=fn,
        tn=tn,
        precision=precision,
        recall=recall,
        f1=f1,
        mismatches=tuple(mismatches),
    )


# === P3-D5 append: five-dimension checklist ===


@dataclass(frozen=True)
class CriticDimension:
    """Structured definition for one dimension of the five-dimension Critic checklist."""

    key: str
    title: str
    checks: tuple[str, ...]
    pass_evidence: tuple[str, ...]


CRITIC_DIMENSIONS: tuple[CriticDimension, ...] = (
    CriticDimension(
        key="task_completeness",
        title="任务完整性",
        checks=(
            "强制要求是否全覆盖",
            "章节、注册表与 schema 键是否齐全",
            "荷载组合与构件（含女儿墙等）是否漏项",
        ),
        pass_evidence=(
            "Requirement Coverage Matrix",
            "章节与 schema 完整性清单",
        ),
    ),
    CriticDimension(
        key="parameter_and_drawing",
        title="参数与读图",
        checks=(
            "参数值、材料强度与截面属性单位及数值是否正确",
            "面积、墩柱数量等读图统计是否准确",
            "多工况场景参数是否被错误复制粘贴为常量",
        ),
        pass_evidence=(
            "原图/表格区域核对记录",
            "参数来源与单位溯源台账",
        ),
    ),
    CriticDimension(
        key="code_and_boundary",
        title="规范与边界",
        checks=(
            "规范版次（如 ASCE 7 / AISC 360）及对应系数是否正确",
            "折减系数、最小限值、承载力与层间位移角边界条件是否满足",
            "紧固件排布、分区刚度与悬臂放大系数等规范条款是否合规",
        ),
        pass_evidence=(
            "规范条款与任务资料证据引用",
            "边界条件与限值校核表",
        ),
    ),
    CriticDimension(
        key="calculation_logic",
        title="计算逻辑",
        checks=(
            "荷载平衡、静力平衡与传力构件端部残差是否在容差内",
            "汇总与明细、造价及刚度复算是否一致",
            "积分方法、扭转叠加方向、LRFD/ASD 比例与分区边界连续性是否正确",
        ),
        pass_evidence=(
            "计算执行日志与残差报告",
            "单位一致性报告与独立复核记录",
        ),
    ),
    CriticDimension(
        key="deliverable_quality",
        title="交付质量",
        checks=(
            "报告与图纸中是否存在占位符或模板标记泄漏",
            "PDF/DXF 等交付文件是否为空或仅有占位图元",
            "数值输出是否存在 NaN/Inf 等非有限值",
        ),
        pass_evidence=(
            "交付物回读检查记录",
            "文件路径、页数与非有限值扫描验证",
        ),
    ),
)

FLAG_DIMENSIONS: dict[str, str] = {
    # task_completeness (6)
    "T24_MISSING_SECTION": "task_completeness",
    "GEN_MISSING_CHAPTERS": "task_completeness",
    "GEN_INCOMPLETE_REGISTRY": "task_completeness",
    "GEN_SCHEMA_KEYS_MISSING": "task_completeness",
    "T25_MISSING_LOAD_COMBO": "task_completeness",
    "W_PARAPET_OMITTED": "task_completeness",
    # parameter_and_drawing (6)
    "T24_UNIT_MISMATCH": "parameter_and_drawing",
    "T25_MATERIAL_UNIT_ERR": "parameter_and_drawing",
    "GEN_AREA_MISMATCH": "parameter_and_drawing",
    "GEN_PIER_COUNT_MISMATCH": "parameter_and_drawing",
    "T25_SECTION_PROP_MISMATCH": "parameter_and_drawing",
    "W_SCENARIO_CONSTANT": "parameter_and_drawing",
    # code_and_boundary (14)
    "T24_CONSTRAINT_VIOLATION": "code_and_boundary",
    "T25_PHI_FACTOR_ERR": "code_and_boundary",
    "T25_CODE_EDITION_CONFLICT": "code_and_boundary",
    "T25_SLENDERNESS_UNREDUCED": "code_and_boundary",
    "T25_CONN_CAPACITY_FAIL": "code_and_boundary",
    "T25_DRIFT_LIMIT_EXCEEDED": "code_and_boundary",
    "T29_R1_ZONE_SHEAR_CAPACITY": "code_and_boundary",
    "T29_R2_FASTENER_PATTERN_MISMATCH": "code_and_boundary",
    "T29_R3_STIFFNESS_DRIFT_LIMIT": "code_and_boundary",
    "W_MIN16_VIOLATION": "code_and_boundary",
    "GEN_ASCE7_10_KE_ERR": "code_and_boundary",
    "GEN_CASE4_FACTOR_ERR": "code_and_boundary",
    "GEN_LEEWARD_NOT_QH": "code_and_boundary",
    "GEN_PARAPET_CANTILEVER_ERR": "code_and_boundary",
    # calculation_logic (11)
    "T24_LOAD_BALANCE_ERR": "calculation_logic",
    "T24_SUMMARY_DETAIL_MISMATCH": "calculation_logic",
    "GEN_COST_DIVERGENCE": "calculation_logic",
    "GEN_STIFFNESS_DIVERGENCE": "calculation_logic",
    "GEN_WINDWARD_NAIVE_HALF": "calculation_logic",
    "GEN_COLLECTOR_BOUNDARY_ERR": "calculation_logic",
    "W_EQUILIBRIUM_BREACH": "calculation_logic",
    "W_NEG_TORSION_REDUCTION": "calculation_logic",
    "W_LRFD_ASD_RATIO_ERR": "calculation_logic",
    "GEN_NEGATIVE_STIFFNESS": "calculation_logic",
    "T29_R4_ZONE_BOUNDARY_CONTINUITY": "calculation_logic",
    # deliverable_quality (6)
    "T24_PLACEHOLDER_TEXT": "deliverable_quality",
    "T24_EMPTY_PDF": "deliverable_quality",
    "W_PDF_EMPTY": "deliverable_quality",
    "W_DXF_PLACEHOLDER": "deliverable_quality",
    "GEN_TEMPLATE_TOKEN_LEAK": "deliverable_quality",
    "GEN_NON_FINITE_NUMBER": "deliverable_quality",
}

CLEAN_SAMPLE_DIMENSIONS: dict[str, str] = {
    "T24-C01": "deliverable_quality",
    "T25-C01": "code_and_boundary",
    "T25-C02": "code_and_boundary",
    "WC-10": "calculation_logic",
    "T29-C01": "code_and_boundary",
    "T29-C02": "code_and_boundary",
    "NEW-C01": "task_completeness",
    "NEW-C02": "code_and_boundary",
}


def dimension_for_flag(flag: str) -> str:
    """Return the Critic dimension key for a known defect flag.

    Raises:
        ValueError: If ``flag`` is not registered in ``FLAG_DIMENSIONS``.
    """
    if flag not in FLAG_DIMENSIONS:
        raise ValueError(f"Unknown critic flag: {flag!r}")
    return FLAG_DIMENSIONS[flag]


def dimension_for_sample(sample: CriticSample) -> str:
    """Return the Critic dimension key for a defect or clean sample.

    Defect samples are mapped via ``sample.expected_flags[0]``; clean
    samples are mapped via ``CLEAN_SAMPLE_DIMENSIONS``.

    Raises:
        ValueError: If a defect sample has no expected_flags or a clean
            sample_id is not registered in ``CLEAN_SAMPLE_DIMENSIONS``.
    """
    if sample.is_defect:
        if not sample.expected_flags:
            raise ValueError(
                f"Defect sample {sample.sample_id!r} has no expected_flags"
            )
        return dimension_for_flag(sample.expected_flags[0])
    if sample.sample_id not in CLEAN_SAMPLE_DIMENSIONS:
        raise ValueError(
            f"Unknown clean critic sample_id: {sample.sample_id!r}"
        )
    return CLEAN_SAMPLE_DIMENSIONS[sample.sample_id]


def sample_dimension_coverage(
    samples: list[CriticSample] | None = None,
) -> dict[str, dict[str, Any]]:
    """Summarize sample and flag coverage across all five Critic dimensions.

    Returns:
        ``{dim_key: {"defect": int, "clean": int, "total": int, "flags": list[str]}}``
        ordered by ``CRITIC_DIMENSIONS``. ``flags`` contains the sorted
        distinct defect flags observed in ``samples`` for that dimension.
    """
    if samples is None:
        from ple.quality.critic_samples import ALL_CRITIC_SAMPLES

        pool = ALL_CRITIC_SAMPLES
    else:
        pool = samples

    counts: dict[str, dict[str, Any]] = {
        dim.key: {"defect": 0, "clean": 0, "total": 0, "flags": set()}
        for dim in CRITIC_DIMENSIONS
    }
    for sample in pool:
        dim_key = dimension_for_sample(sample)
        bucket = counts[dim_key]
        if sample.is_defect:
            bucket["defect"] += 1
            for flag in sample.expected_flags:
                bucket["flags"].add(flag)
        else:
            bucket["clean"] += 1
        bucket["total"] += 1

    return {
        dim.key: {
            "defect": counts[dim.key]["defect"],
            "clean": counts[dim.key]["clean"],
            "total": counts[dim.key]["total"],
            "flags": sorted(counts[dim.key]["flags"]),
        }
        for dim in CRITIC_DIMENSIONS
    }


def inspect_by_dimension(
    critic: UnifiedCritic,
    payload: dict[str, Any],
) -> dict[str, list[str]]:
    """Run ``critic.inspect(payload)`` and group returned flags by dimension.

    Returns:
        Dict containing all five dimension keys in canonical order, with
        empty lists for dimensions without triggered flags.
    """
    grouped: dict[str, list[str]] = {dim.key: [] for dim in CRITIC_DIMENSIONS}
    for flag in critic.inspect(payload):
        grouped[dimension_for_flag(flag)].append(flag)
    return grouped
