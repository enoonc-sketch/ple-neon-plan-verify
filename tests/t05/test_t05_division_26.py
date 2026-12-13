from __future__ import annotations

import json
from typing import Any

from ple.disciplines.t05_solver import Division26Solver
from ple.disciplines.t05_ufgs_spec_linter import (
    audit_drawing_product_closure,
    audit_references_bijection,
    audit_submittal_register_consistency,
    audit_submittals_bijection,
    audit_ufc_baseline,
    check_contractual_language,
    check_template_artifacts,
    run_section_gates,
    verify_section_numbering,
)
from ple.protocol.p01_p08_guards import InFlightRouter

_SPEC_MATRIX: dict[str, Any] = {
    "project": {
        "facility_name": "Army Readiness Center",
        "location": "Fort Liberty, NC",
        "voltage_systems": ["480Y/277V", "208Y/120V"],
        "sdc": "C",
        "hazardous_areas": False,
    },
    "sections": [
        {
            "section_id": "26 08 00",
            "title": "APPARATUS INSPECTION AND TESTING",
            "applicable_items": [
                "NETA ATS",
                "1000 V DC insulation resistance",
                "infrared thermography",
            ],
            "excluded_items": [
                "Medium-voltage switchgear testing",
                "Lightning protection testing",
            ],
            "submittals": [
                {
                    "sd_code": "SD-06",
                    "item": "Field Acceptance Test Reports",
                    "approval": "G",
                    "para_ref": "3.2",
                },
                {
                    "sd_code": "SD-07",
                    "item": "NETA Testing Agency Certification",
                    "approval": "G",
                    "para_ref": "1.4",
                },
            ],
            "references_used": ["NETA ATS", "NFPA 70E"],
        },
        {
            "section_id": "26 20 00",
            "title": "INTERIOR DISTRIBUTION SYSTEM",
            "applicable_items": [
                "EMT",
                "RMC",
                "THHN/THWN-2",
                "Copper Bus",
                "480Y/277V",
                "208Y/120V",
            ],
            "excluded_items": ["Aluminum feeders", "NM-B cable", "Series rating"],
            "submittals": [
                {
                    "sd_code": "SD-02",
                    "item": "Panelboard Shop Drawings",
                    "approval": "G",
                    "para_ref": "2.2",
                },
                {
                    "sd_code": "SD-06",
                    "item": "Short-Circuit, Coordination, and Arc-Flash Study",
                    "approval": "G",
                    "para_ref": "3.2",
                },
                {
                    "sd_code": "SD-03",
                    "item": "Conduit and Conductor Product Data",
                    "approval": "FIO",
                    "para_ref": "2.1",
                },
            ],
            "references_used": ["NFPA 70", "UL 67", "NEMA PB 1", "NETA ATS"],
        },
    ],
}

_SECTION_26_08_00_CLEAN = """\
SECTION 26 08 00 - APPARATUS INSPECTION AND TESTING

PART 1 GENERAL

1.1 REFERENCES
  NETA ATS (2021) Standard for Acceptance Testing Specifications
  NFPA 70E (2024) Standard for Electrical Safety in the Workplace

1.2 SYSTEM DESCRIPTION
Provide independent third-party acceptance testing in accordance with NETA ATS and NFPA 70E.

1.3 SUBMITTALS
SD-06 Test Reports
  Field Acceptance Test Reports; G
SD-07 Certificates
  NETA Testing Agency Certification; G

1.4 QUALITY ASSURANCE
Submit NETA Testing Agency Certification confirming an independent third-party NETA testing agency.

PART 2 PRODUCTS

2.1 TESTING EQUIPMENT
Provide calibrated test instruments capable of 1000 V DC insulation resistance testing
and infrared thermography per NETA ATS.

PART 3 EXECUTION

3.1 FIELD QUALITY CONTROL
Perform testing using an independent third-party NETA testing agency per NETA ATS and NFPA 70E.

3.2 TEST REPORTS
Submit Field Acceptance Test Reports documenting 1000 V DC insulation resistance and infrared thermography results.

-- End of Section --
"""

_SECTION_26_20_00_PASS1_DEFECTIVE = """\
SECTION 26 20 00 - INTERIOR DISTRIBUTION SYSTEM

PART 1 GENERAL

1.1 REFERENCES
  NEMA PB 1 (2019) Panelboards
  NETA ATS (2021) Acceptance Testing Specifications
  NFPA 70 (2023) National Electrical Code
  UL 67 (2022) Panelboards
  UL 891 (2019) Switchboards

1.2 SYSTEM DESCRIPTION
Provide 480Y/277V and 208Y/120V interior distribution systems in accordance with NFPA 70.

1.3 SUBMITTALS
SD-02 Shop Drawings
  Panelboard Shop Drawings; G
SD-03 Product Data
  Conduit and Conductor Product Data; FIO
SD-06 Test Reports
  Short-Circuit, Coordination, and Arc-Flash Study; FIO

1.4 QUALITY ASSURANCE
Retain an independent third-party NETA testing agency for acceptance testing per NETA ATS.

PART 2 PRODUCTS

2.1 CONDUITS AND CONDUCTORS
Provide EMT for interior dry locations and RMC for damp or exterior locations.
Provide copper THHN/THWN-2 conductors with minimum #12 AWG Cu for branch circuits.
NM-B cable is used in dry office partitions.
Submit Conduit and Conductor Product Data prior to installation.

2.2 PANELBOARDS
Provide 480Y/277V and 208Y/120V panelboards per UL 67 and NEMA PB 1 with copper bus bars and fully rated breakers.
Provide NEMA 3R enclosures as approved by the Contracting Officer.
Submit Panelboard Shop Drawings prior to fabrication.

PART 3 EXECUTION

3.1 INSTALLATION
Install phase color coding: 480Y/277V brown/orange/yellow/gray/green; 208Y/120V black/red/blue/white/green.

3.2 FIELD QUALITY CONTROL
Submit Short-Circuit, Coordination, and Arc-Flash Study and perform independent third-party NETA ATS testing.

-- End of Section --
"""

_SECTION_26_20_00_PASS2_CLEAN = """\
SECTION 26 20 00 - INTERIOR DISTRIBUTION SYSTEM

PART 1 GENERAL

1.1 REFERENCES
  NEMA PB 1 (2019) Panelboards
  NETA ATS (2021) Acceptance Testing Specifications
  NFPA 70 (2023) National Electrical Code
  UL 67 (2022) Panelboards

1.2 SYSTEM DESCRIPTION
Provide 480Y/277V and 208Y/120V interior distribution systems in accordance with NFPA 70.

1.3 SUBMITTALS
SD-02 Shop Drawings
  Panelboard Shop Drawings; G
SD-03 Product Data
  Conduit and Conductor Product Data; FIO
SD-06 Test Reports
  Short-Circuit, Coordination, and Arc-Flash Study; G

1.4 QUALITY ASSURANCE
Retain an independent third-party NETA testing agency for acceptance testing per NETA ATS.

PART 2 PRODUCTS

2.1 CONDUITS AND CONDUCTORS
Provide EMT for interior dry locations and RMC for damp or exterior locations.
Provide copper THHN/THWN-2 conductors with minimum #12 AWG Cu for branch circuits.
Nonmetallic-sheathed cable (NM-B cable) is prohibited.
Submit Conduit and Conductor Product Data prior to installation.

2.2 PANELBOARDS
Provide 480Y/277V and 208Y/120V panelboards per UL 67 and NEMA PB 1 with copper bus bars and fully rated breakers.
Provide NEMA 3R enclosures per UL 67 for damp exterior locations.
Submit Panelboard Shop Drawings prior to fabrication.

PART 3 EXECUTION

3.1 INSTALLATION
Install phase color coding: 480Y/277V brown/orange/yellow/gray/green; 208Y/120V black/red/blue/white/green.

3.2 FIELD QUALITY CONTROL
Submit Short-Circuit, Coordination, and Arc-Flash Study and perform independent third-party NETA ATS testing.

-- End of Section --
"""


def test_g1_template_artifacts_detects_brackets_notes_tbd_xx() -> None:
    dirty = "Provide [EMT] conduit.\n*** NOTE: delete ***\nVoltage is TBD, Section XXXX."
    res = check_template_artifacts(dirty)
    assert res.passed is False
    assert res.veto is True
    assert res.metrics["total_artifacts"] >= 4

    clean = check_template_artifacts(_SECTION_26_20_00_PASS2_CLEAN)
    assert clean.passed is True
    assert clean.metrics["total_artifacts"] == 0


def test_g2a_references_bijection_detects_orphan_and_passes_when_closed() -> None:
    bad = audit_references_bijection(_SECTION_26_20_00_PASS1_DEFECTIVE)
    assert bad.passed is False
    assert "UL 891" in bad.metrics["orphan_listed"]

    good = audit_references_bijection(_SECTION_26_20_00_PASS2_CLEAN)
    assert good.passed is True
    assert good.metrics["orphan_listed"] == []
    assert good.metrics["missing_listed"] == []


def test_g2b_submittals_bijection_enforces_gov_approval() -> None:
    bad = audit_submittals_bijection(_SECTION_26_20_00_PASS1_DEFECTIVE)
    assert bad.passed is False
    assert any("Arc-Flash Study" in msg for msg in bad.metrics["missing_gov_approval"])

    good = audit_submittals_bijection(_SECTION_26_20_00_PASS2_CLEAN)
    assert good.passed is True


def test_g3_contractual_language_and_g4_structure_numbering() -> None:
    g3_bad = check_contractual_language(_SECTION_26_20_00_PASS1_DEFECTIVE)
    assert g3_bad.passed is False
    assert g3_bad.metrics["hits_by_term"]["as_approved"] == 1

    g3_good = check_contractual_language(_SECTION_26_20_00_PASS2_CLEAN)
    assert g3_good.passed is True

    g4_good = verify_section_numbering(_SECTION_26_20_00_PASS2_CLEAN)
    assert g4_good.passed is True

    g4_bad = verify_section_numbering("PART 1 GENERAL\n1.1 A\n1.3 B\nPART 2 PRODUCTS\nPART 3 EXECUTION")
    assert g4_bad.passed is False


def test_g5_drawing_product_closure_and_g6_ufc_baseline() -> None:
    sec_spec = _SPEC_MATRIX["sections"][1]
    g5_bad = audit_drawing_product_closure(
        _SECTION_26_20_00_PASS1_DEFECTIVE,
        applicable_items=sec_spec["applicable_items"],
        excluded_items=sec_spec["excluded_items"],
    )
    assert g5_bad.passed is False
    assert "NM-B cable" in g5_bad.metrics["ghost_excluded"]

    g5_good = audit_drawing_product_closure(
        _SECTION_26_20_00_PASS2_CLEAN,
        applicable_items=sec_spec["applicable_items"],
        excluded_items=sec_spec["excluded_items"],
    )
    assert g5_good.passed is True

    g6_good = audit_ufc_baseline(
        _SECTION_26_20_00_PASS2_CLEAN,
        section_id="26 20 00",
        project_meta=_SPEC_MATRIX["project"],
    )
    assert g6_good.passed is True


def test_g7_submittal_register_consistency_and_run_section_gates() -> None:
    register_rows = [
        {"section": "26 08 00", "sd_code": "SD-06", "item": "Field Acceptance Test Reports", "approval": "G"},
        {"section": "26 08 00", "sd_code": "SD-07", "item": "NETA Testing Agency Certification", "approval": "G"},
        {"section": "26 20 00", "sd_code": "SD-02", "item": "Panelboard Shop Drawings", "approval": "G"},
        {"section": "26 20 00", "sd_code": "SD-03", "item": "Conduit and Conductor Product Data", "approval": "FIO"},
        {
            "section": "26 20 00",
            "sd_code": "SD-06",
            "item": "Short-Circuit, Coordination, and Arc-Flash Study",
            "approval": "G",
        },
    ]
    g7_bad = audit_submittal_register_consistency(
        {"26 08 00": _SECTION_26_08_00_CLEAN, "26 20 00": _SECTION_26_20_00_PASS1_DEFECTIVE},
        register_rows,
    )
    assert g7_bad.passed is False

    g7_good = audit_submittal_register_consistency(
        {"26 08 00": _SECTION_26_08_00_CLEAN, "26 20 00": _SECTION_26_20_00_PASS2_CLEAN},
        register_rows,
    )
    assert g7_good.passed is True

    rep_pass1 = run_section_gates(
        "26 20 00",
        _SECTION_26_20_00_PASS1_DEFECTIVE,
        _SPEC_MATRIX["sections"][1],
        _SPEC_MATRIX["project"],
    )
    failed_ids = {g.gate_id for g in rep_pass1.gates if not g.passed}
    assert failed_ids == {
        "G2A_REFERENCES_BIJECTION",
        "G2B_SUBMITTALS_BIJECTION",
        "G3_CONTRACTUAL_PRECISION",
        "G5_DRAWING_PRODUCT_CLOSURE",
    }


def test_t05_solver_staged_dry_run_pass1_fail_to_pass2_all_pass() -> None:
    def deterministic_neon_fixture(_sys: str, user_prompt: str, _timeout: float) -> str:
        if "spec_matrix_t05.json" in user_prompt:
            return json.dumps(_SPEC_MATRIX)
        if "Draft complete UFGS Section 26 08 00" in user_prompt:
            return _SECTION_26_08_00_CLEAN
        if "Draft complete UFGS Section 26 20 00" in user_prompt:
            return _SECTION_26_20_00_PASS1_DEFECTIVE
        if "Fix ONLY the verified defects below in Section 26 20 00" in user_prompt:
            return _SECTION_26_20_00_PASS2_CLEAN
        raise AssertionError(f"Unexpected prompt: {user_prompt[:80]}")

    solver = Division26Solver(model_call=deterministic_neon_fixture)
    res = solver.solve(
        instruction="Prepare UFGS Division 26 specs for 26 08 00 and 26 20 00 per UFC 3-501-01.",
        workspace_files={"BOD_Readiness_Center.pdf": "480Y/277V 208Y/120V SDC C"},
    )
    assert res.status == "ok"
    assert "verify_all_gates:FAIL->REPAIR_1" in res.dag_trace
    assert "repair_round_1:DONE" in res.dag_trace
    assert "reverify_round_1:PASS" in res.dag_trace
    assert "finalize_deliverables:DONE" in res.dag_trace
    assert res.coverage_report is not None
    assert res.coverage_report.all_mandatory_passed is True
    assert res.coverage_report.veto_passed is True


def test_t05_solver_honors_protocol_cancel_signal() -> None:
    now = [100.0]
    router = InFlightRouter()

    def fixture_with_midrun_cancel(_sys: str, user_prompt: str, _timeout: float) -> str:
        if "spec_matrix_t05.json" in user_prompt:
            return json.dumps(_SPEC_MATRIX)
        if "Draft complete UFGS Section 26 08 00" in user_prompt:
            router.handle_cancel()
            now[0] = 110.0  # 10s elapsed <= 25s cancel_grace_sec
            return _SECTION_26_08_00_CLEAN
        raise AssertionError("Solver must stop before dispatching 26 20 00 after cancel")

    solver = Division26Solver(
        model_call=fixture_with_midrun_cancel,
        cancel_grace_sec=25.0,
        router=router,
        clock=lambda: now[0],
    )
    res = solver.solve(
        instruction="Prepare Division 26 specs",
        workspace_files={"BOD_Readiness_Center.pdf": "480Y/277V"},
    )
    assert res.status == "partial_cancelled"
    assert res.cancel_done_frame is not None
    assert json.loads(res.cancel_done_frame)["status"] == "cancelled"
    assert "26 08 00" in res.sections
    assert "26 20 00" not in res.sections
