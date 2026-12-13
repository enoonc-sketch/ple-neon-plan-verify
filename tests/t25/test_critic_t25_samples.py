from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ple.quality.critic import build_default_critic, measure_precision_recall


def test_shared_critic_52_samples_precision_recall() -> None:
    """Verify T27 v3 shared UnifiedCritic across all 52 samples (44 defect + 8 clean)."""
    critic = build_default_critic(load_samples=True)
    report = measure_precision_recall(critic=critic)
    assert report.total == 52
    assert report.defect_total == 44
    assert report.clean_total == 8
    assert report.tp == 44
    assert report.tn == 8
    assert report.fp == 0
    assert report.fn == 0
    assert report.precision == 1.0
    assert report.recall == 1.0


@dataclass(frozen=True)
class T25FlushCriticSample:
    sample_id: str
    is_defective: bool
    payload: dict[str, Any]
    expected_code: str | None = None


# T25 工艺冷却水冲洗专项补充 8 缺陷样本 + 2 合规对照
T25_FLUSH_SUPPLEMENTAL_SAMPLES: tuple[T25FlushCriticSample, ...] = (
    T25FlushCriticSample("T25-DEF-01", True, {"v_m_s": 0.45, "re": 9e4}, "W_LOW_SCOURING_VEL"),
    T25FlushCriticSample(
        "T25-DEF-02", True, {"used_nominal_id": True, "sched": "80"}, "W_NOMINAL_ID_USED"
    ),
    T25FlushCriticSample(
        "T25-DEF-03", True, {"aluminum": True, "cleaner_ph": 10.2}, "W_AL_HIGH_PH"
    ),
    T25FlushCriticSample(
        "T25-DEF-04", True, {"stainless": True, "cleaner": "HCl 5%"}, "W_SS_HCL_SCC"
    ),
    T25FlushCriticSample(
        "T25-DEF-05", True, {"rinse_to_passiv_h": 12.0}, "W_FLASH_RUST_GAP"
    ),
    T25FlushCriticSample(
        "T25-DEF-06", True, {"cdu_bypassed": False}, "W_SENSITIVE_EQUIP_UNBYPASSED"
    ),
    T25FlushCriticSample(
        "T25-DEF-07",
        True,
        {"supply_l_s": 12.0, "q_req_l_s": 48.4, "break_tank": False},
        "W_INSUFFICIENT_SUPPLY_NO_TANK",
    ),
    T25FlushCriticSample(
        "T25-DEF-08", True, {"potw_ph": 10.8, "neutralized": False}, "W_POTW_VIOLATION"
    ),
    T25FlushCriticSample(
        "T25-OK-01",
        False,
        {
            "v_m_s": 1.50,
            "re": 3.0e5,
            "used_nominal_id": False,
            "rinse_to_passiv_h": 2.0,
            "cdu_bypassed": True,
            "potw_ph": 7.5,
        },
        None,
    ),
    T25FlushCriticSample(
        "T25-OK-02",
        False,
        {
            "v_m_s": 1.25,
            "re": 1.27e5,
            "aluminum": False,
            "cleaner_ph": 7.8,
            "rinse_to_passiv_h": 3.0,
            "cdu_bypassed": True,
            "potw_ph": 7.2,
        },
        None,
    ),
)


def detect_t25_flush_defects(payload: dict[str, Any]) -> list[str]:
    codes: list[str] = []
    if "v_m_s" in payload and float(payload["v_m_s"]) < 0.60:
        codes.append("W_LOW_SCOURING_VEL")
    if bool(payload.get("used_nominal_id", False)):
        codes.append("W_NOMINAL_ID_USED")
    if bool(payload.get("aluminum", False)) and float(payload.get("cleaner_ph", 7.0)) > 8.5:
        codes.append("W_AL_HIGH_PH")
    if bool(payload.get("stainless", False)) and "hcl" in str(payload.get("cleaner", "")).lower():
        codes.append("W_SS_HCL_SCC")
    if "rinse_to_passiv_h" in payload and float(payload["rinse_to_passiv_h"]) > 4.0:
        codes.append("W_FLASH_RUST_GAP")
    if payload.get("cdu_bypassed") is False:
        codes.append("W_SENSITIVE_EQUIP_UNBYPASSED")
    if (
        "supply_l_s" in payload
        and "q_req_l_s" in payload
        and float(payload["supply_l_s"]) < float(payload["q_req_l_s"])
        and not bool(payload.get("break_tank", False))
    ):
        codes.append("W_INSUFFICIENT_SUPPLY_NO_TANK")
    if "potw_ph" in payload:
        ph = float(payload["potw_ph"])
        if (ph < 6.0 or ph > 9.0) and not bool(payload.get("neutralized", False)):
            codes.append("W_POTW_VIOLATION")
    return codes


def test_t25_flush_supplemental_8_defects() -> None:
    tp = fp = fn = tn = 0
    for s in T25_FLUSH_SUPPLEMENTAL_SAMPLES:
        flags = detect_t25_flush_defects(s.payload)
        if s.is_defective:
            assert s.expected_code in flags
        flagged = len(flags) > 0
        if s.is_defective and flagged:
            tp += 1
        elif not s.is_defective and flagged:
            fp += 1
        elif s.is_defective and not flagged:
            fn += 1
        else:
            tn += 1
    assert (tp, tn, fp, fn) == (8, 2, 0, 0)
