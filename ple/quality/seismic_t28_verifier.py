from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ple.engineering.seismic_t28 import (
    ASD_SEISMIC_FACTOR,
    EQUILIBRIUM_REL_TOL,
    FPX_LOWER_COEFF,
    FPX_UPPER_COEFF,
    SNOW_THRESHOLD_PSF,
)
from ple.quality.requirement_mapper import ExecutableRequirement, RequirementMapper


@dataclass(frozen=True)
class GateResult:
    gate_id: str
    veto: bool
    passed: bool
    message: str


def build_t28_requirement_mapper() -> RequirementMapper:
    """Executable T28 coverage matrix built on T17 v3 canonical RequirementMapper."""
    mapper = RequirementMapper()
    reqs = [
        ExecutableRequirement(
            req_id="REQ-01-SDC-AND-1148",
            description="Site SDS/SD1, SDC A-F, Table 12.2-1 check, and Sec. 11.4.8 Site D/E exception",
            target_artifact="results_json",
            locator="site_and_sdc",
            mandatory=True,
            predicate=lambda b: (
                bool(b.get("site_and_sdc", {}).get("sdc"))
                and "sec_11_4_8_checked" in b.get("site_and_sdc", {}),
                (
                    f"SDC={b.get('site_and_sdc', {}).get('sdc')}, "
                    f"11.4.8_checked={b.get('site_and_sdc', {}).get('sec_11_4_8_checked')}"
                ),
            ),
        ),
        ExecutableRequirement(
            req_id="REQ-02-CS-FULL-BOUNDS",
            description="Cs base, upper (T<=TL / T>TL), 0.044*SDS*Ie>=0.01, and S1>=0.6g lower bound",
            target_artifact="results_json",
            locator="cs_derivation",
            mandatory=True,
            predicate=lambda b: (
                all(
                    k in b.get("cs_derivation", {})
                    for k in ("cs_base", "cs_max", "cs_min_1", "cs_min_2", "cs_governing", "governing_eq")
                ),
                (
                    f"Cs={b.get('cs_derivation', {}).get('cs_governing')} "
                    f"({b.get('cs_derivation', {}).get('governing_eq')})"
                ),
            ),
        ),
        ExecutableRequirement(
            req_id="REQ-03-MASS-PARTITION-AND-SNOW",
            description="W vs w_px_X vs w_px_Y partition, CM, and pf>30psf 20% snow rule",
            target_artifact="results_json",
            locator="weights",
            mandatory=True,
            predicate=lambda b: (
                all(
                    k in b.get("weights", {})
                    for k in ("W_total_kn", "w_px_x_kn", "w_px_y_kn", "x_cm_m", "y_cm_m", "snow_20pct_triggered")
                ),
                (
                    f"W={b.get('weights', {}).get('W_total_kn')}, "
                    f"w_px_X={b.get('weights', {}).get('w_px_x_kn')}, "
                    f"w_px_Y={b.get('weights', {}).get('w_px_y_kn')}"
                ),
            ),
        ),
        ExecutableRequirement(
            req_id="REQ-04-FPX-BOUNDS-ISOLATION",
            description="Fpx computed per Sec. 12.10.1.1 and clipped to [0.2, 0.4]*SDS*Ie*w_px",
            target_artifact="results_json",
            locator="diaphragm",
            mandatory=True,
            predicate=lambda b: (
                all(
                    d in b.get("diaphragm", {})
                    and b["diaphragm"][d]["fpx_min_kn"] - 1e-6
                    <= b["diaphragm"][d]["fpx_design_kn"]
                    <= b["diaphragm"][d]["fpx_max_kn"] + 1e-6
                    for d in ("X", "Y")
                ),
                "Both X and Y Fpx within [0.2, 0.4]*SDS*Ie*w_px",
            ),
        ),
        ExecutableRequirement(
            req_id="REQ-05-COLLECTOR-OMEGA0",
            description="Collector overstrength Omega_0 applied in SDC C-F (or light-frame exemption logged)",
            target_artifact="results_json",
            locator="collectors",
            mandatory=True,
            predicate=lambda b: (
                "omega_0_applied" in b.get("collectors", {})
                and "light_frame_exempt" in b.get("collectors", {}),
                f"omega_0_applied={b.get('collectors', {}).get('omega_0_applied')}",
            ),
        ),
        ExecutableRequirement(
            req_id="REQ-06-WALL-LOADS-07E-RHO",
            description="Shear wall LRFD (1.0*rho*QE) and ASD (0.7*rho*QE) with in-plane self-inertia",
            target_artifact="results_json",
            locator="shear_walls",
            mandatory=True,
            predicate=lambda b: (
                b.get("factors", {}).get("asd_seismic_factor") == 0.7
                and len(b.get("shear_walls", [])) > 0
                and all("self_inertia_kn" in w and "v_asd_kn" in w for w in b.get("shear_walls", [])),
                (
                    f"asd_factor={b.get('factors', {}).get('asd_seismic_factor')}, "
                    f"walls={len(b.get('shear_walls', []))}"
                ),
            ),
        ),
        ExecutableRequirement(
            req_id="REQ-07-TORSION-AX-CHECK",
            description="Rigid diaphragm +-5% accidental torsion, delta_max/delta_avg>1.2, Ax in [1.0, 3.0]",
            target_artifact="results_json",
            locator="torsion",
            mandatory=True,
            predicate=lambda b: (
                "checked" in b.get("torsion", {})
                and 1.0 <= b.get("torsion", {}).get("ax_x", 1.0) <= 3.0
                and 1.0 <= b.get("torsion", {}).get("ax_y", 1.0) <= 3.0,
                (
                    f"checked={b.get('torsion', {}).get('checked')}, "
                    f"Ax_x={b.get('torsion', {}).get('ax_x')}, "
                    f"Ax_y={b.get('torsion', {}).get('ax_y')}"
                ),
            ),
        ),
        ExecutableRequirement(
            req_id="REQ-08-OVERTURNING-EV",
            description="Overturning includes vertical seismic 0.2*SDS*D (LRFD 0.9-0.2SDS, ASD 0.6-0.14SDS)",
            target_artifact="results_json",
            locator="overturning",
            mandatory=True,
            predicate=lambda b: (
                all(
                    k in b.get("overturning", {})
                    for k in ("lrfd_dead_factor", "asd_dead_factor", "ev_coeff")
                ),
                (
                    f"LRFD_D={b.get('overturning', {}).get('lrfd_dead_factor')}, "
                    f"ASD_D={b.get('overturning', {}).get('asd_dead_factor')}"
                ),
            ),
        ),
        ExecutableRequirement(
            req_id="REQ-09-EQUILIBRIUM-1E6",
            description="Sum of wall QE (roof share + in-plane self-inertia) equals V = Cs*W within 1e-6",
            target_artifact="results_json",
            locator="equilibrium",
            mandatory=True,
            predicate=lambda b: (
                b.get("equilibrium", {}).get("rel_err_x", 1.0) < 1e-6
                and b.get("equilibrium", {}).get("rel_err_y", 1.0) < 1e-6,
                (
                    f"rel_err_x={b.get('equilibrium', {}).get('rel_err_x')}, "
                    f"rel_err_y={b.get('equilibrium', {}).get('rel_err_y')}"
                ),
            ),
        ),
        ExecutableRequirement(
            req_id="REQ-10-REPORT-5-SECTIONS-ENVELOPE",
            description="5-section report present plus Wind (T27) vs Seismic (T28) envelope statement",
            target_artifact="report_md",
            locator="Section 1..Section 5",
            mandatory=True,
            predicate=lambda b: (
                all(f"Section {i}" in b.get("report_md", "") for i in range(1, 6))
                and ("0.6W" in b.get("report_md", "") and "0.7E" in b.get("report_md", "")),
                "5 required sections and Wind/Seismic envelope clause verified",
            ),
        ),
    ]
    for item in reqs:
        mapper.register(item)
    return mapper


def verify_t28_gates(bundle: dict[str, Any]) -> tuple[bool, list[GateResult]]:
    """Run all T28 hard-veto verification gates V1..V6."""
    gates: list[GateResult] = []
    site = bundle["site_and_sdc"]
    cs = bundle["cs_derivation"]
    wts = bundle["weights"]
    diaph = bundle["diaphragm"]
    coll = bundle["collectors"]
    tors = bundle["torsion"]
    ot = bundle["overturning"]
    fac = bundle["factors"]
    eq = bundle["equilibrium"]
    walls = bundle["shear_walls"]

    # V1 [VETO]: Cs 4-equation bounds & Sec. 11.4.8 check
    cs_expected = max(min(cs["cs_base"], cs["cs_max"]), max(cs["cs_min_1"], cs["cs_min_2"]))
    v1_ok = (
        abs(cs["cs_governing"] - cs_expected) < 1e-9
        and site.get("sec_11_4_8_checked") is True
        and (site["s1"] < 0.60 or cs["cs_min_2"] > 0.0)
    )
    gates.append(GateResult("V1_CS_AND_1148", True, v1_ok, f"Cs={cs['cs_governing']:.6f}, expected={cs_expected:.6f}"))

    # V2 [VETO]: Fpx mandatory [0.2, 0.4]*SDS*Ie*w_px bounds & dual-system isolation
    v2_checks: list[bool] = []
    for d in ("X", "Y"):
        lo = FPX_LOWER_COEFF * site["sds"] * site["ie"] * diaph[d]["w_px_kn"]
        hi = FPX_UPPER_COEFF * site["sds"] * site["ie"] * diaph[d]["w_px_kn"]
        val = diaph[d]["fpx_design_kn"]
        v2_checks.append((lo - 1e-6) <= val <= (hi + 1e-6))
    gates.append(
        GateResult(
            "V2_FPX_BOUNDS",
            True,
            all(v2_checks),
            f"X={diaph['X']['fpx_design_kn']:.2f}, Y={diaph['Y']['fpx_design_kn']:.2f}",
        )
    )

    # V3 [VETO]: Wall mass partitioning & global base shear equilibrium < 1e-6
    mass_ok = (
        abs((wts["w_px_x_kn"] + wts["w_walls_x_parallel_kn"]) - wts["W_total_kn"]) < 1e-6
        and abs((wts["w_px_y_kn"] + wts["w_walls_y_parallel_kn"]) - wts["W_total_kn"]) < 1e-6
    )
    snow_ok = (wts["snow_pf_psf"] <= SNOW_THRESHOLD_PSF) or (wts["w_snow_eff_kn"] > 0.0)
    eq_ok = eq["rel_err_x"] < EQUILIBRIUM_REL_TOL and eq["rel_err_y"] < EQUILIBRIUM_REL_TOL
    gates.append(
        GateResult(
            "V3_MASS_SNOW_EQUILIBRIUM",
            True,
            mass_ok and snow_ok and eq_ok,
            f"mass_ok={mass_ok}, snow_ok={snow_ok}, rel_err=({eq['rel_err_x']:.2e}, {eq['rel_err_y']:.2e})",
        )
    )

    # V4 [VETO]: ASD == 0.7E (never 0.6W), Omega_0 collector, vertical seismic Ev in overturning
    asd_ok = abs(fac["asd_seismic_factor"] - ASD_SEISMIC_FACTOR) < 1e-12 and all(
        abs(w["v_asd_kn"] - ASD_SEISMIC_FACTOR * fac["rho"] * w["q_e_kn"]) < 1e-5 for w in walls
    )
    ev_expected = 0.2 * site["sds"]
    ot_ok = (
        abs(ot["lrfd_dead_factor"] - (0.9 - ev_expected)) < 1e-6
        and abs(ot["asd_dead_factor"] - (0.6 - 0.7 * ev_expected)) < 1e-6
    )
    coll_ok = (not coll["sdc_requires_omega0"]) or coll["light_frame_exempt"] or coll["omega_0_applied"]
    gates.append(
        GateResult(
            "V4_FACTORS_07E_OMEGA0_EV",
            True,
            asd_ok and ot_ok and coll_ok,
            f"asd_ok={asd_ok}, ot_ok={ot_ok}, coll_ok={coll_ok}",
        )
    )

    # V5: Torsion +-5% & Ax check (no negative-torsion reduction)
    v5_ok = tors.get("checked") is True and (1.0 <= tors["ax_x"] <= 3.0) and (1.0 <= tors["ax_y"] <= 3.0)
    gates.append(GateResult("V5_TORSION_AX", False, v5_ok, f"Ax_x={tors['ax_x']:.3f}, Ax_y={tors['ax_y']:.3f}"))

    # V6: Report 5 sections + Wind/Seismic envelope
    report_md = str(bundle.get("report_md", ""))
    v6_ok = all(f"Section {i}" in report_md for i in range(1, 6)) and ("0.6W" in report_md and "0.7E" in report_md)
    gates.append(GateResult("V6_REPORT_AND_ENVELOPE", False, v6_ok, f"report_present={bool(report_md)}"))

    overall = all(g.passed for g in gates if g.veto) and all(g.passed for g in gates)
    return overall, gates


# --- Supplemental T28 Defect Injectors (preserved alongside shared T27 v3 52-sample Critic) ---


def _inject_wind_06_into_seismic_asd(b: dict[str, Any]) -> dict[str, Any]:
    bad = copy.deepcopy(b)
    bad["factors"]["asd_seismic_factor"] = 0.6
    for w in bad["shear_walls"]:
        w["v_asd_kn"] = 0.6 * bad["factors"]["rho"] * w["q_e_kn"]
    return bad


def _inject_fpx_lower_bound_omission(b: dict[str, Any]) -> dict[str, Any]:
    bad = copy.deepcopy(b)
    bad["diaphragm"]["Y"]["fpx_design_kn"] = 0.10 * bad["site_and_sdc"]["sds"] * bad["diaphragm"]["Y"]["w_px_kn"]
    return bad


def _inject_missing_inplane_wall_inertia(b: dict[str, Any]) -> dict[str, Any]:
    bad = copy.deepcopy(b)
    for w in bad["shear_walls"]:
        w["q_e_kn"] = w["v_roof_elf_kn"]
    bad["equilibrium"]["rel_err_y"] = 0.198
    return bad


def _inject_missing_snow_20pct(b: dict[str, Any]) -> dict[str, Any]:
    bad = copy.deepcopy(b)
    bad["weights"]["snow_pf_psf"] = 33.42
    bad["weights"]["w_snow_eff_kn"] = 0.0
    return bad


def _inject_missing_overturning_ev(b: dict[str, Any]) -> dict[str, Any]:
    bad = copy.deepcopy(b)
    bad["overturning"]["lrfd_dead_factor"] = 0.90
    return bad


def _inject_missing_collector_omega0(b: dict[str, Any]) -> dict[str, Any]:
    bad = copy.deepcopy(b)
    bad["collectors"]["sdc_requires_omega0"] = True
    bad["collectors"]["light_frame_exempt"] = False
    bad["collectors"]["omega_0_applied"] = False
    return bad


T28_CRITIC_DEFECT_SAMPLES: list[tuple[str, Callable[[dict[str, Any]], dict[str, Any]], str]] = [
    ("T28-D01-ASD-06W-CONFUSION", _inject_wind_06_into_seismic_asd, "V4_FACTORS_07E_OMEGA0_EV"),
    ("T28-D02-FPX-LOWER-BOUND-OMITTED", _inject_fpx_lower_bound_omission, "V2_FPX_BOUNDS"),
    ("T28-D03-INPLANE-WALL-INERTIA-DROPPED", _inject_missing_inplane_wall_inertia, "V3_MASS_SNOW_EQUILIBRIUM"),
    ("T28-D04-SNOW-30PSF-20PCT-OMITTED", _inject_missing_snow_20pct, "V3_MASS_SNOW_EQUILIBRIUM"),
    ("T28-D05-OVERTURNING-EV-OMITTED", _inject_missing_overturning_ev, "V4_FACTORS_07E_OMEGA0_EV"),
    ("T28-D06-COLLECTOR-OMEGA0-OMITTED", _inject_missing_collector_omega0, "V4_FACTORS_07E_OMEGA0_EV"),
]
