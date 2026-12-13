from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from ple.engineering.calculation import (
    CalculationInput,
    CalculationOutcome,
    CalculationOutput,
    CalculationSpec,
    run_calculation,
)
from ple.engineering.controlled_run import (
    NETWORK_BLOCK_SITECUSTOMIZE,
    ControlledRunResult,
    ControlledRunSpec,
    ast_precheck,
    run_controlled,
)
from ple.engineering.t24_condensate_lcca import FinancialConfig
from ple.engineering.tolerance import ToleranceSpec, check_within_tolerance


def _base_raw() -> dict[str, Any]:
    return {
        "study_period_yr": 20,
        "rate_basis": "real",
        "discount_rate": 0.03,
        "general_inflation": 0.02,
        "elec_usd_kwh": 0.15,
        "elec_real_esc": 0.01,
        "gas_usd_therm": 1.20,
        "gas_real_esc": 0.005,
        "water_sewer_usd_m3": None,
        "water_usd_m3": None,
        "sewer_usd_m3": None,
    }


def test_from_dict_combined_null_with_split_rates() -> None:
    raw = _base_raw()
    raw["water_sewer_usd_m3"] = None
    raw["water_usd_m3"] = 2.10
    raw["sewer_usd_m3"] = 1.35

    config = FinancialConfig.from_dict(raw)

    assert config.water_sewer_usd_m3 is None
    assert config.water_usd_m3 == pytest.approx(2.10)
    assert config.sewer_usd_m3 == pytest.approx(1.35)
    assert config.effective_water_sewer_usd_m3 == pytest.approx(2.10 + 1.35)


def test_from_dict_split_null_with_combined_rate() -> None:
    raw = _base_raw()
    raw["water_sewer_usd_m3"] = 3.45
    raw["water_usd_m3"] = None
    raw["sewer_usd_m3"] = None

    config = FinancialConfig.from_dict(raw)

    assert config.water_sewer_usd_m3 == pytest.approx(3.45)
    assert config.water_usd_m3 is None
    assert config.sewer_usd_m3 is None
    assert config.effective_water_sewer_usd_m3 == pytest.approx(3.45)


def test_from_dict_all_water_rates_null_raises() -> None:
    raw = _base_raw()
    raw["water_sewer_usd_m3"] = None
    raw["water_usd_m3"] = None
    raw["sewer_usd_m3"] = None

    with pytest.raises(ValueError):
        FinancialConfig.from_dict(raw)


def test_from_dict_asdict_round_trip_with_combined_rate() -> None:
    original = FinancialConfig(
        study_period_yr=20,
        rate_basis="real",
        discount_rate=0.03,
        general_inflation=0.02,
        elec_usd_kwh=0.15,
        elec_esc=0.01,
        gas_usd_therm=1.20,
        gas_esc=0.005,
        water_sewer_usd_m3=3.45,
    )

    restored = FinancialConfig.from_dict(asdict(original))

    assert restored == original


def test_tolerance_four_elements_combined() -> None:
    spec_full = ToleranceSpec(
        task_rel_tol=0.001,
        input_precision=0.2,
        numeric_residual=0.15,
    )
    verdict_full = check_within_tolerance(100.0, 100.4, spec_full)
    assert verdict_full.passed is True
    assert verdict_full.diff == pytest.approx(0.4)
    assert verdict_full.allowed == pytest.approx(0.2 + 0.15 + 0.001 * 100.4)

    spec_reduced = ToleranceSpec(task_rel_tol=0.001)
    verdict_reduced = check_within_tolerance(100.0, 100.4, spec_reduced)
    assert verdict_reduced.passed is False
    assert verdict_reduced.allowed == pytest.approx(0.001 * 100.4)


def test_tolerance_standard_requires_source() -> None:
    spec = ToleranceSpec(
        standard_rel_tol=0.005,
        standard_source="示例标准条款：相对误差 0.5%",
    )
    verdict = check_within_tolerance(100.0, 100.4, spec)
    assert verdict.passed is True
    assert verdict.rel_component == pytest.approx(0.005)

    with pytest.raises(ValueError, match="standard_source"):
        ToleranceSpec(standard_rel_tol=0.005)

    with pytest.raises(ValueError, match="standard_source"):
        ToleranceSpec(standard_rel_tol=0.005, standard_source="   ")


def test_tolerance_near_zero_relative_only_raises() -> None:
    spec = ToleranceSpec(input_precision=0.01, task_rel_tol=0.01)
    with pytest.raises(ValueError, match="abs_tol"):
        check_within_tolerance(0.001, -0.001, spec)


def test_tolerance_near_zero_with_abs_tol_passes() -> None:
    spec = ToleranceSpec(
        input_precision=0.01,
        task_rel_tol=0.01,
        task_abs_tol=0.005,
    )
    verdict = check_within_tolerance(0.001, -0.001, spec)
    assert verdict.passed is True
    assert verdict.near_zero is True


def test_tolerance_spec_without_basis_raises() -> None:
    with pytest.raises(ValueError):
        ToleranceSpec()


def test_tolerance_non_finite_fails_without_raising() -> None:
    spec = ToleranceSpec(task_abs_tol=0.1)
    verdict = check_within_tolerance(float("nan"), 1.0, spec)
    assert verdict.passed is False
    assert verdict.diff == math.inf
    assert verdict.allowed == math.inf

    payload = verdict.to_dict()
    assert payload["diff"] == "inf"
    assert payload["allowed"] == "inf"
    json.dumps(payload, allow_nan=False)


def test_tolerance_zero_against_zero() -> None:
    spec_abs = ToleranceSpec(task_abs_tol=1e-6)
    verdict = check_within_tolerance(0.0, 0.0, spec_abs)
    assert verdict.passed is True
    assert verdict.near_zero is True

    spec_rel_only = ToleranceSpec(task_rel_tol=0.01)
    with pytest.raises(ValueError, match="abs_tol"):
        check_within_tolerance(0.0, 0.0, spec_rel_only)


def test_controlled_run_ok_and_env_whitelist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_SECRET", "super-secret-token")
    code = (
        "import json\n"
        'with open("inputs.json", encoding="utf-8") as f:\n'
        "    data = json.load(f)\n"
        'print(json.dumps({"answer": data["x"] * 2}))\n'
    )
    result = run_controlled(ControlledRunSpec(code=code, inputs={"x": 21}))
    assert isinstance(result, ControlledRunResult)
    assert result.status == "ok"
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"answer": 42}
    assert "FAKE_SECRET" not in result.env_keys
    assert "PYTHONPATH" in result.env_keys
    assert result.to_dict()["env_keys"] == list(result.env_keys)


def test_controlled_run_timeout() -> None:
    code = "import time\ntime.sleep(10)\n"
    result = run_controlled(ControlledRunSpec(code=code, timeout_sec=0.5))
    assert result.status == "timeout"
    assert result.duration_sec < 5.0
    assert result.returncode != 0


def test_controlled_run_output_limit() -> None:
    code = 'line = "A" * 1000\nwhile True:\n    print(line, flush=True)\n'
    result = run_controlled(ControlledRunSpec(code=code, max_stdout_bytes=10_000, timeout_sec=10.0))
    assert result.status == "output_limit"
    assert len(result.stdout.encode("utf-8")) <= 10_000


def test_controlled_run_precheck_rejected() -> None:
    code = 'import subprocess\nprint("MARKER_SHOULD_NOT_RUN")\n'
    result = run_controlled(ControlledRunSpec(code=code))
    assert result.status == "rejected"
    assert result.returncode is None
    assert len(result.precheck_findings) > 0
    assert any("subprocess" in item for item in result.precheck_findings)
    assert result.stdout == ""
    assert result.env_keys == ()


def test_controlled_run_network_block_sitecustomize(tmp_path: Path) -> None:
    (tmp_path / "sitecustomize.py").write_text(NETWORK_BLOCK_SITECUSTOMIZE, encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(tmp_path)
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import socket; socket.create_connection(('127.0.0.1', 9), timeout=2)",
        ],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    assert completed.returncode != 0
    assert "禁用网络" in completed.stderr


def test_controlled_run_script_error() -> None:
    result = run_controlled(ControlledRunSpec(code='raise ValueError("boom")\n'))
    assert result.status == "error"
    assert result.returncode is not None and result.returncode != 0
    assert "ValueError" in result.stderr
    assert "boom" in result.stderr


def test_controlled_run_no_cross_run_leakage() -> None:
    code = (
        "import json\n"
        'with open("inputs.json", encoding="utf-8") as f:\n'
        "    data = json.load(f)\n"
        'print(data["x"])\n'
    )
    first = run_controlled(ControlledRunSpec(code=code, inputs={"x": 1}))
    second = run_controlled(ControlledRunSpec(code=code, inputs={"x": 2}))
    assert first.status == "ok"
    assert second.status == "ok"
    assert first.stdout.strip() == "1"
    assert second.stdout.strip() == "2"


def test_controlled_run_spec_and_precheck_rules() -> None:
    with pytest.raises(ValueError):
        ControlledRunSpec(code="x = 1", input_files={"../escape.txt": "bad"})
    with pytest.raises(ValueError):
        ControlledRunSpec(code="x = 1", input_files={"helper.py": "print(1)"})
    with pytest.raises(ValueError):
        ControlledRunSpec(code="x = 1", extra_env={"BAD=KEY": "1"})

    assert ast_precheck('if __name__ == "__main__":\n    x = 1\n') == ()
    assert any("open()" in f for f in ast_precheck('open("../secret.txt")\n'))
    assert any("open()" in f for f in ast_precheck("p = 'a.txt'\nopen(p)\n"))
    assert any("__class__" in f for f in ast_precheck("x = ().__class__\n"))
    assert any("语法错误" in f for f in ast_precheck("def broken(:\n"))


def test_calculation_normal_rectangle_area(tmp_path: Path) -> None:
    code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    data = json.load(f)

area = data["width"]["value"] * data["height"]["value"]
print(json.dumps({"area": {"value": area, "unit": "m^2"}}))
"""
    spec = CalculationSpec(
        calc_id="rect_area_ok",
        title="矩形面积计算",
        code=code,
        inputs=(
            CalculationInput(name="width", value=3.0, unit="m", source="design"),
            CalculationInput(name="height", value=2.0, unit="m", source="design"),
        ),
        outputs=(CalculationOutput(name="area", unit="m^2", description="矩形面积"),),
        method="area = width * height",
    )

    outcome = run_calculation(spec, tmp_path)
    assert isinstance(outcome, CalculationOutcome)
    assert outcome.status == "ok"
    assert outcome.results["area"]["value"] == pytest.approx(6.0)
    assert outcome.results["area"]["unit"] == "m^2"

    artifact_dir = Path(outcome.artifact_dir)
    expected_files = (
        "validated_inputs.json",
        "calculation_spec.json",
        "result.json",
        "runtime.log",
        "unit_check.json",
    )
    for filename in expected_files:
        assert (artifact_dir / filename).is_file()

    validated = json.loads((artifact_dir / "validated_inputs.json").read_text(encoding="utf-8"))
    assert validated["status"] == "ok"
    si_by_name = {item["name"]: item["si_value"] for item in validated["inputs"]}
    assert si_by_name["width"] == pytest.approx(3.0)
    assert si_by_name["height"] == pytest.approx(2.0)

    unit_check = json.loads((artifact_dir / "unit_check.json").read_text(encoding="utf-8"))
    assert unit_check["status"] == "pass"

    result_doc = json.loads((artifact_dir / "result.json").read_text(encoding="utf-8"))
    assert result_doc["status"] == "ok"
    assert result_doc["results"]["area"]["value"] == pytest.approx(6.0)


def test_calculation_unit_conversion(tmp_path: Path) -> None:
    code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    _ = json.load(f)

print(json.dumps({"length": {"value": 1500, "unit": "mm"}}))
"""
    spec = CalculationSpec(
        calc_id="length_mm_to_m",
        title="毫米换算为米",
        code=code,
        inputs=(CalculationInput(name="x", value=1.0, unit="m"),),
        outputs=(CalculationOutput(name="length", unit="m"),),
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "ok"
    assert outcome.results["length"]["value"] == pytest.approx(1.5)
    assert outcome.results["length"]["unit"] == "m"

    unit_check = json.loads((Path(outcome.artifact_dir) / "unit_check.json").read_text(encoding="utf-8"))
    assert unit_check["status"] == "pass"
    assert unit_check["outputs"][0]["conversion"] == "ok"


def test_calculation_non_finite_input(tmp_path: Path) -> None:
    code = """
import json

print(json.dumps({"area": {"value": 1.0, "unit": "m^2"}}))
"""
    spec = CalculationSpec(
        calc_id="nan_input_case",
        title="非有限输入校验",
        code=code,
        inputs=(
            CalculationInput(name="width", value=float("nan"), unit="m"),
            CalculationInput(name="height", value=2.0, unit="m"),
        ),
        outputs=(CalculationOutput(name="area", unit="m^2"),),
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "input_invalid"
    assert outcome.results == {}

    artifact_dir = Path(outcome.artifact_dir)
    validated = json.loads((artifact_dir / "validated_inputs.json").read_text(encoding="utf-8"))
    assert validated["status"] == "invalid"
    by_name = {item["name"]: item for item in validated["inputs"]}
    assert "error" in by_name["width"]
    assert by_name["width"]["error"]
    assert by_name["width"]["si_value"] is None

    result_doc = json.loads((artifact_dir / "result.json").read_text(encoding="utf-8"))
    assert result_doc["status"] == "input_invalid"
    assert result_doc["results"] == {}


def test_calculation_unknown_input_unit(tmp_path: Path) -> None:
    code = """
import json

print(json.dumps({"length": {"value": 1.0, "unit": "m"}}))
"""
    spec = CalculationSpec(
        calc_id="unknown_unit_case",
        title="未知输入单位校验",
        code=code,
        inputs=(CalculationInput(name="x", value=1.0, unit="furlongx"),),
        outputs=(CalculationOutput(name="length", unit="m"),),
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "unit_error"
    assert outcome.results == {}

    artifact_dir = Path(outcome.artifact_dir)
    unit_check = json.loads((artifact_dir / "unit_check.json").read_text(encoding="utf-8"))
    assert unit_check["status"] == "fail"
    assert unit_check["inputs"][0]["parse"] == "error"


def test_calculation_incompatible_output_unit(tmp_path: Path) -> None:
    code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    _ = json.load(f)

print(json.dumps({"area": {"value": 6.0, "unit": "kg"}}))
"""
    spec = CalculationSpec(
        calc_id="incompatible_unit_case",
        title="输出量纲不兼容校验",
        code=code,
        inputs=(
            CalculationInput(name="width", value=3.0, unit="m"),
            CalculationInput(name="height", value=2.0, unit="m"),
        ),
        outputs=(CalculationOutput(name="area", unit="m^2"),),
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "unit_error"
    assert outcome.results == {}

    artifact_dir = Path(outcome.artifact_dir)
    unit_check = json.loads((artifact_dir / "unit_check.json").read_text(encoding="utf-8"))
    assert unit_check["status"] == "fail"
    assert unit_check["outputs"][0]["conversion"] == "error"


def test_calculation_execution_failed(tmp_path: Path) -> None:
    code = """
raise RuntimeError("boom")
"""
    spec = CalculationSpec(
        calc_id="runtime_error_case",
        title="脚本运行时异常",
        code=code,
        inputs=(CalculationInput(name="x", value=1.0, unit="m"),),
        outputs=(CalculationOutput(name="y", unit="m"),),
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "execution_failed"
    assert outcome.results == {}

    artifact_dir = Path(outcome.artifact_dir)
    runtime_log = (artifact_dir / "runtime.log").read_text(encoding="utf-8")
    assert "RuntimeError" in runtime_log
    assert "boom" in runtime_log

    result_doc = json.loads((artifact_dir / "result.json").read_text(encoding="utf-8"))
    assert result_doc["status"] == "execution_failed"
    assert result_doc["results"] == {}


def test_calculation_no_stale_result_on_rerun(tmp_path: Path) -> None:
    ok_code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    data = json.load(f)

area = data["width"]["value"] * data["height"]["value"]
print(json.dumps({"area": {"value": area, "unit": "m^2"}}))
"""
    fail_code = """
raise RuntimeError("second run failed")
"""
    common_inputs = (
        CalculationInput(name="width", value=3.0, unit="m"),
        CalculationInput(name="height", value=2.0, unit="m"),
    )
    common_outputs = (CalculationOutput(name="area", unit="m^2"),)

    first = run_calculation(
        CalculationSpec(
            calc_id="shared_calc_id",
            title="首次成功运行",
            code=ok_code,
            inputs=common_inputs,
            outputs=common_outputs,
        ),
        tmp_path,
    )
    assert first.status == "ok"
    assert first.results["area"]["value"] == pytest.approx(6.0)

    second = run_calculation(
        CalculationSpec(
            calc_id="shared_calc_id",
            title="二次失败运行",
            code=fail_code,
            inputs=common_inputs,
            outputs=common_outputs,
        ),
        tmp_path,
    )
    assert second.status == "execution_failed"
    assert second.results == {}

    result_doc = json.loads((Path(second.artifact_dir) / "result.json").read_text(encoding="utf-8"))
    assert result_doc["status"] == "execution_failed"
    assert result_doc["results"] == {}


def test_calculation_numeric_check_details(tmp_path: Path) -> None:
    code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    data = json.load(f)

area = data["width"]["value"] * data["height"]["value"]
print(json.dumps({"area": {"value": area, "unit": "m^2"}}))
"""
    spec = CalculationSpec(
        calc_id="rect_numeric_check",
        title="矩形面积数值核验",
        code=code,
        inputs=(
            CalculationInput(name="width", value=3.0, unit="m"),
            CalculationInput(name="height", value=2.0, unit="m"),
        ),
        outputs=(CalculationOutput(name="area", unit="m^2"),),
        tolerance=ToleranceSpec(task_rel_tol=1e-6),
        cross_check_expected={"area": 6.0},
        sig_figs=4,
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "ok"

    artifact_dir = Path(outcome.artifact_dir)
    numeric_check = json.loads((artifact_dir / "numeric_check.json").read_text(encoding="utf-8"))
    assert numeric_check["status"] == "pass"
    out_entry = numeric_check["outputs"][0]
    assert out_entry["name"] == "area"
    assert out_entry["finite"] is True
    assert out_entry["residual_vs_expected"] == pytest.approx(0.0, abs=1e-12)
    assert "6" in out_entry["formatted"]
    assert numeric_check["convergence"]["status"] == "not_run"
    assert numeric_check["limiting_cases"]["status"] == "not_run"


def test_calculation_cross_check_pass_and_deliverable_bound(tmp_path: Path) -> None:
    code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    data = json.load(f)

area = data["width"]["value"] * data["height"]["value"]
print(json.dumps({"area": {"value": area, "unit": "m^2"}}))
"""
    spec = CalculationSpec(
        calc_id="rect_cross_check_bound",
        title="矩形面积独立复核与交付绑定",
        code=code,
        inputs=(
            CalculationInput(name="width", value=3.0, unit="m"),
            CalculationInput(name="height", value=2.0, unit="m"),
        ),
        outputs=(CalculationOutput(name="area", unit="m^2"),),
        tolerance=ToleranceSpec(task_rel_tol=1e-6),
        cross_check_expected={"area": 6.0},
        deliverable_map={"area": "report section 3.2"},
        sig_figs=4,
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "ok"

    artifact_dir = Path(outcome.artifact_dir)
    expected_files = (
        "validated_inputs.json",
        "calculation_spec.json",
        "result.json",
        "runtime.log",
        "unit_check.json",
        "numeric_check.json",
        "cross_check.json",
        "result_to_deliverable_map.json",
    )
    for filename in expected_files:
        assert (artifact_dir / filename).is_file()

    cross_check = json.loads((artifact_dir / "cross_check.json").read_text(encoding="utf-8"))
    assert cross_check["status"] == "pass"

    dmap = json.loads((artifact_dir / "result_to_deliverable_map.json").read_text(encoding="utf-8"))
    assert dmap["status"] == "bound"
    assert dmap["entries"][0]["value"] == pytest.approx(6.0)
    assert dmap["entries"][0]["deliverable"] == "report section 3.2"
    assert dmap["entries"][0]["status"] == "bound"


def test_calculation_cross_check_failed_blocks_deliverable(tmp_path: Path) -> None:
    code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    data = json.load(f)

area = data["width"]["value"] * data["height"]["value"]
print(json.dumps({"area": {"value": area, "unit": "m^2"}}))
"""
    spec = CalculationSpec(
        calc_id="rect_cross_check_fail",
        title="矩形面积独立复核不通过",
        code=code,
        inputs=(
            CalculationInput(name="width", value=3.0, unit="m"),
            CalculationInput(name="height", value=2.0, unit="m"),
        ),
        outputs=(CalculationOutput(name="area", unit="m^2"),),
        tolerance=ToleranceSpec(task_rel_tol=1e-6),
        cross_check_expected={"area": 7.0},
        deliverable_map={"area": "report section 3.2"},
        sig_figs=4,
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "cross_check_failed"
    assert outcome.results == {}

    artifact_dir = Path(outcome.artifact_dir)
    cross_check = json.loads((artifact_dir / "cross_check.json").read_text(encoding="utf-8"))
    assert cross_check["status"] == "fail"
    assert cross_check["checks"][0]["value"] == pytest.approx(6.0)
    assert cross_check["checks"][0]["expected"] == pytest.approx(7.0)

    dmap = json.loads((artifact_dir / "result_to_deliverable_map.json").read_text(encoding="utf-8"))
    assert dmap["status"] == "blocked"
    assert dmap["entries"][0]["value"] is None


def test_calculation_numeric_error_infinite_output(tmp_path: Path) -> None:
    code = """
import json

print(json.dumps({"area": float("inf")}))
"""
    spec = CalculationSpec(
        calc_id="rect_numeric_inf",
        title="输出无穷大数值异常",
        code=code,
        inputs=(
            CalculationInput(name="width", value=3.0, unit="m"),
            CalculationInput(name="height", value=2.0, unit="m"),
        ),
        outputs=(CalculationOutput(name="area", unit="m^2"),),
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "numeric_error"
    assert outcome.results == {}

    artifact_dir = Path(outcome.artifact_dir)
    numeric_check = json.loads((artifact_dir / "numeric_check.json").read_text(encoding="utf-8"))
    assert numeric_check["status"] == "fail"
    assert numeric_check["outputs"][0]["finite"] is False


def test_calculation_optional_checks_not_provided(tmp_path: Path) -> None:
    code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    data = json.load(f)

area = data["width"]["value"] * data["height"]["value"]
print(json.dumps({"area": {"value": area, "unit": "m^2"}}))
"""
    spec = CalculationSpec(
        calc_id="rect_minimal_spec",
        title="未提供复核与交付映射",
        code=code,
        inputs=(
            CalculationInput(name="width", value=3.0, unit="m"),
            CalculationInput(name="height", value=2.0, unit="m"),
        ),
        outputs=(CalculationOutput(name="area", unit="m^2"),),
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "ok"

    artifact_dir = Path(outcome.artifact_dir)
    cross_check = json.loads((artifact_dir / "cross_check.json").read_text(encoding="utf-8"))
    assert cross_check["status"] == "not_run"

    dmap = json.loads((artifact_dir / "result_to_deliverable_map.json").read_text(encoding="utf-8"))
    assert dmap["status"] == "not_provided"

    numeric_check = json.loads((artifact_dir / "numeric_check.json").read_text(encoding="utf-8"))
    assert numeric_check["status"] == "pass"


def test_benchmark_simply_supported_beam_deflection(tmp_path: Path) -> None:
    code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    data = json.load(f)

w = data["w"]["value"]
span = data["L"]["value"]
e_mod = data["E"]["value"]
inertia = data["I"]["value"]
deflection = 5.0 * w * (span ** 4) / (384.0 * e_mod * inertia)
print(json.dumps({"deflection": {"value": deflection, "unit": "m"}}))
"""
    expected_deflection = 5 * 10000 * (6**4) / (384 * 2.0e11 * 8.33e-6)
    spec = CalculationSpec(
        calc_id="bench_beam_deflection",
        title="简支梁均布荷载跨中挠度基准",
        code=code,
        inputs=(
            CalculationInput(name="w", value=10000.0, unit="N/m", source="benchmark"),
            CalculationInput(name="L", value=6.0, unit="m", source="benchmark"),
            CalculationInput(name="E", value=2.0e11, unit="Pa", source="benchmark"),
            CalculationInput(name="I", value=8.33e-6, unit="m^4", source="benchmark"),
        ),
        outputs=(CalculationOutput(name="deflection", unit="m", description="跨中最大挠度"),),
        method="delta = 5*w*L^4/(384*E*I)",
        tolerance=ToleranceSpec(task_rel_tol=1e-9),
        cross_check_expected={"deflection": expected_deflection},
        deliverable_map={"deflection": "structural calc section 2.1"},
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "ok"
    assert outcome.results["deflection"]["unit"] == "m"
    assert outcome.results["deflection"]["value"] == pytest.approx(expected_deflection, rel=1e-9)

    artifact_dir = Path(outcome.artifact_dir)
    cross_check = json.loads((artifact_dir / "cross_check.json").read_text(encoding="utf-8"))
    assert cross_check["status"] == "pass"

    dmap = json.loads((artifact_dir / "result_to_deliverable_map.json").read_text(encoding="utf-8"))
    assert dmap["status"] == "bound"


def test_benchmark_hydrostatic_pressure_with_unit_conversion(tmp_path: Path) -> None:
    code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    data = json.load(f)

rho = data["rho"]["value"]
g = data["g"]["value"]
h = data["h"]["value"]
pressure_pa = rho * g * h
print(json.dumps({"pressure": {"value": pressure_pa, "unit": "Pa"}}))
"""
    expected_kpa = (1000.0 * 9.81 * 10.0) / 1000.0
    spec = CalculationSpec(
        calc_id="bench_hydrostatic_pressure",
        title="静水压力基准（含 Pa->kPa 换算）",
        code=code,
        inputs=(
            CalculationInput(name="rho", value=1000.0, unit="kg/m^3", source="benchmark"),
            CalculationInput(name="g", value=9.81, unit="m/s^2", source="benchmark"),
            CalculationInput(name="h", value=10.0, unit="m", source="benchmark"),
        ),
        outputs=(CalculationOutput(name="pressure", unit="kPa", description="静水压力"),),
        method="p = rho * g * h",
        tolerance=ToleranceSpec(task_rel_tol=1e-9),
        cross_check_expected={"pressure": expected_kpa},
        deliverable_map={"pressure": "hydraulics table 4.1"},
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "ok"
    assert outcome.results["pressure"]["unit"] == "kPa"
    assert outcome.results["pressure"]["value"] == pytest.approx(expected_kpa, rel=1e-9)

    artifact_dir = Path(outcome.artifact_dir)
    unit_check = json.loads((artifact_dir / "unit_check.json").read_text(encoding="utf-8"))
    assert unit_check["status"] == "pass"
    assert unit_check["outputs"][0]["conversion"] == "ok"

    cross_check = json.loads((artifact_dir / "cross_check.json").read_text(encoding="utf-8"))
    assert cross_check["status"] == "pass"

    dmap = json.loads((artifact_dir / "result_to_deliverable_map.json").read_text(encoding="utf-8"))
    assert dmap["status"] == "bound"


def test_benchmark_electrical_power(tmp_path: Path) -> None:
    code = """
import json

with open("inputs.json", encoding="utf-8") as f:
    data = json.load(f)

voltage = data["V"]["value"]
resistance = data["R"]["value"]
power = (voltage ** 2) / resistance
print(json.dumps({"power": {"value": power, "unit": "W"}}))
"""
    expected_w = (220.0**2) / 48.4
    spec = CalculationSpec(
        calc_id="bench_electrical_power",
        title="电阻电功率基准",
        code=code,
        inputs=(
            CalculationInput(name="V", value=220.0, unit="V", source="benchmark"),
            CalculationInput(name="R", value=48.4, unit="ohm", source="benchmark"),
        ),
        outputs=(CalculationOutput(name="power", unit="W", description="耗散电功率"),),
        method="P = V^2 / R",
        tolerance=ToleranceSpec(task_rel_tol=1e-9),
        cross_check_expected={"power": expected_w},
        deliverable_map={"power": "electrical load schedule 5.3"},
    )

    outcome = run_calculation(spec, tmp_path)
    assert outcome.status == "ok"
    assert outcome.results["power"]["unit"] == "W"
    assert outcome.results["power"]["value"] == pytest.approx(expected_w, rel=1e-9)

    artifact_dir = Path(outcome.artifact_dir)
    cross_check = json.loads((artifact_dir / "cross_check.json").read_text(encoding="utf-8"))
    assert cross_check["status"] == "pass"

    dmap = json.loads((artifact_dir / "result_to_deliverable_map.json").read_text(encoding="utf-8"))
    assert dmap["status"] == "bound"
