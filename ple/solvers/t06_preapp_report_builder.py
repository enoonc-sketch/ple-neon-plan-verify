"""ple/solvers/t06_preapp_report_builder.py

T06 (pre-application-capacity-response) core calculation engine and statutory report builder:
- Strict DER queue state-machine cleaning (Existing / Queued / Suspended split / Withdrawn drop)
- Dual-level capacity aggregation: Feeder-level + Substation Bank-level (internal kW & km, dual UI)
- 15% peak Fast Track screen, DML penetration, bank reverse thermal margin (PF=1.0), 1ph & 3ph ext
- Separate BESS net export vs max charging demand assessment
- FERC Order 792 / SGIP Sec. 1.2 13 mandatory disclosure fields (missing -> Not Readily Available)
- CEII redaction and statutory non-commitment disclaimers
"""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from ple.planner.budget import BudgetManager, BudgetSplit
from ple.planner.dag import WorkDAG, WorkNode

# Unit conversion constants (internal calculations strictly in kW and km)
KM_PER_MILE = 1.609344
FT_PER_MILE = 5280.0
FT_PER_KM = FT_PER_MILE / KM_PER_MILE
KW_PER_MW = 1000.0
ROUTING_FACTOR_LOW = 1.2
ROUTING_FACTOR_HIGH = 1.4
SINGLE_PHASE_3PH_THRESHOLD_KW = 50.0
FAST_TRACK_PEAK_PCT = 15.0
EARTH_RADIUS_KM = 6371.0088

NOT_AVAILABLE = "Not Readily Available"

STATUS_EXISTING = frozenset({"connected", "in-service", "in service", "pto", "completed"})
STATUS_QUEUED = frozenset({"active", "pending", "under study", "queued"})
STATUS_SUSPENDED = frozenset({"suspended", "on hold", "on-hold"})
STATUS_DROPPED = frozenset({"withdrawn", "cancelled", "canceled", "terminated"})


@dataclass(frozen=True)
class DERRecord:
    queue_id: str
    feeder: str
    bank: str
    kw_ac: float
    raw_status: str
    bucket: str  # "existing" | "queued" | "suspended" | "dropped" | "unknown"


@dataclass
class QueueCleanSummary:
    valid_records: list[DERRecord] = field(default_factory=list)
    dropped_records: list[DERRecord] = field(default_factory=list)
    duplicate_ids: list[str] = field(default_factory=list)
    unknown_status_records: list[DERRecord] = field(default_factory=list)
    stripped_third_party_names: set[str] = field(default_factory=set)


@dataclass
class LevelAggregation:
    level_name: str
    existing_kw: float
    existing_count: int
    queued_active_kw: float
    queued_active_count: int
    suspended_kw: float
    suspended_count: int
    dropped_kw: float
    dropped_count: int
    proposed_kw: float

    @property
    def queued_conservative_kw(self) -> float:
        return self.queued_active_kw + self.suspended_kw

    @property
    def queued_conservative_count(self) -> int:
        return self.queued_active_count + self.suspended_count

    @property
    def total_existing_and_queued_kw(self) -> float:
        return self.existing_kw + self.queued_conservative_kw

    @property
    def total_with_proposed_kw(self) -> float:
        return self.total_existing_and_queued_kw + self.proposed_kw


@dataclass
class DistanceResult:
    km: float | None
    method: str  # "GIS Circuit" | "Haversine Straight-Line" | "Not Readily Available"
    routing_low_km: float | None = None
    routing_high_km: float | None = None


@dataclass
class ScreeningIndicators:
    eta_peak_pct: float | None
    eta_peak_excl_suspended_pct: float | None
    exceeds_15pct_screen: bool | None
    dml_penetration_pct: float | None
    bank_reverse_flow_kw: float | None
    bank_reverse_thermal_margin_kw: float | None
    bank_reverse_loading_pct: float | None
    feeder_export_loading_pct: float | None
    single_phase_current_a: float | None
    single_phase_loading_pct: float | None
    requires_3ph_extension: bool
    dist_to_sub: DistanceResult
    dist_to_3ph: DistanceResult
    bess_charging_kw: float | None
    feeder_charging_peak_kw: float | None
    feeder_charging_margin_kw: float | None
    bank_charging_peak_kw: float | None
    bank_charging_margin_kw: float | None
    advisory_flags: list[str] = field(default_factory=list)


def normalize_status(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s in STATUS_EXISTING:
        return "existing"
    if s in STATUS_QUEUED:
        return "queued"
    if s in STATUS_SUSPENDED:
        return "suspended"
    if s in STATUS_DROPPED:
        return "dropped"
    return "unknown"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle straight-line distance in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def fmt_power(kw: float | None) -> str:
    if kw is None:
        return NOT_AVAILABLE
    return f"{kw:,.2f} kW ({kw / KW_PER_MW:,.3f} MW)"


def fmt_mva(mva: float | None) -> str:
    if mva is None:
        return NOT_AVAILABLE
    return f"{mva * KW_PER_MW:,.1f} kVA ({mva:,.3f} MVA)"


def fmt_distance(dist: DistanceResult) -> str:
    if dist.km is None:
        return NOT_AVAILABLE
    miles = dist.km / KM_PER_MILE
    feet = dist.km * FT_PER_KM
    base = f"{dist.km:,.3f} km ({miles:,.3f} mi / {feet:,.0f} ft) [{dist.method}]"
    if (
        dist.method == "Haversine Straight-Line"
        and dist.routing_low_km is not None
        and dist.routing_high_km is not None
    ):
        lo_mi = dist.routing_low_km / KM_PER_MILE
        hi_mi = dist.routing_high_km / KM_PER_MILE
        base += (
            f"; est. circuit path ({ROUTING_FACTOR_LOW}–{ROUTING_FACTOR_HIGH}x routing factor): "
            f"{dist.routing_low_km:,.3f}–{dist.routing_high_km:,.3f} km "
            f"({lo_mi:,.3f}–{hi_mi:,.3f} mi)"
        )
    return base


def parse_and_clean_queue(raw_rows: list[dict[str, Any]]) -> QueueCleanSummary:
    """Clean DER queue via strict state machine, deduplicate Queue IDs, and strip names."""
    summary = QueueCleanSummary()
    seen_ids: set[str] = set()

    for row in raw_rows:
        for name_key in ("customer_name", "developer", "applicant_name", "project_name", "owner"):
            val = str(row.get(name_key, "") or "").strip()
            if val:
                summary.stripped_third_party_names.add(val)

        qid = str(row.get("queue_id", "")).strip()
        if qid in seen_ids:
            summary.duplicate_ids.append(qid)
            continue
        seen_ids.add(qid)

        if row.get("kw_ac") is not None:
            kw_ac = float(row["kw_ac"])
        elif row.get("mw_ac") is not None:
            kw_ac = float(row["mw_ac"]) * KW_PER_MW
        else:
            kw_ac = 0.0

        raw_status = str(row.get("status", "")).strip()
        bucket = normalize_status(raw_status)
        rec = DERRecord(
            queue_id=qid,
            feeder=str(row.get("feeder", "")).strip(),
            bank=str(row.get("bank", "")).strip(),
            kw_ac=kw_ac,
            raw_status=raw_status,
            bucket=bucket,
        )

        if bucket == "dropped":
            summary.dropped_records.append(rec)
        elif bucket == "unknown":
            summary.unknown_status_records.append(rec)
        else:
            summary.valid_records.append(rec)

    return summary


def aggregate_hierarchy(
    clean: QueueCleanSummary,
    target_feeder: str,
    target_bank: str,
    proposed_kw: float,
    other_feeders_existing_kw: float = 0.0,
    other_feeders_queued_kw: float = 0.0,
) -> tuple[LevelAggregation, LevelAggregation]:
    """Aggregate both Feeder-level and Substation Bank-level DER capacities."""

    def _sum_bucket(
        records: list[DERRecord],
        predicate: Callable[[DERRecord], bool],
        bucket: str,
    ) -> tuple[float, int]:
        matched = [r.kw_ac for r in records if predicate(r) and r.bucket == bucket]
        return round(sum(matched), 6), len(matched)

    def _is_target_feeder(rec: DERRecord) -> bool:
        return rec.feeder == target_feeder

    def _is_target_bank(rec: DERRecord) -> bool:
        return rec.bank == target_bank

    f_ex_kw, f_ex_n = _sum_bucket(clean.valid_records, _is_target_feeder, "existing")
    f_q_kw, f_q_n = _sum_bucket(clean.valid_records, _is_target_feeder, "queued")
    f_s_kw, f_s_n = _sum_bucket(clean.valid_records, _is_target_feeder, "suspended")
    f_d_kw, f_d_n = _sum_bucket(clean.dropped_records, _is_target_feeder, "dropped")

    feeder_agg = LevelAggregation(
        level_name=f"Feeder ({target_feeder})",
        existing_kw=f_ex_kw,
        existing_count=f_ex_n,
        queued_active_kw=f_q_kw,
        queued_active_count=f_q_n,
        suspended_kw=f_s_kw,
        suspended_count=f_s_n,
        dropped_kw=f_d_kw,
        dropped_count=f_d_n,
        proposed_kw=round(proposed_kw, 6),
    )

    other_in_queue = any(
        r.bank == target_bank and r.feeder != target_feeder for r in clean.valid_records
    )
    if other_in_queue:
        b_ex_kw, b_ex_n = _sum_bucket(clean.valid_records, _is_target_bank, "existing")
        b_q_kw, b_q_n = _sum_bucket(clean.valid_records, _is_target_bank, "queued")
        b_s_kw, b_s_n = _sum_bucket(clean.valid_records, _is_target_bank, "suspended")
    else:
        b_ex_kw, b_ex_n = round(f_ex_kw + other_feeders_existing_kw, 6), f_ex_n
        b_q_kw, b_q_n = round(f_q_kw + other_feeders_queued_kw, 6), f_q_n
        b_s_kw, b_s_n = f_s_kw, f_s_n
    b_d_kw, b_d_n = _sum_bucket(clean.dropped_records, _is_target_bank, "dropped")

    bank_agg = LevelAggregation(
        level_name=f"Substation Bank ({target_bank})",
        existing_kw=b_ex_kw,
        existing_count=b_ex_n,
        queued_active_kw=b_q_kw,
        queued_active_count=b_q_n,
        suspended_kw=b_s_kw,
        suspended_count=b_s_n,
        dropped_kw=b_d_kw,
        dropped_count=b_d_n,
        proposed_kw=round(proposed_kw, 6),
    )
    return feeder_agg, bank_agg


def _resolve_distance(
    gis_km: float | None,
    lat1: float | None,
    lon1: float | None,
    lat2: float | None,
    lon2: float | None,
) -> DistanceResult:
    if gis_km is not None:
        return DistanceResult(km=round(float(gis_km), 6), method="GIS Circuit")
    if lat1 is not None and lon1 is not None and lat2 is not None and lon2 is not None:
        dist = haversine_km(float(lat1), float(lon1), float(lat2), float(lon2))
        return DistanceResult(
            km=round(dist, 6),
            method="Haversine Straight-Line",
            routing_low_km=round(dist * ROUTING_FACTOR_LOW, 6),
            routing_high_km=round(dist * ROUTING_FACTOR_HIGH, 6),
        )
    return DistanceResult(km=None, method=NOT_AVAILABLE)


def compute_screening_indicators(
    data: dict[str, Any],
    feeder_agg: LevelAggregation,
    bank_agg: LevelAggregation,
) -> ScreeningIndicators:
    """Compute 15% peak screen, DML penetration, bank thermal margin, 1ph current, and BESS load."""
    req = data["request"]
    sub = data["substation"]
    fdr = data["feeder"]
    flags: list[str] = []

    proposed_kw = float(req["proposed_kw_ac"])
    f_peak_kw = (
        float(fdr["peak_load_mw"]) * KW_PER_MW if fdr.get("peak_load_mw") is not None else None
    )
    f_dml_kw = float(fdr["dml_mw"]) * KW_PER_MW if fdr.get("dml_mw") is not None else None
    f_rating_kw = (
        float(fdr["thermal_rating_mva"]) * KW_PER_MW
        if fdr.get("thermal_rating_mva") is not None
        else None
    )

    b_rating_kw = (
        float(sub["rating_mva"]) * KW_PER_MW if sub.get("rating_mva") is not None else None
    )
    b_peak_kw = (
        float(sub["peak_load_mw"]) * KW_PER_MW if sub.get("peak_load_mw") is not None else None
    )
    b_min_kw = float(sub["min_load_mw"]) * KW_PER_MW if sub.get("min_load_mw") is not None else None

    eta_peak_pct: float | None = None
    eta_excl_susp: float | None = None
    exceeds_15: bool | None = None
    if f_peak_kw and f_peak_kw > 0:
        eta_peak_pct = round(feeder_agg.total_with_proposed_kw / f_peak_kw * 100.0, 2)
        excl_kw = feeder_agg.existing_kw + feeder_agg.queued_active_kw + proposed_kw
        eta_excl_susp = round(excl_kw / f_peak_kw * 100.0, 2)
        exceeds_15 = eta_peak_pct > FAST_TRACK_PEAK_PCT
        if exceeds_15:
            flags.append(
                f"Fast Track 15% Peak Screen Exceeded: Aggregate feeder DER + proposed = "
                f"{eta_peak_pct:.2f}% of feeder peak (excl. suspended: {eta_excl_susp:.2f}%). "
                "Likely requires Supplemental Review or System Impact Study (SIS)."
            )

    dml_pct: float | None = None
    if f_dml_kw and f_dml_kw > 0:
        dml_pct = round(feeder_agg.total_with_proposed_kw / f_dml_kw * 100.0, 2)
        if dml_pct > 100.0:
            flags.append(
                f"Daytime Minimum Load (DML) Screen Exceeded: {dml_pct:.2f}% (>100% DML), "
                "indicating reverse power flow risk toward substation."
            )
    else:
        flags.append(
            "Daytime Minimum Load (DML) is Not Readily Available in current utility records; "
            "formal interconnection review may require metered DML data or 15% peak fallback."
        )

    bank_rev_kw: float | None = None
    bank_margin_kw: float | None = None
    bank_rev_loading_pct: float | None = None
    if b_rating_kw is not None and b_min_kw is not None:
        bank_rev_kw = round(bank_agg.total_with_proposed_kw - b_min_kw, 2)
        bank_margin_kw = round(b_rating_kw - bank_rev_kw, 2)
        bank_rev_loading_pct = round(bank_rev_kw / b_rating_kw * 100.0, 2)
        if bank_margin_kw < 0:
            flags.append(
                f"Substation Bank Reverse-Flow Thermal Exceedance: Net reverse flow "
                f"{fmt_power(bank_rev_kw)} exceeds bank rating {fmt_mva(sub['rating_mva'])} "
                f"(margin {fmt_power(bank_margin_kw)}, PF=1.0). "
                "Major substation upgrade likely required."
            )
        elif bank_rev_loading_pct >= 80.0:
            flags.append(
                f"Tight Substation Bank Reverse-Flow Thermal Margin: Net reverse flow reaches "
                f"{bank_rev_loading_pct:.2f}% of bank rating "
                f"(remaining margin {fmt_power(bank_margin_kw)}, PF=1.0)."
            )

    feeder_export_loading_pct = (
        round(feeder_agg.total_with_proposed_kw / f_rating_kw * 100.0, 2)
        if f_rating_kw and f_rating_kw > 0
        else None
    )

    poi_phases = int(fdr["poi_phases"]) if fdr.get("poi_phases") is not None else 3
    v_nom_kv = float(fdr["v_nom_kv"]) if fdr.get("v_nom_kv") is not None else None
    i_1ph: float | None = None
    i_1ph_pct: float | None = None
    requires_3ph = (proposed_kw > SINGLE_PHASE_3PH_THRESHOLD_KW and poi_phases < 3) or (
        int(req.get("requested_phases", 3)) == 3 and poi_phases < 3
    )
    if poi_phases == 1 and v_nom_kv:
        v_ln_kv = v_nom_kv / math.sqrt(3.0)
        i_1ph = round(proposed_kw / v_ln_kv, 2)
        cond_a = fdr.get("poi_conductor_rating_a")
        if cond_a:
            i_1ph_pct = round(i_1ph / float(cond_a) * 100.0, 2)

    dist_sub = _resolve_distance(
        fdr.get("dist_to_sub_km"),
        req.get("lat"),
        req.get("lon"),
        sub.get("lat"),
        sub.get("lon"),
    )
    dist_3ph = _resolve_distance(
        fdr.get("dist_to_3ph_km"),
        req.get("lat"),
        req.get("lon"),
        fdr.get("nearest_3ph_lat"),
        fdr.get("nearest_3ph_lon"),
    )
    if requires_3ph:
        flags.append(
            f"Three-Phase Line Extension Required: POI is currently {poi_phases}-phase while "
            f"proposed capacity is {fmt_power(proposed_kw)} (threshold >50 kW / 3-phase "
            f"requested). Distance to nearest 3-phase trunk: {fmt_distance(dist_3ph)}."
        )

    if fdr.get("in_network_area"):
        flags.append(
            "Secondary Spot / Area Network Prohibition: POI lies within a secondary network "
            "area, where reverse power export is generally prohibited without specialized "
            "network protector upgrades."
        )
    for dev in fdr.get("series_devices", []):
        if "unidirectional" in str(dev).lower():
            flags.append(
                f"Series Unidirectional Device Upgrade Risk: '{dev}' may require bidirectional "
                "control or hardware upgrade to accommodate reverse power flow."
            )
    if dist_sub.km is not None and dist_sub.km > 5.0:
        flags.append(
            f"Long Feeder Voltage-Rise Advisory: POI is {fmt_distance(dist_sub)} from substation; "
            "elevated line impedance increases ANSI C84.1 steady-state and flicker voltage-rise "
            "risk."
        )
    if fdr.get("alternate_feeders"):
        alt_str = ", ".join(str(x) for x in fdr["alternate_feeders"])
        flags.append(f"Alternate Higher-Voltage Feeder Nearby: Consider evaluating {alt_str}.")

    bess_chg_kw = (
        float(req["bess_max_charging_kw"]) if req.get("bess_max_charging_kw") is not None else None
    )
    f_chg_peak = (
        round(f_peak_kw + bess_chg_kw, 2)
        if (bess_chg_kw is not None and f_peak_kw is not None)
        else None
    )
    f_chg_margin = (
        round(f_rating_kw - f_chg_peak, 2)
        if (f_chg_peak is not None and f_rating_kw is not None)
        else None
    )
    b_chg_peak = (
        round(b_peak_kw + bess_chg_kw, 2)
        if (bess_chg_kw is not None and b_peak_kw is not None)
        else None
    )
    b_chg_margin = (
        round(b_rating_kw - b_chg_peak, 2)
        if (b_chg_peak is not None and b_rating_kw is not None)
        else None
    )
    if bess_chg_kw is not None:
        flags.append(
            f"BESS Dual-Mode Assessment: Net AC Export ({fmt_power(proposed_kw)}) and Max "
            f"Charging Demand ({fmt_power(bess_chg_kw)}) evaluated separately; peak+charging "
            f"feeder margin = {fmt_power(f_chg_margin)}, bank margin = {fmt_power(b_chg_margin)}."
        )

    return ScreeningIndicators(
        eta_peak_pct=eta_peak_pct,
        eta_peak_excl_suspended_pct=eta_excl_susp,
        exceeds_15pct_screen=exceeds_15,
        dml_penetration_pct=dml_pct,
        bank_reverse_flow_kw=bank_rev_kw,
        bank_reverse_thermal_margin_kw=bank_margin_kw,
        bank_reverse_loading_pct=bank_rev_loading_pct,
        feeder_export_loading_pct=feeder_export_loading_pct,
        single_phase_current_a=i_1ph,
        single_phase_loading_pct=i_1ph_pct,
        requires_3ph_extension=requires_3ph,
        dist_to_sub=dist_sub,
        dist_to_3ph=dist_3ph,
        bess_charging_kw=bess_chg_kw,
        feeder_charging_peak_kw=f_chg_peak,
        feeder_charging_margin_kw=f_chg_margin,
        bank_charging_peak_kw=b_chg_peak,
        bank_charging_margin_kw=b_chg_margin,
        advisory_flags=flags,
    )


def build_ferc_13_items(
    data: dict[str, Any],
    feeder_agg: LevelAggregation,
    bank_agg: LevelAggregation,
    ind: ScreeningIndicators,
) -> list[dict[str, str]]:
    """Build all 13 statutory disclosure fields per FERC Order 792 / SGIP Sec. 1.2."""
    sub = data["substation"]
    fdr = data["feeder"]
    series_str = (
        "; ".join(fdr.get("series_devices", [])) if fdr.get("series_devices") else NOT_AVAILABLE
    )
    known_c = list(fdr.get("known_constraints", [])) + ind.advisory_flags
    constraints_str = "; ".join(known_c) if known_c else "None identified in current static records"

    susp_note_f = (
        f" (incl. {fmt_power(feeder_agg.suspended_kw)} across "
        f"{feeder_agg.suspended_count} Suspended/On-Hold)"
        if feeder_agg.suspended_count > 0
        else ""
    )
    susp_note_b = (
        f" (incl. {fmt_power(bank_agg.suspended_kw)} across "
        f"{bank_agg.suspended_count} Suspended/On-Hold)"
        if bank_agg.suspended_count > 0
        else ""
    )

    eta_str = f"{ind.eta_peak_pct:.2f}%" if ind.eta_peak_pct is not None else NOT_AVAILABLE
    f_peak_str = (
        fmt_power(fdr["peak_load_mw"] * KW_PER_MW)
        if fdr.get("peak_load_mw") is not None
        else NOT_AVAILABLE
    )
    b_peak_str = (
        fmt_power(sub["peak_load_mw"] * KW_PER_MW)
        if sub.get("peak_load_mw") is not None
        else NOT_AVAILABLE
    )
    f_dml_str = (
        fmt_power(fdr["dml_mw"] * KW_PER_MW) if fdr.get("dml_mw") is not None else NOT_AVAILABLE
    )
    b_min_str = (
        fmt_power(sub["min_load_mw"] * KW_PER_MW)
        if sub.get("min_load_mw") is not None
        else NOT_AVAILABLE
    )
    v_str = (
        f"{fdr['v_nom_kv']:.2f} kV (Line-to-Line)"
        if fdr.get("v_nom_kv") is not None
        else NOT_AVAILABLE
    )
    ph_str = f"{fdr['poi_phases']}-Phase" if fdr.get("poi_phases") is not None else NOT_AVAILABLE
    net_str = (
        "Yes — Secondary Spot/Area Network (Reverse Power Generally Prohibited)"
        if fdr.get("in_network_area")
        else "No — Radial Distribution Circuit"
    )

    return [
        {
            "item": "1",
            "name": "Total Capacity of Substation/Area Bus, Bank or Circuit",
            "value": (
                f"Bank {sub.get('bank_id', NOT_AVAILABLE)}: {fmt_mva(sub.get('rating_mva'))}; "
                f"Feeder {fdr.get('id', NOT_AVAILABLE)}: {fmt_mva(fdr.get('thermal_rating_mva'))}"
            ),
            "source": "Utility Substation & Feeder Asset Ledger",
        },
        {
            "item": "2",
            "name": "Aggregate Existing Generation on Substation/Bank and Circuit",
            "value": (
                f"Feeder: {fmt_power(feeder_agg.existing_kw)} "
                f"({feeder_agg.existing_count} projects); "
                f"Bank: {fmt_power(bank_agg.existing_kw)} ({bank_agg.existing_count} projects)"
            ),
            "source": "Cleaned DER Interconnection Queue (CEII-Redacted)",
        },
        {
            "item": "3",
            "name": "Aggregate Queued Generation on Substation/Bank and Circuit",
            "value": (
                f"Feeder: {fmt_power(feeder_agg.queued_conservative_kw)} "
                f"({feeder_agg.queued_conservative_count} projects){susp_note_f}; "
                f"Bank: {fmt_power(bank_agg.queued_conservative_kw)} "
                f"({bank_agg.queued_conservative_count} projects){susp_note_b}"
            ),
            "source": "Cleaned DER Queue (Withdrawn/Cancelled Excluded; Suspended Split)",
        },
        {
            "item": "4",
            "name": "Available Capacity (Substation/Bank & Feeder Reverse Thermal Margin, PF=1.0)",
            "value": (
                f"Bank Reverse Thermal Margin: {fmt_power(ind.bank_reverse_thermal_margin_kw)} "
                f"(incl. proposed); Feeder Peak-Based 15% Screen Ratio: {eta_str}"
            ),
            "source": "Computed from Static Snapshot (PF=1.0 Approximation)",
        },
        {
            "item": "5",
            "name": "Peak Load (Substation/Bank and Circuit)",
            "value": f"Feeder Peak: {f_peak_str}; Bank Peak: {b_peak_str}",
            "source": "12-Month Historical SCADA / Metered Load Records",
        },
        {
            "item": "6",
            "name": "Minimum Load (Daytime Minimum Load / Bank Minimum Load)",
            "value": f"Feeder DML (10:00–16:00): {f_dml_str}; Bank Min Load: {b_min_str}",
            "source": "12-Month Historical Load Records (No Fabrication)",
        },
        {
            "item": "7",
            "name": "Nominal Distribution Voltage at Proposed POI",
            "value": v_str,
            "source": "GIS Distribution Network Model",
        },
        {
            "item": "8",
            "name": "Number of Phases Available at Proposed POI",
            "value": ph_str,
            "source": "GIS Distribution Network Model",
        },
        {
            "item": "9",
            "name": "Approximate Circuit Distance from Proposed POI to Substation",
            "value": fmt_distance(ind.dist_to_sub),
            "source": f"Spatial Analysis ({ind.dist_to_sub.method})",
        },
        {
            "item": "10",
            "name": "Distance from Proposed POI to Nearest Three-Phase Line",
            "value": fmt_distance(ind.dist_to_3ph),
            "source": f"Spatial Analysis ({ind.dist_to_3ph.method})",
        },
        {
            "item": "11",
            "name": "Series Limiting / Protective / Voltage Regulating Devices",
            "value": series_str,
            "source": "Distribution Protection & Control Ledger (Non-CEII Summary)",
        },
        {
            "item": "12",
            "name": "Secondary Spot Network or Area Network Status",
            "value": net_str,
            "source": "GIS Network Topology Classification",
        },
        {
            "item": "13",
            "name": "Known Constraints, Queued Upgrades, and Preliminary Observations",
            "value": constraints_str,
            "source": "Preliminary Engineering Screening (Advisory Only)",
        },
    ]


def render_preapp_report_markdown(
    data: dict[str, Any],
    clean: QueueCleanSummary,
    feeder_agg: LevelAggregation,
    bank_agg: LevelAggregation,
    ind: ScreeningIndicators,
    ferc_items: list[dict[str, str]],
    snapshot_date: str | None = None,
) -> str:
    """Render statutory Pre-Application Report in Markdown (5 sections + CEII + disclaimer)."""
    req = data["request"]
    sub = data["substation"]
    fdr = data["feeder"]
    snap = snapshot_date or date.today().isoformat()
    eta_str = f"{ind.eta_peak_pct:.2f}%" if ind.eta_peak_pct is not None else NOT_AVAILABLE
    bess_str = (
        fmt_power(ind.bess_charging_kw)
        if ind.bess_charging_kw is not None
        else "N/A (No Storage Charging)"
    )

    lines: list[str] = [
        f"# Pre-Application Capacity Response Report — {req['applicant_ref']}",
        "",
        f"- **Snapshot Date**: {snap}",
        f"- **Applicant Reference**: {req['applicant_ref']}",
        f"- **Proposed POI Coordinates**: ({req['lat']:.4f}, {req['lon']:.4f})",
        f"- **Technology / Proposed Net AC Export**: {req['tech']} — "
        f"{fmt_power(req['proposed_kw_ac'])}",
        f"- **BESS Max Charging Demand**: {bess_str}",
        f"- **Assigned Substation / Bank / Feeder**: {sub['name']} / {sub['bank_id']} / "
        f"{fdr['id']} ({fdr['v_nom_kv']:.2f} kV)",
        "",
        "## Section 1 — Executive Summary & Key Interconnection Indicators",
        "",
        f"Based on static utility records as of {snap}, proposed net AC export of "
        f"{fmt_power(req['proposed_kw_ac'])} at Feeder {fdr['id']} (Substation Bank "
        f"{sub['bank_id']}) results in an aggregate feeder DER penetration of {eta_str} "
        "of feeder peak load (FERC Fast Track threshold: 15.00%) and a substation bank "
        f"reverse-flow thermal margin of {fmt_power(ind.bank_reverse_thermal_margin_kw)} "
        "at PF=1.0.",
        "",
        "## Section 2 — Mandatory Pre-Application Data Table (FERC Order 792 / SGIP Sec. 1.2)",
        "",
        "| Item # | Statutory Disclosure Field | Verified Result (SI & US Customary) "
        "| Source & Currency Note |",
        "|---|---|---|---|",
    ]
    for row in ferc_items:
        lines.append(f"| {row['item']} | {row['name']} | {row['value']} | {row['source']} |")

    lines.extend([
        "",
        "## Section 3 — Feeder & Substation Bank DER Queue Aggregation",
        "",
        "| Hierarchy Level | Existing DER | Active Queued DER | Suspended / On-Hold (Split) "
        "| Total Conservative DER | Proposed Net Export | Total incl. Proposed |",
        "|---|---|---|---|---|---|---|",
        f"| {feeder_agg.level_name} | {fmt_power(feeder_agg.existing_kw)} "
        f"({feeder_agg.existing_count}) | "
        f"{fmt_power(feeder_agg.queued_active_kw)} ({feeder_agg.queued_active_count}) | "
        f"{fmt_power(feeder_agg.suspended_kw)} ({feeder_agg.suspended_count}) | "
        f"{fmt_power(feeder_agg.total_existing_and_queued_kw)} | "
        f"{fmt_power(feeder_agg.proposed_kw)} | "
        f"{fmt_power(feeder_agg.total_with_proposed_kw)} |",
        f"| {bank_agg.level_name} | {fmt_power(bank_agg.existing_kw)} "
        f"({bank_agg.existing_count}) | "
        f"{fmt_power(bank_agg.queued_active_kw)} ({bank_agg.queued_active_count}) | "
        f"{fmt_power(bank_agg.suspended_kw)} ({bank_agg.suspended_count}) | "
        f"{fmt_power(bank_agg.total_existing_and_queued_kw)} | "
        f"{fmt_power(bank_agg.proposed_kw)} | "
        f"{fmt_power(bank_agg.total_with_proposed_kw)} |",
        "",
        f"*Queue Audit Note*: Excluded {bank_agg.dropped_count} Withdrawn/Cancelled/Terminated "
        f"project(s) totaling {fmt_power(bank_agg.dropped_kw)} across Bank {sub['bank_id']} "
        f"(Feeder {fdr['id']}: {feeder_agg.dropped_count} project(s), "
        f"{fmt_power(feeder_agg.dropped_kw)}); deduplicated {len(clean.duplicate_ids)} "
        "duplicate queue row(s). Per FERC CEII (18 CFR § 388.113) and utility customer privacy "
        "rules, only aggregated capacities and project counts are disclosed.",
        "",
        "## Section 4 — Preliminary Engineering Observations & Known Constraints",
        "",
    ])
    for flag in ind.advisory_flags:
        lines.append(f"- {flag}")
    if ind.single_phase_current_a is not None:
        pct_suffix = (
            f" ({ind.single_phase_loading_pct:.2f}% of local conductor rating)."
            if ind.single_phase_loading_pct is not None
            else "."
        )
        lines.append(
            f"- Single-Phase Branch Current Check: Proposed export corresponds to "
            f"{ind.single_phase_current_a:.2f} A at {fdr['v_nom_kv'] / math.sqrt(3.0):.3f} kV L-N"
            f"{pct_suffix}"
        )

    lines.extend([
        "",
        "## Section 5 — Regulatory Disclaimers & Terms of Use",
        "",
        "1. **No Queue Position & No Interconnection Approval**: This Pre-Application Report "
        "is provided strictly for informational purposes under FERC Order 792 / SGIP Section 1.2. "
        "It does **not** establish an interconnection queue position, does **not** constitute "
        "approval or a commitment to interconnect, and does **not** reserve feeder or substation "
        "capacity.",
        f"2. **Static Snapshot Currency**: All figures reflect utility records as of {snap}. "
        "Queue status, system topology, and load conditions change continuously; formal "
        "interconnection eligibility and upgrade costs can only be determined through a formal "
        "Interconnection Request and applicable Fast Track, Supplemental Review, or System "
        "Impact Study (SIS).",
        "3. **Non-Binding Estimates & CEII Compliance**: Distance estimates derived via "
        "Haversine straight-line geometry are subject to field routing factors (typically "
        f"1.2–1.4x). Missing ledger entries are reported honestly as `{NOT_AVAILABLE}`. "
        "Third-party customer identities and Critical Energy Infrastructure Information (CEII) "
        "protection settings have been omitted in accordance with 18 CFR § 388.113.",
    ])
    return "\n".join(lines) + "\n"



def build_t06_default_dag() -> WorkDAG:
    """Construct the canonical 7-node T06 execution DAG."""
    dag = WorkDAG(
        [
            WorkNode("discover_workspace", "Discover T06 input ledger and GIS files", "PLAN", []),
            WorkNode("plan_ferc_matrix", "Plan FERC 13-item matrix and checks", "PLAN", ["discover_workspace"]),
            WorkNode("clean_der_queue", "Clean DER queue and strip third-party names", "WORK", ["plan_ferc_matrix"]),
            WorkNode("aggregate_and_screen", "Aggregate Feeder/Bank DER and run screens", "WORK", ["clean_der_queue"]),
            WorkNode(
                "draft_preapp_report",
                "Render Pre-Application Report and audit CSV",
                "WORK",
                ["aggregate_and_screen"],
            ),
            WorkNode(
                "verify_independent",
                "Run independent zero-delta G1-G7 verification",
                "VERIFY",
                ["draft_preapp_report"],
            ),
            WorkNode("finalize_artifacts", "Finalize validated T06 deliverables", "FINALIZE", ["verify_independent"]),
        ]
    )
    dag.validate_acyclic()
    return dag


def run_t06_pipeline(
    input_json_path: Path,
    output_dir: Path,
    snapshot_date: str | None = None,
    budget_seconds: float = 21600.0,
) -> dict[str, Any]:
    """Run end-to-end T06 calculation and report generation with canonical DAG and BudgetManager."""
    dag: WorkDAG = build_t06_default_dag()
    budget = BudgetManager(total_timeout_s=budget_seconds, split=BudgetSplit())
    assert budget.can_start_work_item(60.0)
    assert not budget.must_enter_finalize()

    dag.mark_running("discover_workspace")
    data: dict[str, Any] = json.loads(input_json_path.read_text(encoding="utf-8"))
    dag.mark_done("discover_workspace", outputs=[str(input_json_path)])

    dag.mark_running("plan_ferc_matrix")
    dag.mark_done("plan_ferc_matrix")

    dag.mark_running("clean_der_queue")
    clean = parse_and_clean_queue(data.get("der_queue", []))
    dag.mark_done("clean_der_queue")

    dag.mark_running("aggregate_and_screen")
    feeder_agg, bank_agg = aggregate_hierarchy(
        clean=clean,
        target_feeder=data["feeder"]["id"],
        target_bank=data["substation"]["bank_id"],
        proposed_kw=float(data["request"]["proposed_kw_ac"]),
        other_feeders_existing_kw=float(
            data["substation"].get("other_feeders_der_existing_kw", 0.0)
        ),
        other_feeders_queued_kw=float(data["substation"].get("other_feeders_der_queued_kw", 0.0)),
    )
    ind = compute_screening_indicators(data, feeder_agg, bank_agg)
    dag.mark_done("aggregate_and_screen")

    dag.mark_running("draft_preapp_report")
    ferc_items = build_ferc_13_items(data, feeder_agg, bank_agg, ind)
    report_md = render_preapp_report_markdown(
        data, clean, feeder_agg, bank_agg, ind, ferc_items, snapshot_date
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "pre_application_report.md"
    audit_csv_path = output_dir / "queue_aggregation_audit.csv"
    summary_json_path = output_dir / "t06_summary.json"

    report_path.write_text(report_md, encoding="utf-8")

    with audit_csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "level",
            "existing_kw",
            "existing_mw",
            "existing_count",
            "queued_active_kw",
            "suspended_kw",
            "queued_conservative_kw",
            "queued_conservative_mw",
            "dropped_kw",
            "dropped_count",
            "proposed_kw",
            "total_with_proposed_kw",
            "total_with_proposed_mw",
        ])
        for agg in (feeder_agg, bank_agg):
            writer.writerow([
                agg.level_name,
                agg.existing_kw,
                round(agg.existing_kw / KW_PER_MW, 6),
                agg.existing_count,
                agg.queued_active_kw,
                agg.suspended_kw,
                agg.queued_conservative_kw,
                round(agg.queued_conservative_kw / KW_PER_MW, 6),
                agg.dropped_kw,
                agg.dropped_count,
                agg.proposed_kw,
                agg.total_with_proposed_kw,
                round(agg.total_with_proposed_kw / KW_PER_MW, 6),
            ])

    summary_payload: dict[str, Any] = {
        "feeder_agg": feeder_agg.__dict__
        | {
            "queued_conservative_kw": feeder_agg.queued_conservative_kw,
            "total_with_proposed_kw": feeder_agg.total_with_proposed_kw,
        },
        "bank_agg": bank_agg.__dict__
        | {
            "queued_conservative_kw": bank_agg.queued_conservative_kw,
            "total_with_proposed_kw": bank_agg.total_with_proposed_kw,
        },
        "indicators": {
            "eta_peak_pct": ind.eta_peak_pct,
            "eta_peak_excl_suspended_pct": ind.eta_peak_excl_suspended_pct,
            "dml_penetration_pct": ind.dml_penetration_pct,
            "bank_reverse_flow_kw": ind.bank_reverse_flow_kw,
            "bank_reverse_thermal_margin_kw": ind.bank_reverse_thermal_margin_kw,
            "bank_reverse_loading_pct": ind.bank_reverse_loading_pct,
            "single_phase_current_a": ind.single_phase_current_a,
            "single_phase_loading_pct": ind.single_phase_loading_pct,
            "requires_3ph_extension": ind.requires_3ph_extension,
            "bess_charging_kw": ind.bess_charging_kw,
        },
        "duplicate_ids": clean.duplicate_ids,
        "stripped_third_party_names": sorted(clean.stripped_third_party_names),
        "ferc_item_count": len(ferc_items),
    }
    summary_json_path.write_text(json.dumps(summary_payload, indent=2), encoding="utf-8")
    dag.mark_done(
        "draft_preapp_report",
        outputs=[str(report_path), str(audit_csv_path), str(summary_json_path)],
    )
    return summary_payload
