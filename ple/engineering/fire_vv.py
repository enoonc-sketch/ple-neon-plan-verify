"""T20 Fire Resistance Validation & Verification (V&V) computation engine.

Implements ASTM E1355, NUREG-1824 / EPRI 1011999 (+ Supp. 1), and
ASTM E119 / ISO 834 quantitative fire-model validation metrics:
  - Time-axis unit normalization and common-grid interpolation
  - Thermocouple detachment / spike anomaly detection with t_valid truncation
  - Strict temperature-rise basis (dT = T - T0; never Kelvin or raw C)
  - Relative peak error, RMSE, NRMSE, Peacock ERD & EPC
  - Failure-time comparison (t_f,E vs t_f,M, dt_f, conservative/non-conservative)
  - NUREG-1824 group bias factor (delta), model relative std (sigma_M),
    corrected prediction mean, and one-sided 95% conservative safety factor
  - Temperature-regime residual diagnostics for physical root-cause analysis
  - Publication-grade validation plots (time-history, 45-deg scatter, residuals)
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import pandas as pd

# Standard normal one-sided 95% quantile
Z_95_ONE_SIDED = 1.6448536269514722


@dataclass(frozen=True)
class AlignedSeries:
    channel_id: str
    location: str
    group: str
    time_min: np.ndarray
    dE: np.ndarray  # Experimental temperature rise (T_E - T0)
    dM: np.ndarray  # Modeled temperature rise (T_M - T0)
    t0_c: float
    t_valid_min: float
    truncated_reason: str | None = None


@dataclass(frozen=True)
class ChannelMetrics:
    channel_id: str
    location: str
    group: str
    dE_peak: float
    dM_peak: float
    rel_error_pct: float  # (dM_peak - dE_peak) / dE_peak * 100
    rmse: float
    nrmse_pct: float
    erd: float
    epc: float
    within_exp_uncertainty_2sigma: bool
    peak_conservatism: str  # "CONSERVATIVE" | "NON_CONSERVATIVE" | "NEUTRAL"
    t_valid_min: float
    truncated_reason: str | None = None


@dataclass(frozen=True)
class FailureTimeAudit:
    criterion_name: str
    criterion_type: str  # "avg_delta_T" | "max_delta_T" | "point_T"
    threshold_c: float
    t_f_exp_min: float | None
    t_f_sim_min: float | None
    dt_f_min: float | None  # t_f_sim - t_f_exp; > 0 is NON_CONSERVATIVE
    rel_time_err_pct: float | None
    conservatism: str  # "CONSERVATIVE" | "NON_CONSERVATIVE" | "UNREACHED_BOTH"
    note: str = ""


@dataclass(frozen=True)
class Nureg1824GroupStats:
    group: str
    n: int
    sigma_E: float
    mean_ln_m_over_e: float
    sample_std_z: float
    sigma_M: float
    delta: float
    correction_factor_mean: float  # 1 / delta
    safety_factor_95_upper: float  # exp(1.645 * sigma_M) / delta
    conservatism_flag: str  # "CONSERVATIVE" | "NON_CONSERVATIVE"


@dataclass(frozen=True)
class RegimeResidual:
    regime: str  # "<80C" | "80-120C_moisture" | ">120C_high_temp"
    n_points: int
    mean_bias_c: float  # mean(dM - dE)
    rmse_c: float
    physics_hint: str


@dataclass
class ValidationSuiteResult:
    t0_c: float
    sigma_E_temp: float
    channel_metrics: list[ChannelMetrics] = field(default_factory=list)
    failure_audits: list[FailureTimeAudit] = field(default_factory=list)
    nureg_groups: list[Nureg1824GroupStats] = field(default_factory=list)
    regime_residuals: dict[str, list[RegimeResidual]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "t0_c": self.t0_c,
            "sigma_E_temp": self.sigma_E_temp,
            "channel_metrics": [asdict(m) for m in self.channel_metrics],
            "failure_audits": [asdict(f) for f in self.failure_audits],
            "nureg_groups": [asdict(g) for g in self.nureg_groups],
            "regime_residuals": {
                k: [asdict(r) for r in v] for k, v in self.regime_residuals.items()
            },
            "warnings": list(self.warnings),
        }


def _normalize_time_to_min(
    df: pd.DataFrame, time_col: str, unit_hint: str | None = None
) -> np.ndarray:
    t: np.ndarray = np.asarray(df[time_col].to_numpy(dtype=float), dtype=float)
    col_lower = time_col.lower()
    if unit_hint == "s" or ("sec" in col_lower or col_lower.endswith("_s")):
        return t / 60.0
    if unit_hint == "min" or ("min" in col_lower):
        return t
    if float(np.nanmax(t)) > 600.0:
        return t / 60.0
    return t


def detect_sensor_anomaly(
    time_min: np.ndarray,
    temp_c: np.ndarray,
    max_rate_c_per_min: float = 250.0,
    drop_threshold_c: float = -150.0,
) -> tuple[int, str | None]:
    """Detect thermocouple detachment / burnout cliff or unphysical spike.

    Returns (valid_end_index_exclusive, reason_or_none).
    """
    if len(time_min) < 3:
        return len(time_min), None

    for idx in range(1, len(time_min)):
        if not np.isfinite(temp_c[idx]):
            return idx, f"NaN/Inf detected at t={time_min[idx]:.2f} min"
        dt = time_min[idx] - time_min[idx - 1]
        if dt <= 0:
            continue
        dtemp = temp_c[idx] - temp_c[idx - 1]
        rate = dtemp / dt
        if dtemp <= drop_threshold_c:
            return (
                idx,
                f"Sudden drop ({dtemp:.1f} C) at t={time_min[idx]:.2f} min "
                "(probable TC detachment/open circuit)",
            )
        if abs(rate) > max_rate_c_per_min and abs(dtemp) > 80.0:
            return (
                idx,
                f"Unphysical thermal spike ({dtemp:+.1f} C in {dt:.2f} min) "
                f"at t={time_min[idx]:.2f} min",
            )
    return len(time_min), None


def align_and_convert_delta_t(
    channel_id: str,
    location: str,
    group: str,
    exp_df: pd.DataFrame,
    sim_df: pd.DataFrame,
    t0_c: float,
    exp_time_col: str = "time",
    exp_val_col: str = "temp_c",
    sim_time_col: str = "time",
    sim_val_col: str = "temp_c",
    exp_time_unit: str | None = None,
    sim_time_unit: str | None = None,
    n_grid: int | None = None,
) -> AlignedSeries:
    """Align experimental and simulated series onto a common time grid (min)
    and strictly convert to temperature rise dT = T - T0.
    """
    t_exp = _normalize_time_to_min(exp_df, exp_time_col, exp_time_unit)
    y_exp = exp_df[exp_val_col].to_numpy(dtype=float)
    t_sim = _normalize_time_to_min(sim_df, sim_time_col, sim_time_unit)
    y_sim = sim_df[sim_val_col].to_numpy(dtype=float)

    exp_order = np.argsort(t_exp)
    t_exp, y_exp = t_exp[exp_order], y_exp[exp_order]
    sim_order = np.argsort(t_sim)
    t_sim, y_sim = t_sim[sim_order], y_sim[sim_order]

    valid_end, trunc_reason = detect_sensor_anomaly(t_exp, y_exp)
    t_exp = t_exp[:valid_end]
    y_exp = y_exp[:valid_end]

    t_start = max(float(t_exp[0]), float(t_sim[0]))
    t_end = min(float(t_exp[-1]), float(t_sim[-1]))
    if t_end <= t_start:
        raise ValueError(
            f"Channel {channel_id}: non-overlapping time window [{t_start}, {t_end}]"
        )

    if n_grid is None:
        exp_in = t_exp[(t_exp >= t_start) & (t_exp <= t_end)]
        sim_in = t_sim[(t_sim >= t_start) & (t_sim <= t_end)]
        t_common = np.unique(np.concatenate([exp_in, sim_in]))
    else:
        t_common = np.linspace(t_start, t_end, n_grid)

    e_interp = np.interp(t_common, t_exp, y_exp)
    m_interp = np.interp(t_common, t_sim, y_sim)

    dE = e_interp - t0_c
    dM = m_interp - t0_c

    if float(np.min(dE)) < -5.0:
        raise ValueError(
            f"Channel {channel_id}: dE min={np.min(dE):.2f} C < -5 C; "
            "verify T0 or unit conversion (K vs C)."
        )
    dE = np.maximum(dE, 0.0)
    dM = np.maximum(dM, 0.0)

    return AlignedSeries(
        channel_id=channel_id,
        location=location,
        group=group,
        time_min=t_common,
        dE=dE,
        dM=dM,
        t0_c=t0_c,
        t_valid_min=t_end,
        truncated_reason=trunc_reason,
    )


def compute_channel_metrics(
    series: AlignedSeries,
    sigma_E: float,
) -> ChannelMetrics:
    """Compute ASTM E1355 / NUREG-1824 metrics on temperature rise dT."""
    dE_peak = float(np.max(series.dE))
    dM_peak = float(np.max(series.dM))
    if dE_peak <= 1e-9:
        raise ValueError(f"Channel {series.channel_id}: zero experimental peak dT")

    rel_err_pct = (dM_peak - dE_peak) / dE_peak * 100.0
    diff = series.dM - series.dE
    rmse = float(np.sqrt(np.mean(diff**2)))
    nrmse_pct = rmse / dE_peak * 100.0

    norm_e = float(np.linalg.norm(series.dE))
    norm_m = float(np.linalg.norm(series.dM))
    erd = float(np.linalg.norm(diff) / norm_e) if norm_e > 0 else float("nan")
    epc = (
        float(np.dot(series.dM, series.dE) / (norm_m * norm_e))
        if (norm_m > 0 and norm_e > 0)
        else float("nan")
    )

    within_2sigma = abs(rel_err_pct) <= (2.0 * sigma_E * 100.0)
    if rel_err_pct > 1.0:
        conservatism = "CONSERVATIVE"
    elif rel_err_pct < -1.0:
        conservatism = "NON_CONSERVATIVE"
    else:
        conservatism = "NEUTRAL"

    return ChannelMetrics(
        channel_id=series.channel_id,
        location=series.location,
        group=series.group,
        dE_peak=round(dE_peak, 3),
        dM_peak=round(dM_peak, 3),
        rel_error_pct=round(rel_err_pct, 3),
        rmse=round(rmse, 3),
        nrmse_pct=round(nrmse_pct, 3),
        erd=round(erd, 4),
        epc=round(epc, 5),
        within_exp_uncertainty_2sigma=within_2sigma,
        peak_conservatism=conservatism,
        t_valid_min=round(series.t_valid_min, 2),
        truncated_reason=series.truncated_reason,
    )


def _first_crossing_time(t: np.ndarray, y: np.ndarray, threshold: float) -> float | None:
    """Linearly interpolate first upward crossing of threshold; never extrapolate."""
    idx = np.where(y >= threshold)[0]
    if len(idx) == 0:
        return None
    i = int(idx[0])
    if i == 0:
        return float(t[0])
    y0, y1 = float(y[i - 1]), float(y[i])
    t0, t1 = float(t[i - 1]), float(t[i])
    if abs(y1 - y0) < 1e-12:
        return t1
    frac = (threshold - y0) / (y1 - y0)
    return t0 + frac * (t1 - t0)


def audit_failure_criterion(
    criterion_name: str,
    criterion_type: str,
    threshold_c: float,
    channel_series: list[AlignedSeries],
) -> FailureTimeAudit:
    """Evaluate ASTM E119 / ISO 834 fire-resistance failure time discrepancy.

    Never extrapolates if simulation ends before reaching the threshold.
    """
    if not channel_series:
        raise ValueError(f"Criterion '{criterion_name}' has no channels")

    t_start = max(float(s.time_min[0]) for s in channel_series)
    t_end = min(float(s.time_min[-1]) for s in channel_series)
    t_grid = np.unique(
        np.concatenate(
            [s.time_min[(s.time_min >= t_start) & (s.time_min <= t_end)] for s in channel_series]
        )
    )

    e_stack = np.vstack([np.interp(t_grid, s.time_min, s.dE) for s in channel_series])
    m_stack = np.vstack([np.interp(t_grid, s.time_min, s.dM) for s in channel_series])

    if criterion_type == "avg_delta_T":
        e_curve = np.mean(e_stack, axis=0)
        m_curve = np.mean(m_stack, axis=0)
    elif criterion_type == "max_delta_T":
        e_curve = np.max(e_stack, axis=0)
        m_curve = np.max(m_stack, axis=0)
    elif criterion_type == "point_T":
        t0 = channel_series[0].t0_c
        e_curve = np.max(e_stack, axis=0) + t0
        m_curve = np.max(m_stack, axis=0) + t0
    else:
        raise ValueError(f"Unsupported criterion_type: {criterion_type}")

    t_f_e = _first_crossing_time(t_grid, e_curve, threshold_c)
    t_f_m = _first_crossing_time(t_grid, m_curve, threshold_c)

    if t_f_e is None and t_f_m is None:
        return FailureTimeAudit(
            criterion_name=criterion_name,
            criterion_type=criterion_type,
            threshold_c=threshold_c,
            t_f_exp_min=None,
            t_f_sim_min=None,
            dt_f_min=None,
            rel_time_err_pct=None,
            conservatism="UNREACHED_BOTH",
            note=(
                f"Neither exp (max {float(np.max(e_curve)):.1f} C) nor sim "
                f"(max {float(np.max(m_curve)):.1f} C) reached {threshold_c} C by t={t_end:.1f} min."
            ),
        )

    if t_f_e is not None and t_f_m is None:
        gap = threshold_c - float(np.max(m_curve))
        return FailureTimeAudit(
            criterion_name=criterion_name,
            criterion_type=criterion_type,
            threshold_c=threshold_c,
            t_f_exp_min=round(t_f_e, 2),
            t_f_sim_min=None,
            dt_f_min=None,
            rel_time_err_pct=None,
            conservatism="NON_CONSERVATIVE",
            note=(
                f"t_f,M > t_end ({t_end:.1f} min); sim ended {gap:.1f} C below "
                f"threshold while exp failed at {t_f_e:.2f} min (NO linear extrapolation)."
            ),
        )

    if t_f_e is None and t_f_m is not None:
        return FailureTimeAudit(
            criterion_name=criterion_name,
            criterion_type=criterion_type,
            threshold_c=threshold_c,
            t_f_exp_min=None,
            t_f_sim_min=round(t_f_m, 2),
            dt_f_min=None,
            rel_time_err_pct=None,
            conservatism="CONSERVATIVE",
            note=(
                f"Sim predicted failure at {t_f_m:.2f} min while exp stayed below "
                f"threshold through t_end={t_end:.1f} min."
            ),
        )

    assert t_f_e is not None and t_f_m is not None
    dt_f = t_f_m - t_f_e
    rel_t = (dt_f / t_f_e) * 100.0 if t_f_e > 0 else float("nan")
    conservatism = "NON_CONSERVATIVE" if dt_f > 0.0 else "CONSERVATIVE"

    return FailureTimeAudit(
        criterion_name=criterion_name,
        criterion_type=criterion_type,
        threshold_c=threshold_c,
        t_f_exp_min=round(t_f_e, 2),
        t_f_sim_min=round(t_f_m, 2),
        dt_f_min=round(dt_f, 2),
        rel_time_err_pct=round(rel_t, 2),
        conservatism=conservatism,
        note=(
            "Model predicts failure LATER than test (overestimates fire resistance)"
            if dt_f > 0.0
            else "Model predicts failure EARLIER/AT test (conservative)"
        ),
    )


def nureg_1824_stats(
    group: str,
    peaks_E: list[float],
    peaks_M: list[float],
    sigma_E: float,
) -> Nureg1824GroupStats:
    """Compute NUREG-1824 / EPRI 1011999 group bias factor delta and sigma_M."""
    if len(peaks_E) != len(peaks_M) or len(peaks_E) < 2:
        raise ValueError(
            f"NUREG-1824 group '{group}' requires >=2 paired positive peak rises"
        )
    e_arr = np.asarray(peaks_E, dtype=float)
    m_arr = np.asarray(peaks_M, dtype=float)
    if np.any(e_arr <= 0) or np.any(m_arr <= 0):
        raise ValueError(f"NUREG-1824 group '{group}': peaks must be strictly positive")

    z = np.log(m_arr / e_arr)
    mean_z = float(np.mean(z))
    var_z = float(np.var(z, ddof=1))
    std_z = math.sqrt(var_z)

    sigma_m = math.sqrt(max(0.0, var_z - sigma_E**2))
    delta = math.exp(mean_z + 0.5 * (sigma_m**2 - sigma_E**2))
    corr_mean = 1.0 / delta
    sf_95 = math.exp(Z_95_ONE_SIDED * sigma_m) / delta

    return Nureg1824GroupStats(
        group=group,
        n=len(peaks_E),
        sigma_E=round(sigma_E, 4),
        mean_ln_m_over_e=round(mean_z, 5),
        sample_std_z=round(std_z, 5),
        sigma_M=round(sigma_m, 5),
        delta=round(delta, 4),
        correction_factor_mean=round(corr_mean, 4),
        safety_factor_95_upper=round(sf_95, 4),
        conservatism_flag="NON_CONSERVATIVE" if delta < 1.0 else "CONSERVATIVE",
    )


def diagnose_physics_regimes(series: AlignedSeries) -> list[RegimeResidual]:
    """Split residuals (dM - dE) into thermal-physics regimes to support root-cause RCA."""
    t_exp_abs_c = series.dE + series.t0_c
    residuals = series.dM - series.dE

    regimes = [
        ("<80C_pre_evap", t_exp_abs_c < 80.0),
        ("80-120C_moisture_plateau", (t_exp_abs_c >= 80.0) & (t_exp_abs_c <= 120.0)),
        (">120C_high_temp_transport", t_exp_abs_c > 120.0),
    ]
    out: list[RegimeResidual] = []
    for name, mask in regimes:
        n_pts = int(np.sum(mask))
        if n_pts == 0:
            continue
        r = residuals[mask]
        mean_bias = float(np.mean(r))
        rmse = float(np.sqrt(np.mean(r**2)))
        if name == "80-120C_moisture_plateau" and mean_bias > 5.0:
            hint = (
                "Sim exceeds test in 80-120 C band: likely missing or underestimated "
                "latent heat of moisture vaporization (L_v ~ 2260 kJ/kg) / c_p(T) peak."
            )
        elif name == ">120C_high_temp_transport" and mean_bias < -5.0:
            hint = (
                "Sim under-predicts at >120 C: check high-T thermal conductivity k(T), "
                "board shrinkage/cracking/spalling shortening heat path, or low h_c / emissivity."
            )
        elif name == ">120C_high_temp_transport" and mean_bias > 10.0:
            hint = (
                "Sim over-predicts at >120 C: check furnace emissivity/convection boundary "
                "or radiative thermocouple/AST vs bare gas TEMP mismatch."
            )
        else:
            hint = "Residuals within typical baseline scatter for this regime."

        out.append(
            RegimeResidual(
                regime=name,
                n_points=n_pts,
                mean_bias_c=round(mean_bias, 2),
                rmse_c=round(rmse, 2),
                physics_hint=hint,
            )
        )
    return out


def sanity_checks(result: ValidationSuiteResult) -> list[str]:
    """Enforce mandatory T20 statistical & safety assertions; return warnings."""
    warnings: list[str] = []
    assert result.t0_c < 100.0, "T0 must be in Celsius ambient range, not Kelvin"

    for m in result.channel_metrics:
        assert m.dE_peak > 0.0 and m.dM_peak >= 0.0, f"Invalid dT peaks on {m.channel_id}"
        recomputed = (m.dM_peak - m.dE_peak) / m.dE_peak * 100.0
        assert abs(recomputed - m.rel_error_pct) < 0.02, (
            f"Relative error on {m.channel_id} does not match dT basis!"
        )
        if m.peak_conservatism == "NON_CONSERVATIVE":
            warnings.append(
                f"NON_CONSERVATIVE_PEAK:{m.channel_id} (eps={m.rel_error_pct:+.2f}%)"
            )

    for fa in result.failure_audits:
        if fa.conservatism == "NON_CONSERVATIVE":
            warnings.append(
                f"NON_CONSERVATIVE_FAILURE_TIME:{fa.criterion_name} "
                f"(dt_f={fa.dt_f_min} min; {fa.note})"
            )

    for g in result.nureg_groups:
        if g.delta < 1.0:
            warnings.append(
                f"NON_CONSERVATIVE_GROUP_BIAS:{g.group} "
                f"(delta={g.delta:.4f} < 1.0; required SF_95={g.safety_factor_95_upper:.3f})"
            )

    result.warnings = warnings
    return warnings


def plot_validation_suite(
    aligned_list: list[AlignedSeries],
    result: ValidationSuiteResult,
    out_dir: Path,
    failure_thresholds: list[tuple[str, float]] | None = None,
) -> dict[str, Path]:
    """Generate the three mandatory T20 validation figures."""
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}

    n_ch = len(aligned_list)
    cols = min(2, max(1, n_ch))
    rows = math.ceil(n_ch / cols)
    fig, axes = plt.subplots(rows, cols, figsize=(7 * cols, 4 * rows), squeeze=False)
    for idx, s in enumerate(aligned_list):
        ax = axes[idx // cols][idx % cols]
        band = 2.0 * result.sigma_E_temp * s.dE
        ax.plot(s.time_min, s.dE, label="Experiment (dT)", color="#1f77b4", lw=2)
        ax.fill_between(
            s.time_min,
            np.maximum(0.0, s.dE - band),
            s.dE + band,
            color="#1f77b4",
            alpha=0.18,
            label=f"Exp +/-2*sigma_E ({result.sigma_E_temp*100:.0f}%)",
        )
        ax.plot(s.time_min, s.dM, label="Simulation (dT)", color="#d62728", ls="--", lw=2)
        for lbl, thresh in failure_thresholds or []:
            if s.group.lower() in ("unexposed", "backface", "steel"):
                ax.axhline(thresh, color="#2ca02c", ls=":", lw=1.2, label=f"{lbl} ({thresh} C)")
        ax.set_title(f"{s.channel_id} — {s.location}")
        ax.set_xlabel("Time (min)")
        ax.set_ylabel("Temperature Rise dT (C)")
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)
    for idx in range(n_ch, rows * cols):
        axes[idx // cols][idx % cols].axis("off")
    fig.tight_layout()
    p1 = out_dir / "fig1_time_history_comparison.png"
    fig.savefig(p1, dpi=180)
    plt.close(fig)
    paths["time_history"] = p1

    fig, ax = plt.subplots(figsize=(6.5, 6.5))
    e_peaks = np.array([m.dE_peak for m in result.channel_metrics], dtype=float)
    m_peaks = np.array([m.dM_peak for m in result.channel_metrics], dtype=float)
    lim = max(float(np.max(e_peaks)), float(np.max(m_peaks))) * 1.15
    x_line = np.linspace(0, lim, 200)
    ax.plot(x_line, x_line, "k-", lw=1.5, label="Ideal M = E (45 deg)")
    ax.plot(
        x_line,
        x_line * (1.0 + 2.0 * result.sigma_E_temp),
        "k--",
        lw=1.0,
        label=f"+/- 2*sigma_E ({200*result.sigma_E_temp:.0f}%)",
    )
    ax.plot(x_line, x_line * (1.0 - 2.0 * result.sigma_E_temp), "k--", lw=1.0)
    for m in result.channel_metrics:
        color = "#d62728" if m.peak_conservatism == "NON_CONSERVATIVE" else "#1f77b4"
        ax.scatter(m.dE_peak, m.dM_peak, color=color, s=55, zorder=5)
        ax.annotate(
            m.channel_id,
            (m.dE_peak, m.dM_peak),
            xytext=(4, 4),
            textcoords="offset points",
            fontsize=8,
        )
    ax.set_xlim(0, lim)
    ax.set_ylim(0, lim)
    ax.set_xlabel("Experimental Peak Rise dE_peak (C)")
    ax.set_ylabel("Simulated Peak Rise dM_peak (C)")
    ax.set_title("NUREG-1824 45-Degree Parity & Uncertainty Envelope")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    p2 = out_dir / "fig2_parity_45deg_envelope.png"
    fig.savefig(p2, dpi=180)
    plt.close(fig)
    paths["parity_45deg"] = p2

    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.axvspan(80.0, 120.0, color="#ffeb99", alpha=0.45, label="80-120 C Moisture Phase-Change Band")
    ax.axhline(0.0, color="k", lw=1.0)
    for s in aligned_list:
        ax.plot(s.dE + s.t0_c, s.dM - s.dE, alpha=0.85, lw=1.5, label=s.channel_id)
    ax.set_xlabel("Experimental Temperature T_exp (C)")
    ax.set_ylabel("Residual dM - dE (C)")
    ax.set_title("Residual Diagnostic vs Temperature (Phase-Change & High-T Audit)")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8, ncol=2)
    fig.tight_layout()
    p3 = out_dir / "fig3_residuals_vs_temperature.png"
    fig.savefig(p3, dpi=180)
    plt.close(fig)
    paths["residuals_vs_temp"] = p3

    return paths
