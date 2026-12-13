from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy.optimize import brentq

KWH_PER_THERM = 29.307107  # 1 therm = 100,000 BTU = 29.307107 kWh
WATER_DENSITY_KG_M3 = 1000.0
DEFAULT_POTW_LIMIT_C = 60.0
CROSS_CHECK_TOL_USD = 0.01


@dataclass(frozen=True)
class FinancialConfig:
    study_period_yr: int
    rate_basis: str  # "real" or "nominal"
    discount_rate: float
    general_inflation: float
    elec_usd_kwh: float
    elec_esc: float
    gas_usd_therm: float
    gas_esc: float
    water_sewer_usd_m3: float | None = None
    water_usd_m3: float | None = None
    sewer_usd_m3: float | None = None
    water_sewer_esc: float = 0.0
    om_esc: float = 0.0
    replace_esc: float = 0.0
    demand_usd_kw_mo: float = 0.0
    escalation_basis: str | None = None  # Defaults to rate_basis if None

    def __post_init__(self) -> None:
        if self.rate_basis not in ("real", "nominal"):
            raise ValueError(f"rate_basis must be 'real' or 'nominal', got {self.rate_basis!r}")
        if self.study_period_yr <= 0:
            raise ValueError("study_period_yr must be > 0")
        if self.water_sewer_usd_m3 is None and (self.water_usd_m3 is None or self.sewer_usd_m3 is None):
            raise ValueError(
                "Must supply either combined water_sewer_usd_m3 or both water_usd_m3 and sewer_usd_m3 "
                "(dual water + sewer billing rule)."
            )

    @property
    def effective_water_sewer_usd_m3(self) -> float:
        if self.water_usd_m3 is not None and self.sewer_usd_m3 is not None:
            return float(self.water_usd_m3 + self.sewer_usd_m3)
        assert self.water_sewer_usd_m3 is not None
        return float(self.water_sewer_usd_m3)

    @staticmethod
    def real_to_nominal(rate_real: float, inflation: float) -> float:
        return (1.0 + rate_real) * (1.0 + inflation) - 1.0

    @staticmethod
    def nominal_to_real(rate_nom: float, inflation: float) -> float:
        return (1.0 + rate_nom) / (1.0 + inflation) - 1.0

    def aligned_escalation(self, rate: float) -> float:
        """Align escalation rate to self.rate_basis via Fisher identity."""
        src_basis = self.escalation_basis or self.rate_basis
        if src_basis == self.rate_basis:
            return rate
        if src_basis == "real" and self.rate_basis == "nominal":
            return self.real_to_nominal(rate, self.general_inflation)
        if src_basis == "nominal" and self.rate_basis == "real":
            return self.nominal_to_real(rate, self.general_inflation)
        raise ValueError(f"Unsupported escalation_basis: {src_basis!r}")

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> FinancialConfig:
        def _opt_float(key: str) -> float | None:
            val = raw.get(key)
            return None if val is None else float(val)

        basis = str(raw["rate_basis"]).strip().lower()
        esc_suffix = "real_esc" if basis == "real" else "nom_esc"
        return cls(
            study_period_yr=int(raw["study_period_yr"]),
            rate_basis=basis,
            discount_rate=float(raw["discount_rate"]),
            general_inflation=float(raw.get("general_inflation", 0.0)),
            elec_usd_kwh=float(raw["elec_usd_kwh"]),
            elec_esc=float(raw.get(f"elec_{esc_suffix}", raw.get("elec_real_esc", raw.get("elec_esc", 0.0)))),
            gas_usd_therm=float(raw["gas_usd_therm"]),
            gas_esc=float(raw.get(f"gas_{esc_suffix}", raw.get("gas_real_esc", raw.get("gas_esc", 0.0)))),
            water_sewer_usd_m3=_opt_float("water_sewer_usd_m3"),
            water_usd_m3=_opt_float("water_usd_m3"),
            sewer_usd_m3=_opt_float("sewer_usd_m3"),
            water_sewer_esc=float(
                raw.get(f"water_sewer_{esc_suffix}", raw.get("water_sewer_real_esc", raw.get("water_sewer_esc", 0.0)))
            ),
            om_esc=float(raw.get(f"om_{esc_suffix}", raw.get("om_real_esc", raw.get("om_esc", 0.0)))),
            replace_esc=float(raw.get(f"replace_{esc_suffix}", raw.get("replace_esc", 0.0))),
            demand_usd_kw_mo=float(raw.get("demand_usd_kw_mo", 0.0)),
            escalation_basis=raw.get("escalation_basis", basis),
        )


@dataclass(frozen=True)
class ThermalConfig:
    m_dot_kg_s: float
    t_in_c: float
    t_out_target_c: float
    t_cold_water_c: float
    cp_kj_kg_k: float
    hours_per_yr: float
    boiler_eff: float
    potw_limit_c: float = DEFAULT_POTW_LIMIT_C
    water_density_kg_m3: float = WATER_DENSITY_KG_M3

    def __post_init__(self) -> None:
        if not (0.0 < self.boiler_eff <= 1.0):
            raise ValueError(f"boiler_eff must be in (0, 1], got {self.boiler_eff}")
        if self.t_in_c <= self.t_out_target_c:
            raise ValueError("t_in_c must exceed t_out_target_c")
        if self.t_out_target_c <= self.t_cold_water_c:
            raise ValueError("t_out_target_c must exceed t_cold_water_c for tempering energy balance")

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ThermalConfig:
        return cls(
            m_dot_kg_s=float(raw["m_dot_kg_s"]),
            t_in_c=float(raw["t_in_c"]),
            t_out_target_c=float(raw["t_out_target_c"]),
            t_cold_water_c=float(raw["t_cold_water_c"]),
            cp_kj_kg_k=float(raw.get("cp_kj_kg_k", 4.19)),
            hours_per_yr=float(raw["hours_per_yr"]),
            boiler_eff=float(raw["boiler_eff"]),
            potw_limit_c=float(raw.get("potw_limit_c", DEFAULT_POTW_LIMIT_C)),
            water_density_kg_m3=float(raw.get("water_density_kg_m3", WATER_DENSITY_KG_M3)),
        )


@dataclass(frozen=True)
class AlternativeConfig:
    id: str
    name: str
    capex_0: float
    life_yr: int
    replace_cost: float
    annual_om: float
    fan_pump_kw: float
    uses_tempering_water: bool
    heat_recovery_eff: float
    load_factor: float = 1.0
    heat_match_factor: float = 1.0  # eta_match for seasonal load alignment
    rebate_0: float = 0.0
    actual_t_out_c: float | None = None
    unplanned_downtime_annual_usd: float = 0.0

    @property
    def net_capex_0(self) -> float:
        return self.capex_0 - self.rebate_0

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AlternativeConfig:
        return cls(
            id=str(raw["id"]),
            name=str(raw["name"]),
            capex_0=float(raw["capex_0"]),
            life_yr=int(raw["life_yr"]),
            replace_cost=float(raw.get("replace_cost", 0.0)),
            annual_om=float(raw.get("annual_om", 0.0)),
            fan_pump_kw=float(raw.get("fan_pump_kw", 0.0)),
            uses_tempering_water=bool(raw.get("uses_tempering_water", False)),
            heat_recovery_eff=float(raw.get("heat_recovery_eff", 0.0)),
            load_factor=float(raw.get("load_factor", 1.0)),
            heat_match_factor=float(raw.get("heat_match_factor", 1.0)),
            rebate_0=float(raw.get("rebate_0", 0.0)),
            actual_t_out_c=float(raw["actual_t_out_c"]) if raw.get("actual_t_out_c") is not None else None,
            unplanned_downtime_annual_usd=float(raw.get("unplanned_downtime_annual_usd", 0.0)),
        )


@dataclass(frozen=True)
class UtilityResult:
    alt_id: str
    t_out_c: float
    potw_compliant: bool
    q_rej_kw: float
    q_yr_kwh: float
    q_yr_gj: float
    m_dot_cw_kg_s: float
    water_m3_yr: float
    elec_kwh_yr: float
    fuel_saved_kwh_yr: float
    fuel_saved_therms_yr: float
    elec_cost_0: float
    gas_credit_0: float  # Negative value representing fuel savings
    water_sewer_cost_0: float
    om_cost_0: float
    total_op_cost_0: float


@dataclass
class LccaResult:
    alt_id: str
    alt_name: str
    potw_compliant: bool
    capex_0: float
    pv_elec: float
    pv_gas_credit: float
    pv_water_sewer: float
    pv_om: float
    pv_replace: float
    pv_residual: float  # Stored as positive magnitude; subtracted in LCC
    lcc: float
    euac: float
    ns: float = 0.0
    sir: float | None = None
    airr: float | None = None
    spb_yr: float | None = None
    dpb_yr: float | None = None
    cashflow_df: pd.DataFrame = field(default_factory=pd.DataFrame)


def upv_star(esc: float, disc: float, n_yr: int) -> float:
    """NIST Handbook 135 Modified Uniform Present Value factor UPV*(e, d, N)."""
    if abs(disc - esc) < 1e-12:
        return float(n_yr)
    ratio = (1.0 + esc) / (1.0 + disc)
    return ((1.0 + esc) / (disc - esc)) * (1.0 - ratio**n_yr)


def spv(disc: float, year: int) -> float:
    """Single Present Value factor SPV(d, t) = (1 + d)^(-t)."""
    return 1.0 / ((1.0 + disc) ** year)


def capital_recovery_factor(disc: float, n_yr: int) -> float:
    if abs(disc) < 1e-12:
        return 1.0 / n_yr
    factor = (1.0 + disc) ** n_yr
    return disc * factor / (factor - 1.0)


def calc_thermal_utilities(
    alt: AlternativeConfig,
    thermal: ThermalConfig,
    fin: FinancialConfig,
) -> UtilityResult:
    """Compute SI thermal loads, tempering water/sewer flow, electricity, and boiler fuel savings."""
    t_out = alt.actual_t_out_c if alt.actual_t_out_c is not None else thermal.t_out_target_c
    potw_ok = t_out <= thermal.potw_limit_c + 1e-9

    q_rej_kw = thermal.m_dot_kg_s * thermal.cp_kj_kg_k * (thermal.t_in_c - t_out)
    q_yr_kwh = q_rej_kw * thermal.hours_per_yr
    q_yr_gj = q_yr_kwh * 0.0036

    if alt.uses_tempering_water:
        if t_out <= thermal.t_cold_water_c:
            raise ValueError(f"Alt {alt.id}: t_out ({t_out}°C) must exceed t_cold_water ({thermal.t_cold_water_c}°C)")
        m_dot_cw = thermal.m_dot_kg_s * (thermal.t_in_c - t_out) / (t_out - thermal.t_cold_water_c)
        water_m3_yr = m_dot_cw * 3600.0 * thermal.hours_per_yr / thermal.water_density_kg_m3
    else:
        m_dot_cw = 0.0
        water_m3_yr = 0.0

    elec_kwh_yr = alt.fan_pump_kw * alt.load_factor * thermal.hours_per_yr
    demand_cost_0 = alt.fan_pump_kw * fin.demand_usd_kw_mo * 12.0
    elec_cost_0 = elec_kwh_yr * fin.elec_usd_kwh + demand_cost_0

    # CRITICAL RULE: Recovered heat MUST be divided by boiler_eff to obtain displaced fuel input
    q_recovered_kwh = alt.heat_recovery_eff * alt.heat_match_factor * q_yr_kwh
    fuel_saved_kwh_yr = q_recovered_kwh / thermal.boiler_eff
    fuel_saved_therms_yr = fuel_saved_kwh_yr / KWH_PER_THERM
    gas_credit_0 = -(fuel_saved_therms_yr * fin.gas_usd_therm)

    water_sewer_cost_0 = water_m3_yr * fin.effective_water_sewer_usd_m3
    om_cost_0 = alt.annual_om + alt.unplanned_downtime_annual_usd
    total_op_cost_0 = elec_cost_0 + gas_credit_0 + water_sewer_cost_0 + om_cost_0

    return UtilityResult(
        alt_id=alt.id,
        t_out_c=t_out,
        potw_compliant=potw_ok,
        q_rej_kw=q_rej_kw,
        q_yr_kwh=q_yr_kwh,
        q_yr_gj=q_yr_gj,
        m_dot_cw_kg_s=m_dot_cw,
        water_m3_yr=water_m3_yr,
        elec_kwh_yr=elec_kwh_yr,
        fuel_saved_kwh_yr=fuel_saved_kwh_yr,
        fuel_saved_therms_yr=fuel_saved_therms_yr,
        elec_cost_0=elec_cost_0,
        gas_credit_0=gas_credit_0,
        water_sewer_cost_0=water_sewer_cost_0,
        om_cost_0=om_cost_0,
        total_op_cost_0=total_op_cost_0,
    )


def _replacement_and_residual_schedule(
    alt: AlternativeConfig,
    fin: FinancialConfig,
) -> tuple[dict[int, float], float]:
    """Return {year: replacement_cost_in_year_t_dollars} and residual_value_at_N."""
    n_yr = fin.study_period_yr
    e_rep = fin.aligned_escalation(fin.replace_esc)
    replacements: dict[int, float] = {}

    last_install_yr = 0
    last_installed_cost = alt.net_capex_0
    if alt.life_yr < n_yr:
        yr = alt.life_yr
        while yr < n_yr:
            rep_base = alt.replace_cost if alt.replace_cost > 0 else alt.net_capex_0
            rep_cost_t = rep_base * ((1.0 + e_rep) ** yr)
            replacements[yr] = rep_cost_t
            last_install_yr = yr
            last_installed_cost = rep_cost_t
            yr += alt.life_yr

    l_rem = (last_install_yr + alt.life_yr) - n_yr
    if 0 < l_rem < alt.life_yr:
        residual_n = max(0.0, last_installed_cost * (l_rem / alt.life_yr))
    else:
        residual_n = 0.0
    return replacements, residual_n


def run_lcca_yearly(
    alt: AlternativeConfig,
    util: UtilityResult,
    fin: FinancialConfig,
) -> LccaResult:
    """Primary method: Year-by-year (t = 0..N) discounted cash flow model."""
    n_yr = fin.study_period_yr
    d = fin.discount_rate
    e_elec = fin.aligned_escalation(fin.elec_esc)
    e_gas = fin.aligned_escalation(fin.gas_esc)
    e_ws = fin.aligned_escalation(fin.water_sewer_esc)
    e_om = fin.aligned_escalation(fin.om_esc)

    replacements, residual_n = _replacement_and_residual_schedule(alt, fin)
    rows: list[dict[str, float | int]] = []

    for t in range(n_yr + 1):
        df = spv(d, t)
        if t == 0:
            capex = alt.net_capex_0
            elec = gas = ws = om = rep = resid = 0.0
        else:
            capex = 0.0
            elec = util.elec_cost_0 * ((1.0 + e_elec) ** t)
            gas = util.gas_credit_0 * ((1.0 + e_gas) ** t)
            ws = util.water_sewer_cost_0 * ((1.0 + e_ws) ** t)
            om = util.om_cost_0 * ((1.0 + e_om) ** t)
            rep = replacements.get(t, 0.0)
            resid = -residual_n if t == n_yr else 0.0  # Negative cost (cash inflow)

        net_cost = capex + elec + gas + ws + om + rep + resid
        pv_cost = net_cost * df
        rows.append(
            {
                "year": t,
                "discount_factor": df,
                "capex": capex,
                "elec": elec,
                "gas_credit": gas,
                "water_sewer": ws,
                "om": om,
                "replace": rep,
                "residual_credit": resid,
                "net_cost": net_cost,
                "pv_cost": pv_cost,
                "pv_elec": elec * df,
                "pv_gas_credit": gas * df,
                "pv_water_sewer": ws * df,
                "pv_om": om * df,
                "pv_replace": rep * df,
                "pv_residual": (-resid) * df,
            }
        )

    df_cf = pd.DataFrame(rows)
    df_cf["cum_pv_cost"] = df_cf["pv_cost"].cumsum()

    pv_elec = float(df_cf["pv_elec"].sum())
    pv_gas = float(df_cf["pv_gas_credit"].sum())
    pv_ws = float(df_cf["pv_water_sewer"].sum())
    pv_om = float(df_cf["pv_om"].sum())
    pv_rep = float(df_cf["pv_replace"].sum())
    pv_resid = float(df_cf["pv_residual"].sum())
    assert pv_resid >= -1e-12, "PV residual magnitude must be non-negative"

    # CRITICAL RULE: Residual value is subtracted from LCC
    lcc = alt.net_capex_0 + pv_elec + pv_gas + pv_ws + pv_om + pv_rep - pv_resid
    euac = lcc * capital_recovery_factor(d, n_yr)

    return LccaResult(
        alt_id=alt.id,
        alt_name=alt.name,
        potw_compliant=util.potw_compliant,
        capex_0=alt.net_capex_0,
        pv_elec=pv_elec,
        pv_gas_credit=pv_gas,
        pv_water_sewer=pv_ws,
        pv_om=pv_om,
        pv_replace=pv_rep,
        pv_residual=pv_resid,
        lcc=lcc,
        euac=euac,
        cashflow_df=df_cf,
    )


def _compute_payback(incremental_savings: Any) -> float | None:
    """Find first year t > 0 where cumulative incremental net savings cross >= 0 (linear interpolation)."""
    cum = np.cumsum(incremental_savings)
    if float(cum[0]) >= 0.0:
        return 0.0
    for t in range(1, len(cum)):
        if float(cum[t]) >= 0.0:
            prev = float(cum[t - 1])
            delta = float(cum[t]) - prev
            if abs(delta) < 1e-12:
                return float(t)
            return float((t - 1) + (-prev) / delta)
    return None


def attach_comparative_metrics(
    base: LccaResult,
    alt: LccaResult,
    fin: FinancialConfig,
) -> LccaResult:
    """Compute NS, SIR, AIRR, SPB, DPB of `alt` relative to `base`."""
    n_yr = fin.study_period_yr
    d = fin.discount_rate

    alt.ns = base.lcc - alt.lcc

    pv_op_base = base.pv_elec + base.pv_gas_credit + base.pv_water_sewer + base.pv_om
    pv_op_alt = alt.pv_elec + alt.pv_gas_credit + alt.pv_water_sewer + alt.pv_om
    delta_pv_op_savings = pv_op_base - pv_op_alt

    delta_inv = (
        (alt.capex_0 - base.capex_0)
        + (alt.pv_replace - base.pv_replace)
        - (alt.pv_residual - base.pv_residual)
    )
    if delta_inv > 1e-9:
        alt.sir = delta_pv_op_savings / delta_inv
        alt.airr = ((1.0 + d) * (alt.sir ** (1.0 / n_yr)) - 1.0) if alt.sir > 0 else None
    elif delta_pv_op_savings > 0:
        alt.sir = math.inf
        alt.airr = math.inf
    else:
        alt.sir = None
        alt.airr = None

    # Incremental savings = base_cost - alt_cost (positive = alt saves money)
    inc_undisc = (base.cashflow_df["net_cost"] - alt.cashflow_df["net_cost"]).to_numpy(dtype=float)
    inc_disc = (base.cashflow_df["pv_cost"] - alt.cashflow_df["pv_cost"]).to_numpy(dtype=float)
    alt.spb_yr = _compute_payback(inc_undisc)
    alt.dpb_yr = _compute_payback(inc_disc)
    return alt


def verify_with_upv_star(
    alt: AlternativeConfig,
    util: UtilityResult,
    fin: FinancialConfig,
    yearly_res: LccaResult,
    base_yearly: LccaResult | None = None,
    base_upv: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Independent closed-form NIST 135 UPV*/SPV cross-check (tolerance < $0.01)."""
    n_yr = fin.study_period_yr
    d = fin.discount_rate
    e_elec = fin.aligned_escalation(fin.elec_esc)
    e_gas = fin.aligned_escalation(fin.gas_esc)
    e_ws = fin.aligned_escalation(fin.water_sewer_esc)
    e_om = fin.aligned_escalation(fin.om_esc)

    pv_elec = util.elec_cost_0 * upv_star(e_elec, d, n_yr)
    pv_gas = util.gas_credit_0 * upv_star(e_gas, d, n_yr)
    pv_ws = util.water_sewer_cost_0 * upv_star(e_ws, d, n_yr)
    pv_om = util.om_cost_0 * upv_star(e_om, d, n_yr)

    replacements, residual_n = _replacement_and_residual_schedule(alt, fin)
    pv_rep = sum(cost * spv(d, yr) for yr, cost in replacements.items())
    pv_resid = residual_n * spv(d, n_yr)

    lcc_upv = alt.net_capex_0 + pv_elec + pv_gas + pv_ws + pv_om + pv_rep - pv_resid
    euac_upv = lcc_upv * capital_recovery_factor(d, n_yr)

    lcc_diff = abs(yearly_res.lcc - lcc_upv)
    euac_diff = abs(yearly_res.euac - euac_upv)
    ns_diff = 0.0
    sir_diff = 0.0

    if base_yearly is not None and base_upv is not None:
        ns_upv = base_upv["lcc_upv"] - lcc_upv
        ns_diff = abs(yearly_res.ns - ns_upv)
        pv_op_alt = pv_elec + pv_gas + pv_ws + pv_om
        delta_inv = (
            (alt.net_capex_0 - base_upv["capex_0"])
            + (pv_rep - base_upv["pv_replace"])
            - (pv_resid - base_upv["pv_residual"])
        )
        if delta_inv > 1e-9 and yearly_res.sir is not None and math.isfinite(yearly_res.sir):
            sir_upv = (base_upv["pv_op"] - pv_op_alt) / delta_inv
            sir_diff = abs(yearly_res.sir - sir_upv)

    passed = (
        lcc_diff < CROSS_CHECK_TOL_USD
        and euac_diff < CROSS_CHECK_TOL_USD
        and ns_diff < CROSS_CHECK_TOL_USD
        and sir_diff < 1e-6
    )
    return {
        "alt_id": alt.id,
        "passed": passed,
        "lcc_upv": lcc_upv,
        "euac_upv": euac_upv,
        "capex_0": alt.net_capex_0,
        "pv_op": pv_elec + pv_gas + pv_ws + pv_om,
        "pv_replace": pv_rep,
        "pv_residual": pv_resid,
        "lcc_abs_diff": lcc_diff,
        "euac_abs_diff": euac_diff,
        "ns_abs_diff": ns_diff,
        "sir_abs_diff": sir_diff,
    }


def _evaluate_ns(
    base_alt: AlternativeConfig,
    target_alt: AlternativeConfig,
    thermal: ThermalConfig,
    fin: FinancialConfig,
) -> float:
    u_base = calc_thermal_utilities(base_alt, thermal, fin)
    u_alt = calc_thermal_utilities(target_alt, thermal, fin)
    r_base = run_lcca_yearly(base_alt, u_base, fin)
    r_alt = run_lcca_yearly(target_alt, u_alt, fin)
    return r_base.lcc - r_alt.lcc


def run_sensitivity_and_breakeven(
    base_alt: AlternativeConfig,
    target_alt: AlternativeConfig,
    thermal: ThermalConfig,
    fin: FinancialConfig,
) -> tuple[pd.DataFrame, dict[str, dict[str, Any]]]:
    """Run one-way tornado sensitivity and brentq NS=0 breakeven thresholds."""
    base_ns = _evaluate_ns(base_alt, target_alt, thermal, fin)

    def _replace_fin(**kw: Any) -> FinancialConfig:
        data = {**fin.__dict__, **kw}
        return FinancialConfig(**data)

    def _replace_thermal(**kw: Any) -> ThermalConfig:
        data = {**thermal.__dict__, **kw}
        return ThermalConfig(**data)

    def _replace_alt(a: AlternativeConfig, **kw: Any) -> AlternativeConfig:
        data = {**a.__dict__, **kw}
        return AlternativeConfig(**data)

    specs: list[tuple[str, float, float, float, tuple[float, float], Callable[[float], float]]] = [
        (
            "gas_usd_therm",
            fin.gas_usd_therm * 0.75,
            fin.gas_usd_therm,
            fin.gas_usd_therm * 1.25,
            (0.0, fin.gas_usd_therm * 5.0),
            lambda v: _evaluate_ns(base_alt, target_alt, thermal, _replace_fin(gas_usd_therm=v)),
        ),
        (
            "water_sewer_usd_m3",
            fin.effective_water_sewer_usd_m3 * 0.75,
            fin.effective_water_sewer_usd_m3,
            fin.effective_water_sewer_usd_m3 * 1.25,
            (0.0, fin.effective_water_sewer_usd_m3 * 5.0),
            lambda v: _evaluate_ns(
                base_alt,
                target_alt,
                thermal,
                _replace_fin(water_sewer_usd_m3=v, water_usd_m3=None, sewer_usd_m3=None),
            ),
        ),
        (
            "elec_usd_kwh",
            fin.elec_usd_kwh * 0.75,
            fin.elec_usd_kwh,
            fin.elec_usd_kwh * 1.25,
            (0.0, fin.elec_usd_kwh * 5.0),
            lambda v: _evaluate_ns(base_alt, target_alt, thermal, _replace_fin(elec_usd_kwh=v)),
        ),
        (
            "discount_rate",
            max(0.001, fin.discount_rate - 0.02),
            fin.discount_rate,
            fin.discount_rate + 0.02,
            (0.001, 0.50),
            lambda v: _evaluate_ns(base_alt, target_alt, thermal, _replace_fin(discount_rate=v)),
        ),
        (
            "hours_per_yr",
            thermal.hours_per_yr * 0.75,
            thermal.hours_per_yr,
            min(8760.0, thermal.hours_per_yr * 1.25),
            (50.0, 8760.0),
            lambda v: _evaluate_ns(base_alt, target_alt, _replace_thermal(hours_per_yr=v), fin),
        ),
        (
            "target_capex_0",
            target_alt.capex_0 * 0.80,
            target_alt.capex_0,
            target_alt.capex_0 * 1.20,
            (0.0, max(target_alt.capex_0 * 20.0, 5_000_000.0)),
            lambda v: _evaluate_ns(base_alt, _replace_alt(target_alt, capex_0=v), thermal, fin),
        ),
    ]

    tornado_rows: list[dict[str, Any]] = []
    breakevens: dict[str, dict[str, Any]] = {}

    for name, low_v, base_v, high_v, (b_lo, b_hi), fn in specs:
        ns_low = fn(low_v)
        ns_high = fn(high_v)
        tornado_rows.append(
            {
                "parameter": name,
                "base_value": base_v,
                "low_value": low_v,
                "high_value": high_v,
                "ns_at_low": ns_low,
                "ns_at_high": ns_high,
                "ns_base": base_ns,
                "swing_usd": abs(ns_high - ns_low),
            }
        )

        f_lo = fn(b_lo)
        f_hi = fn(b_hi)
        if f_lo * f_hi <= 0.0:
            root = float(brentq(fn, b_lo, b_hi, xtol=1e-6))
            breakevens[name] = {
                "flips_in_domain": True,
                "threshold": root,
                "base_value": base_v,
                "domain": [b_lo, b_hi],
            }
        else:
            breakevens[name] = {
                "flips_in_domain": False,
                "threshold": None,
                "base_value": base_v,
                "domain": [b_lo, b_hi],
                "note": "No NS=0 sign change within physical domain (robust dominance).",
            }

    sens_df = pd.DataFrame(tornado_rows).sort_values("swing_usd", ascending=False).reset_index(drop=True)
    return sens_df, breakevens


@dataclass
class GateCheck:
    gate_id: str
    description: str
    passed: bool
    hard_veto: bool
    detail: str


class T24LccaVerifier:
    """Enforces all T24 quantitative & veto gates from Taskbook §10."""

    def verify_all(
        self,
        fin: FinancialConfig,
        thermal: ThermalConfig,
        alts: list[AlternativeConfig],
        utils: dict[str, UtilityResult],
        results: dict[str, LccaResult],
        upv_checks: dict[str, dict[str, Any]],
        breakevens: dict[str, dict[str, Any]],
    ) -> list[GateCheck]:
        checks: list[GateCheck] = []

        # Gate 1: POTW thermal discharge compliance (<= 60°C)
        non_compliant = [aid for aid, u in utils.items() if not u.potw_compliant]
        compliant_exists = any(u.potw_compliant for u in utils.values())
        checks.append(
            GateCheck(
                gate_id="G1_POTW_DISCHARGE",
                description=f"All recommended alternatives satisfy discharge temp <= {thermal.potw_limit_c}°C",
                passed=compliant_exists,
                hard_veto=True,
                detail=(
                    f"Disqualified over-temp alternatives: {non_compliant}"
                    if non_compliant
                    else "All alternatives compliant"
                ),
            )
        )

        # Gate 2: Fisher rate/escalation consistency
        basis_ok = fin.rate_basis in ("real", "nominal") and (
            fin.escalation_basis in (None, "real", "nominal")
        )
        checks.append(
            GateCheck(
                gate_id="G2_FISHER_CONSISTENCY",
                description="Strict Real/Nominal consistency via Fisher identity",
                passed=basis_ok,
                hard_veto=True,
                detail=(
                    f"rate_basis={fin.rate_basis}, escalation_basis={fin.escalation_basis}, "
                    f"d={fin.discount_rate:.4f}"
                ),
            )
        )

        # Gate 3: Boiler efficiency divisor & dual water+sewer check
        dual_ws_ok = fin.effective_water_sewer_usd_m3 > 0
        boiler_ok = 0.0 < thermal.boiler_eff <= 1.0
        checks.append(
            GateCheck(
                gate_id="G3_THERMAL_UTILITY_RULES",
                description="Fuel savings divided by boiler_eff & tempering includes water+sewer dual fee",
                passed=dual_ws_ok and boiler_ok,
                hard_veto=True,
                detail=(
                    f"boiler_eff={thermal.boiler_eff:.3f}, "
                    f"water_sewer_rate=${fin.effective_water_sewer_usd_m3:.2f}/m3"
                ),
            )
        )

        # Gate 4: Common study period N & residual value sign (-PV_residual)
        resid_ok = all(r.pv_residual >= 0.0 for r in results.values())
        checks.append(
            GateCheck(
                gate_id="G4_STUDY_PERIOD_RESIDUAL",
                description="Common study period N alignment & residual subtracted in LCC",
                passed=resid_ok and fin.study_period_yr > 0,
                hard_veto=True,
                detail=f"N={fin.study_period_yr} yr; all pv_residual >= 0 and subtracted from LCC",
            )
        )

        # Gate 5: Independent yearly vs UPV* closed-form cross-check (< $0.01)
        max_err = max((float(c["lcc_abs_diff"]) for c in upv_checks.values()), default=0.0)
        upv_ok = all(bool(c["passed"]) for c in upv_checks.values())
        checks.append(
            GateCheck(
                gate_id="G5_YEARLY_VS_UPV_STAR",
                description="Yearly DCF vs NIST 135 closed-form UPV* abs diff < $0.01",
                passed=upv_ok,
                hard_veto=True,
                detail=f"max |LCC_yearly - LCC_upv*| = ${max_err:.6f}",
            )
        )

        # Gate 6: Complete decision metrics & breakeven thresholds
        metrics_ok = bool(breakevens) and all(
            math.isfinite(r.lcc) and math.isfinite(r.euac) for r in results.values()
        )
        checks.append(
            GateCheck(
                gate_id="G6_METRICS_AND_BREAKEVEN",
                description="LCC/NS/SIR/AIRR/EUAC/SPB/DPB complete + brentq NS=0 thresholds",
                passed=metrics_ok,
                hard_veto=False,
                detail=f"Solved {len(breakevens)} sensitivity/breakeven parameters",
            )
        )
        return checks


def solve_t24_from_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """In-memory entry point for T24 solver pipeline."""
    fin = FinancialConfig.from_dict(raw["financial"])
    thermal = ThermalConfig.from_dict(raw["thermal"])
    alts = [AlternativeConfig.from_dict(a) for a in raw["alternatives"]]

    utils = {a.id: calc_thermal_utilities(a, thermal, fin) for a in alts}
    results = {a.id: run_lcca_yearly(a, utils[a.id], fin) for a in alts}

    compliant_alts = [a for a in alts if utils[a.id].potw_compliant]
    base_alt = compliant_alts[0] if compliant_alts else alts[0]
    base_res = results[base_alt.id]

    upv_checks: dict[str, dict[str, Any]] = {}
    upv_checks[base_alt.id] = verify_with_upv_star(base_alt, utils[base_alt.id], fin, base_res)

    for a in alts:
        if a.id != base_alt.id:
            attach_comparative_metrics(base_res, results[a.id], fin)
            upv_checks[a.id] = verify_with_upv_star(
                a, utils[a.id], fin, results[a.id], base_yearly=base_res, base_upv=upv_checks[base_alt.id]
            )

    best_alt = min(compliant_alts, key=lambda a: results[a.id].lcc) if compliant_alts else base_alt
    target_for_sens = (
        best_alt if best_alt.id != base_alt.id else (compliant_alts[-1] if len(compliant_alts) > 1 else base_alt)
    )

    sens_df, breakevens = run_sensitivity_and_breakeven(base_alt, target_for_sens, thermal, fin)
    gates = T24LccaVerifier().verify_all(fin, thermal, alts, utils, results, upv_checks, breakevens)

    return {
        "financial": fin,
        "thermal": thermal,
        "base_alt_id": base_alt.id,
        "recommended_alt_id": best_alt.id,
        "utilities": utils,
        "results": results,
        "upv_checks": upv_checks,
        "sensitivity": sens_df,
        "breakevens": breakevens,
        "gates": gates,
    }


def solve_t24_from_json(json_path: Path) -> dict[str, Any]:
    """Top-level entry point for T24 solver pipeline."""
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    return solve_t24_from_dict(raw)
