import pytest

from ple.engineering.ledger import (
    audit_sourced_parameters,
    empty_ledger,
    new_calculation,
    new_evidence,
    new_parameter,
    new_register_row,
    normalize_provenance,
    validate_ledger,
)
from ple.quality.source_conflict import resolve_source_conflict


def test_audit_sourced_parameters_all_with_evidence():
    ledger = empty_ledger(task_id="p3-d1-all")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger["evidence"].append(new_evidence("EV-002", "drawing.pdf"))

    ledger["parameters"]["wind_speed"] = new_parameter(
        name="wind_speed",
        value=120.0,
        unit="mph",
        provenance="source",
        evidence_ids=["EV-001"],
    )
    ledger["parameters"]["roof_span"] = new_parameter(
        name="roof_span",
        value=40.0,
        unit="ft",
        provenance="drawing",
        evidence_ids=["EV-002"],
    )

    result = audit_sourced_parameters(ledger)
    assert result == {
        "total_sourced": 2,
        "with_evidence": 2,
        "without_evidence": 0,
        "missing": [],
    }


def test_audit_sourced_parameters_none_with_evidence():
    ledger = empty_ledger(task_id="p3-d1-none")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))

    ledger["parameters"]["wind_speed"] = new_parameter(
        name="wind_speed",
        value=120.0,
        unit="mph",
        provenance="source",
        evidence_ids=[],
    )
    ledger["parameters"]["design_load"] = new_parameter(
        name="design_load",
        value=25.0,
        unit="psf",
        provenance="standard",
        evidence_ids=["EV-999"],
    )
    ledger["parameters"]["alpha_factor"] = new_parameter(
        name="alpha_factor",
        value=1.15,
        unit="",
        provenance="measured",
        evidence_ids=None,
    )

    result = audit_sourced_parameters(ledger)
    assert result == {
        "total_sourced": 3,
        "with_evidence": 0,
        "without_evidence": 3,
        "missing": ["alpha_factor", "design_load", "wind_speed"],
    }


def test_audit_sourced_parameters_mixed():
    ledger = empty_ledger(task_id="p3-d1-mixed")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))

    ledger["parameters"]["zeta_backed"] = new_parameter(
        name="zeta_backed",
        value=10.0,
        unit="kPa",
        provenance="document",
        evidence_ids=["EV-001"],
    )
    ledger["parameters"]["gamma_partial"] = new_parameter(
        name="gamma_partial",
        value=2.5,
        unit="m",
        provenance="solver",
        evidence_ids=["EV-999", "EV-001"],
    )
    ledger["parameters"]["beta_unbacked"] = new_parameter(
        name="beta_unbacked",
        value=0.85,
        unit="",
        provenance="source",
        evidence_ids=[],
    )
    ledger["parameters"]["alpha_dangling"] = new_parameter(
        name="alpha_dangling",
        value=300.0,
        unit="K",
        provenance="model",
        evidence_ids=["EV-404"],
    )
    # 非 SOURCED_PROVENANCES 参数不应计入 total_sourced 或 missing
    ledger["parameters"]["computed_val"] = new_parameter(
        name="computed_val",
        value=42.0,
        unit="kN",
        provenance="computed",
        calc_id="CALC-001",
    )
    ledger["parameters"]["assumed_val"] = new_parameter(
        name="assumed_val",
        value=1.0,
        unit="",
        provenance="assumption",
        uncertainty="nominal",
    )

    result = audit_sourced_parameters(ledger)
    assert result == {
        "total_sourced": 4,
        "with_evidence": 2,
        "without_evidence": 2,
        "missing": ["alpha_dangling", "beta_unbacked"],
    }


def test_normalize_provenance_aliases_canonical_and_unknown():
    assert normalize_provenance("source") == "document"
    assert normalize_provenance("  SOURCE ") == "document"
    assert normalize_provenance("computed") == "derived"
    assert normalize_provenance("  Computed\t") == "derived"

    for canonical in ("document", "measured", "derived", "assumption", "model_candidate"):
        assert normalize_provenance(canonical) == canonical
        assert normalize_provenance(f"  {canonical.upper()}  ") == canonical

    with pytest.raises(ValueError):
        normalize_provenance("unknown_origin")
    with pytest.raises(ValueError):
        normalize_provenance("")


def test_model_candidate_in_calc_rejected_without_valid_confirmation():
    ledger = empty_ledger(task_id="p3-d1-mc-reject")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger["parameters"]["mc_param"] = new_parameter(
        name="mc_param",
        value=15.0,
        unit="kPa",
        provenance="model_candidate",
        evidence_ids=["EV-001"],
    )
    ledger["calculations"].append(
        new_calculation(
            calc_id="CALC-001",
            method="analytic-check",
            inputs=["mc_param"],
            equations_or_reference=["Section 6.3"],
            tolerances={"abs_tol": 1e-6},
        )
    )

    issues = validate_ledger(ledger)
    codes = [i["code"] for i in issues]
    assert "E_MODEL_CANDIDATE_IN_CALC" in codes

    # confirmed_by 存在但 provenance 非法或 evidence_ids 不存在时，仍应拦截
    ledger["parameters"]["mc_param"]["confirmed_by"] = {
        "provenance": "assumption",
        "evidence_ids": ["EV-001"],
    }
    assert "E_MODEL_CANDIDATE_IN_CALC" in [i["code"] for i in validate_ledger(ledger)]

    ledger["parameters"]["mc_param"]["confirmed_by"] = {
        "provenance": "document",
        "evidence_ids": ["EV-999"],
    }
    assert "E_MODEL_CANDIDATE_IN_CALC" in [i["code"] for i in validate_ledger(ledger)]


def test_model_candidate_in_calc_allowed_with_valid_confirmation():
    ledger = empty_ledger(task_id="p3-d1-mc-confirm")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger["parameters"]["mc_param"] = new_parameter(
        name="mc_param",
        value=15.0,
        unit="kPa",
        provenance="model_candidate",
        evidence_ids=["EV-001"],
        confirmed_by={
            "provenance": "document",
            "evidence_ids": ["EV-001"],
        },
    )
    ledger["calculations"].append(
        new_calculation(
            calc_id="CALC-001",
            method="analytic-check",
            inputs=["mc_param"],
            equations_or_reference=["Section 6.3"],
            tolerances={"abs_tol": 1e-6},
        )
    )

    issues = validate_ledger(ledger)
    assert issues == []


def test_legacy_source_parameter_still_validates():
    # 路径 1：经 new_parameter 写入的旧 "source" 归一化为 "document" 并通过校验
    ledger_norm = empty_ledger(task_id="p3-d1-legacy-norm")
    ledger_norm["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    param = new_parameter(
        name="wind_speed",
        value=120.0,
        unit="mph",
        provenance="source",
        evidence_ids=["EV-001"],
    )
    assert param["provenance"] == "document"
    ledger_norm["parameters"]["wind_speed"] = param
    assert validate_ledger(ledger_norm) == []

    # 路径 2：直接从旧 JSON 载入、未重新调用 new_parameter 的 "source" 记录也通过校验
    ledger_raw = empty_ledger(task_id="p3-d1-legacy-raw")
    ledger_raw["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger_raw["parameters"]["wind_speed"] = {
        "name": "wind_speed",
        "value": 120.0,
        "unit": "mph",
        "provenance": "source",
        "evidence_ids": ["EV-001"],
        "calc_id": None,
        "assumption": False,
        "uncertainty": None,
        "validation_status": "unvalidated",
        "notes": None,
        "per_scenario": {},
    }
    assert validate_ledger(ledger_raw) == []


def test_resolve_source_conflict_newer_version_wins():
    candidates = [
        {
            "value": 115.0,
            "provenance": "source",
            "evidence_ids": ["EV-001"],
            "version": "Rev B",
            "authority": 5,
            "updated_at": "2026-12-10",
        },
        {
            "value": 120.0,
            "provenance": "document",
            "evidence_ids": ["EV-002"],
            "version": "Rev C",
            "authority": 3,
            "updated_at": "2026-12-01",
        },
    ]

    result = resolve_source_conflict(candidates)
    assert result["status"] == "resolved"
    assert result["value"] == 120.0
    assert result["needs_confirmation"] is False
    assert "version" in result["decision"]
    assert len(result["candidates"]) == 2
    assert result["candidates"][0]["provenance"] == "document"


def test_resolve_source_conflict_higher_authority_wins():
    candidates = [
        {
            "value": 25.0,
            "provenance": "document",
            "evidence_ids": ["EV-001"],
            "version": "v2",
            "authority": 2,
            "updated_at": "2026-12-10",
        },
        {
            "value": 30.0,
            "provenance": "measured",
            "evidence_ids": ["EV-002"],
            "version": "v2",
            "authority": 5,
            "updated_at": "2026-12-01",
        },
    ]

    result = resolve_source_conflict(candidates)
    assert result["status"] == "resolved"
    assert result["value"] == 30.0
    assert result["needs_confirmation"] is False
    assert "authority" in result["decision"]
    assert len(result["candidates"]) == 2


def test_resolve_source_conflict_unresolved_preserves_all_candidates():
    candidates = [
        {
            "value": 10.0,
            "provenance": "document",
            "evidence_ids": ["EV-001"],
            "version": "Rev A",
            "authority": 4,
            "updated_at": "2026-12-05",
        },
        {
            "value": 10.0,
            "provenance": "document",
            "evidence_ids": ["EV-002"],
            "version": "Rev A",
            "authority": 4,
            "updated_at": "2026-12-05",
        },
        {
            "value": 12.0,
            "provenance": "measured",
            "evidence_ids": ["EV-003"],
            "version": "Rev A",
            "authority": 4,
            "updated_at": "2026-12-05",
        },
    ]

    result = resolve_source_conflict(candidates)
    assert result["status"] == "unresolved"
    assert result["value"] is None
    assert result["needs_confirmation"] is True
    assert len(result["candidates"]) == 3
    assert [c["value"] for c in result["candidates"]] == [10.0, 10.0, 12.0]


def test_resolve_source_conflict_high_risk_multi_value_unresolved():
    candidates = [
        {
            "value": 100.0,
            "provenance": "document",
            "evidence_ids": ["EV-001"],
            "version": "Rev A",
            "authority": 2,
            "updated_at": "2026-11-01",
        },
        {
            "value": 125.0,
            "provenance": "document",
            "evidence_ids": ["EV-002"],
            "version": "Rev C",
            "authority": 5,
            "updated_at": "2026-12-10",
        },
    ]

    result = resolve_source_conflict(candidates, high_risk=True)
    assert result["status"] == "unresolved"
    assert result["value"] is None
    assert result["needs_confirmation"] is True
    assert "高风险参数不得自动取平均" in result["decision"]
    assert len(result["candidates"]) == 2


def test_register_missing_evidence_ref_reports_error():
    ledger = empty_ledger(task_id="p3-d1-reg-ev-missing")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger["register"].append(
        new_register_row(
            "REG-001",
            "Diaphragm shear capacity",
            status="verified",
            evidence_ids=["EV-001", "EV-404"],
        )
    )

    issues = validate_ledger(ledger)
    matching = [
        i for i in issues
        if i["code"] == "E_EVIDENCE_REF_MISSING"
        and i["severity"] == "error"
        and i["location"] == "register[0]"
    ]
    assert len(matching) == 1
    assert "EV-404" in matching[0]["message"]


def test_register_valid_evidence_and_calc_refs_pass():
    ledger = empty_ledger(task_id="p3-d1-reg-valid")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger["calculations"].append(
        new_calculation(
            calc_id="CALC-001",
            method="analytic-check",
            inputs=[],
            equations_or_reference=["ASCE 7-22"],
            tolerances={"abs_tol": 1e-6},
        )
    )
    # 新写法（带 evidence_ids 与 calc_ids）与老写法（不带这两个字段）共存均应通过
    ledger["register"].append(
        new_register_row(
            "REG-001",
            "Diaphragm shear capacity",
            status="verified",
            evidence_ids=["EV-001"],
            calc_ids=["CALC-001"],
        )
    )
    ledger["register"].append(
        new_register_row(
            "ASCE 7-22",
            "Section 26.5",
            "Basic wind speed",
            120.0,
            "mph",
            ["wind_basic"],
        )
    )

    assert validate_ledger(ledger) == []


def test_register_missing_calc_ref_reports_e_calc_missing():
    ledger = empty_ledger(task_id="p3-d1-reg-calc-missing")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger["register"].append(
        new_register_row(
            "REG-001",
            "Chord tension check",
            status="verified",
            evidence_ids=["EV-001"],
            calc_ids=["CALC-404"],
        )
    )

    issues = validate_ledger(ledger)
    matching = [
        i for i in issues
        if i["code"] == "E_CALC_MISSING"
        and i["severity"] == "error"
        and i["location"] == "register[0]"
    ]
    assert len(matching) == 1
    assert "CALC-404" in matching[0]["message"]


def test_parameter_missing_evidence_still_reports_e_evidence_missing():
    ledger = empty_ledger(task_id="p3-d1-param-ev-missing")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger["parameters"]["wind_speed"] = new_parameter(
        name="wind_speed",
        value=120.0,
        unit="mph",
        provenance="document",
        evidence_ids=["EV-999"],
    )

    issues = validate_ledger(ledger)
    codes = [i["code"] for i in issues]
    assert "E_EVIDENCE_MISSING" in codes
    assert "E_EVIDENCE_REF_MISSING" not in codes
    param_issues = [i for i in issues if i["code"] == "E_EVIDENCE_MISSING"]
    assert param_issues[0]["location"] == "parameters.wind_speed"


def test_calc_document_param_without_evidence_reports_unsupported():
    ledger = empty_ledger(task_id="p3-d1-calc-doc-unbacked")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger["parameters"]["wind_speed"] = new_parameter(
        name="wind_speed",
        value=120.0,
        unit="mph",
        provenance="document",
        evidence_ids=[],
    )
    ledger["calculations"].append(
        new_calculation(
            calc_id="CALC-001",
            method="wind-pressure",
            inputs=["wind_speed"],
            equations_or_reference=["ASCE 7-22 Eq. 26.10-1"],
            tolerances={"abs_tol": 1e-6},
        )
    )

    issues = validate_ledger(ledger)
    matching = [
        i for i in issues
        if i["code"] == "E_CALC_UNSUPPORTED_PARAM"
        and i["severity"] == "error"
        and i["location"] == "calculations.CALC-001"
    ]
    assert len(matching) == 1
    assert "wind_speed" in matching[0]["message"]

    # 引用不存在的 evidence_id 时同样报 E_CALC_UNSUPPORTED_PARAM
    ledger["parameters"]["wind_speed"]["evidence_ids"] = ["EV-999"]
    issues_dangling = validate_ledger(ledger)
    matching_dangling = [
        i for i in issues_dangling
        if i["code"] == "E_CALC_UNSUPPORTED_PARAM"
        and i["severity"] == "error"
        and i["location"] == "calculations.CALC-001"
    ]
    assert len(matching_dangling) == 1


def test_calc_measured_param_with_evidence_passes():
    ledger = empty_ledger(task_id="p3-d1-calc-measured-backed")
    ledger["evidence"].append(new_evidence("EV-001", "field_test.csv"))
    ledger["parameters"]["soil_bearing"] = new_parameter(
        name="soil_bearing",
        value=250.0,
        unit="kPa",
        provenance="measured",
        evidence_ids=["EV-001"],
    )
    ledger["calculations"].append(
        new_calculation(
            calc_id="CALC-001",
            method="footing-check",
            inputs=["soil_bearing"],
            equations_or_reference=["Geotech Report Sec. 4"],
            tolerances={"abs_tol": 1e-6},
        )
    )

    issues = validate_ledger(ledger)
    assert issues == []
    assert "E_CALC_UNSUPPORTED_PARAM" not in [i["code"] for i in issues]


def test_calc_model_candidate_with_valid_confirmed_by_exempt_from_unsupported():
    ledger = empty_ledger(task_id="p3-d1-calc-mc-confirmed-exempt")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger["parameters"]["mc_param"] = new_parameter(
        name="mc_param",
        value=15.0,
        unit="kPa",
        provenance="model_candidate",
        evidence_ids=[],
        confirmed_by={
            "provenance": "document",
            "evidence_ids": ["EV-001"],
        },
    )
    ledger["calculations"].append(
        new_calculation(
            calc_id="CALC-001",
            method="analytic-check",
            inputs=["mc_param"],
            equations_or_reference=["Section 6.3"],
            tolerances={"abs_tol": 1e-6},
        )
    )

    codes = [i["code"] for i in validate_ledger(ledger)]
    assert "E_CALC_UNSUPPORTED_PARAM" not in codes
    assert "E_MODEL_CANDIDATE_IN_CALC" not in codes

    # 同时具备 evidence_ids 与合法 confirmed_by 时，整本 ledger 无任何问题
    ledger["parameters"]["mc_param"]["evidence_ids"] = ["EV-001"]
    assert validate_ledger(ledger) == []


def test_calc_legacy_solver_param_without_evidence_still_reports_unsupported():
    ledger = empty_ledger(task_id="p3-d1-calc-solver-unbacked")
    ledger["evidence"].append(new_evidence("EV-001", "spec.pdf"))
    ledger["parameters"]["solver_stress"] = new_parameter(
        name="solver_stress",
        value=185.0,
        unit="MPa",
        provenance="solver",
        evidence_ids=[],
    )
    ledger["calculations"].append(
        new_calculation(
            calc_id="CALC-001",
            method="stress-utilization",
            inputs=["solver_stress"],
            equations_or_reference=["AISC 360"],
            tolerances={"abs_tol": 1e-6},
        )
    )

    issues = validate_ledger(ledger)
    matching = [
        i for i in issues
        if i["code"] == "E_CALC_UNSUPPORTED_PARAM"
        and i["severity"] == "error"
        and i["location"] == "calculations.CALC-001"
    ]
    assert len(matching) == 1
    assert "solver_stress" in matching[0]["message"]
