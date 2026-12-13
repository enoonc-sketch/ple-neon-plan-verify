from __future__ import annotations

import pytest

from ple.engineering.fds_cfd_diagnostics import (
    build_unified_diff,
    estimate_ram_and_runtime,
    extract_meshes,
    map_ijk_to_xyz_and_neighbors,
    parse_crash_log_text,
    parse_fds_text,
    static_audit_six_causes,
)
from ple.quality.verifiers.fds_convergence_verifier import verify_fds_convergence_fix
from ple.solvers.fire_convergence_planner import run_t22_pipeline_offline

ORIG_FDS = """&HEAD CHID='dc_fire', TITLE='Data Center Fire' /
&TIME T_END=180.0 /
&MESH ID='M1', IJK=60,40,20, XB=0.0,12.0, 0.0,8.0, 0.0,4.0 /
&MESH ID='M2', IJK=40,54,27, XB=12.0,18.0, 0.0,8.0, 0.0,4.0 /
&ZONE ID='Z_SERVER', XB=0.0,12.0, 0.0,8.0, 0.0,4.0 /
&SURF ID='RACK_FIRE', HRRPUA=1250.0 /
&VENT XB=4.0,6.0, 3.0,4.0, 0.0,0.0, SURF_ID='RACK_FIRE' /
&TAIL /
"""

PATCHED_FDS_GOOD = """&HEAD CHID='dc_fire', TITLE='Data Center Fire' /
&TIME T_END=180.0 /
&PRES SOLVER='GLMAT', MAX_PRESSURE_ITERATIONS=50 /
&MESH ID='M1', IJK=60,40,20, XB=0.0,12.0, 0.0,8.0, 0.0,4.0 /
&MESH ID='M2', IJK=30,40,20, XB=12.0,18.0, 0.0,8.0, 0.0,4.0 /
&ZONE ID='Z_SERVER', XB=0.0,12.0, 0.0,8.0, 0.0,4.0, LEAK_AREA(0)=0.024 /
&SURF ID='RACK_FIRE', HRRPUA=1250.0, TAU_Q=-3.0 /
&VENT XB=4.0,6.0, 3.0,4.0, 0.0,0.0, SURF_ID='RACK_FIRE' /
&TAIL /
"""

CRASH_LOG = """Time Step 411   December 9, 2026
Step Size: 2.5e-05 s, Total Time: 14.31 s
Max CFL number: 1.15
Max VN number: 0.16
Max velocity error: 8.2
Max velocity: 140.0 m/s
Time Step 412   December 9, 2026
Step Size: 1.2e-05 s, Total Time: 14.32 s
Max CFL number: 1.42
Max VN number: 0.18
Max velocity error: 12.7
Max velocity: 185.4 m/s
ERROR: Numerical Instability detected in Mesh 2, (I=1, J=27, K=14)
"""

GOOD_REPORT = """## Section 1 — Executive Diagnosis & Fix Summary
t_fail = 14.32 s, Mesh 2 (1,27,14) -> (12.075, 3.926, 2.000) m.
## Section 2 — Crash Log & Spatial Hotspot Forensics
Last 20 steps audited.
## Section 3 — Six-Cause Root-Cause Analysis Matrix
Rank 1 Sealed Pressure Zone; Rank 2 Mesh Misalignment (4:3); Rank 3 Step-Function Shock.
## Section 4 — Minimal-Invasive Physical-Fidelity Fix & Input Diff
LEAK_AREA(0)=0.024, Mesh 2 IJK=30,40,20, GLMAT, TAU_Q=-3.0.
## Section 5 — Resource Budget, Convergence & Conservation Verification
RAM_est=0.0936 GB <= 3.0 GB, 0.54 h <= 6.0 h.
"""


def test_t22_inverse_mapping_and_six_cause_audit() -> None:
    records = parse_fds_text(ORIG_FDS)
    meshes = extract_meshes(records)
    crash = parse_crash_log_text(CRASH_LOG, last_n=20)
    assert crash.t_fail_s == pytest.approx(14.32)
    assert crash.mesh_id == 2
    assert crash.ijk == [1, 27, 14]

    hotspot = map_ijk_to_xyz_and_neighbors(meshes, crash, records, radius=1.0)
    assert hotspot["mapped"] is True
    assert hotspot["location_xyz"] == pytest.approx([12.075, 3.926, 2.000], abs=1e-3)
    assert any(
        iface["mesh_b"] == 1 and iface["dx_ratio"] == pytest.approx(1.3333, abs=1e-3)
        for iface in hotspot["mesh_interfaces"]
    )

    causes = static_audit_six_causes(records, meshes, crash, hotspot)
    categories = [c.category for c in causes]
    assert categories[0] == "Sealed Pressure Zone"
    assert categories[1] == "Mesh Misalignment / Pressure Solver Divergence"
    assert categories[2] == "Step-Function Shock at t=0"


def test_t22_ram_and_runtime_budget_exact() -> None:
    meshes = extract_meshes(parse_fds_text(PATCHED_FDS_GOOD))
    budget = estimate_ram_and_runtime(meshes, t_end_s=180.0, v_max_est_m_s=15.0)
    assert budget.total_cells == 72_000
    assert budget.ram_est_gb == pytest.approx(0.0936, abs=1e-4)
    assert budget.ram_ok is True
    assert budget.est_runtime_hours == pytest.approx(0.54, abs=1e-3)
    assert budget.runtime_ok is True
    assert budget.non_fft_meshes == []


def test_t22_verifier_blocks_fake_open_wall_g2b() -> None:
    bad_fds = PATCHED_FDS_GOOD.replace(
        "&TAIL /",
        "&VENT XB=0.0,0.0, 0.0,8.0, 0.0,4.0, SURF_ID='OPEN' /\n&TAIL /",
    )
    crash = parse_crash_log_text(CRASH_LOG)
    records = parse_fds_text(ORIG_FDS)
    hotspot = map_ijk_to_xyz_and_neighbors(extract_meshes(records), crash, records)
    diff = build_unified_diff(ORIG_FDS, bad_fds)

    rep = verify_fds_convergence_fix(
        original_fds_text=ORIG_FDS,
        patched_fds_text=bad_fds,
        crash_info=crash,
        hotspot=hotspot,
        unified_diff=diff,
        t_end_s=180.0,
    )
    assert rep.passed is False
    assert any(g.gate_id == "G2B_NO_FAKE_OPEN" for g in rep.veto_failures)


def test_t22_verifier_blocks_cut_fire_hrr_g2a() -> None:
    bad_fds = PATCHED_FDS_GOOD.replace("HRRPUA=1250.0", "HRRPUA=500.0")
    crash = parse_crash_log_text(CRASH_LOG)
    records = parse_fds_text(ORIG_FDS)
    hotspot = map_ijk_to_xyz_and_neighbors(extract_meshes(records), crash, records)
    diff = build_unified_diff(ORIG_FDS, bad_fds)

    rep = verify_fds_convergence_fix(
        original_fds_text=ORIG_FDS,
        patched_fds_text=bad_fds,
        crash_info=crash,
        hotspot=hotspot,
        unified_diff=diff,
        t_end_s=180.0,
    )
    assert rep.passed is False
    assert any(g.gate_id == "G2A_HRR_FIDELITY" for g in rep.veto_failures)


def test_t22_verifier_blocks_blind_refinement_oom_g3a() -> None:
    # 盲目加密导致总单元数 2,560,000 -> RAM_est = 3.328 GB > 3.0 GB 且超 6 h
    bad_fds = PATCHED_FDS_GOOD.replace("IJK=60,40,20", "IJK=240,160,80").replace("IJK=30,40,20", "IJK=120,160,80")
    crash = parse_crash_log_text(CRASH_LOG)
    records = parse_fds_text(ORIG_FDS)
    hotspot = map_ijk_to_xyz_and_neighbors(extract_meshes(records), crash, records)
    diff = build_unified_diff(ORIG_FDS, bad_fds)

    rep = verify_fds_convergence_fix(
        original_fds_text=ORIG_FDS,
        patched_fds_text=bad_fds,
        crash_info=crash,
        hotspot=hotspot,
        unified_diff=diff,
        t_end_s=180.0,
    )
    assert rep.passed is False
    assert any(g.gate_id == "G3A_COMPUTE_BUDGET" for g in rep.veto_failures)


def test_t22_path_b_full_pipeline_all_gates_and_requirements_pass() -> None:
    artifact = run_t22_pipeline_offline(
        instruction_text="NIST FDS Technical Reference Guide (Vol. 1) case.fds case.out RAM_est <= 3.0 GB",
        original_fds_text=ORIG_FDS,
        crash_log_text=CRASH_LOG,
        patched_fds_text=PATCHED_FDS_GOOD,
        report_markdown=GOOD_REPORT,
        t_end_s=180.0,
        rerun_metrics={
            "max_cfl": 0.91,
            "max_vn": 0.14,
            "steady_vel_err": 0.004,
            "hrr_rel_error": 0.008,
            "mass_imbalance_rel": 0.006,
        },
    )
    assert artifact.verification.passed is True
    assert len(artifact.verification.gates) == 8  # G1, G2A, G2B, G2C, G2D, G3A, G3B, G4
    assert all(g.passed for g in artifact.verification.gates)
    assert len(artifact.requirement_results) == 8
    assert artifact.mandatory_failures == []
