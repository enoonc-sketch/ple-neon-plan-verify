"""ple/quality/critic_t29_rules.py — T29 domain defect detectors (4 rules, merged in B-step)."""

from __future__ import annotations

from typing import Any


def run_t29_critic_checks(payload: dict[str, Any]) -> list[dict[str, str]]:
    """Detect T29-specific high-risk engineering defects (offline, zero model calls)."""
    defects: list[dict[str, str]] = []
    text = str(payload.get("report_md", ""))
    summary = payload.get("summary_json", {})
    zones: list[dict[str, Any]] = summary.get("zones", []) if isinstance(summary, dict) else []

    # C-T29-01: Missing tension-shear interaction check
    for z in zones:
        if "ls6_tension_shear_inter" not in z.get("dcrs", {}):
            defects.append(
                {
                    "code": "C_T29_MISSING_INTERACTION",
                    "msg": f"{z['zone_id']} omits LS6 tension-shear interaction",
                }
            )

    # C-T29-02: Seismic diaphragm using weld wind phi_d (0.70 instead of 0.55)
    for z in zones:
        det = z.get("details", {})
        if det.get("conn_type") == "weld" and det.get("cap_wind_plf") and det.get("cap_seis_plf"):
            if abs(float(det["cap_wind_plf"]) - float(det["cap_seis_plf"])) < 1e-3:
                defects.append(
                    {
                        "code": "C_T29_PHI_D_MIXUP",
                        "msg": (
                            f"{z['zone_id']} weld wind/seismic capacities identical "
                            "(likely phi_d=0.70 mixup)"
                        ),
                    }
                )

    # C-T29-03: Gross I_g used in deflection formula
    if "I_g" in text and "I_d" not in text:
        defects.append(
            {
                "code": "C_T29_GROSS_IG_USED",
                "msg": "Report references I_g without effective I_d",
            }
        )

    # C-T29-04: Unreduced 1.0D dead load in uplift combination
    if "1.0D" in text and ("0.9D" not in text and "0.6D" not in text):
        defects.append(
            {
                "code": "C_T29_UNREDUCED_DEAD_UPLIFT",
                "msg": "Uplift combination uses unreduced 1.0D",
            }
        )

    return defects
