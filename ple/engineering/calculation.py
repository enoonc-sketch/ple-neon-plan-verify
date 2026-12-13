"""工程计算编排与产物落盘模块。

七件计算产物契约（全部已实现，含 ``runtime.log`` 共 8 个落盘文件）：
1. ``validated_inputs.json``（输入冻结，schema: ``validated_inputs/1``）。
2. ``calculation_spec.json``（模型定义，schema: ``calculation_spec/1``）。
3. ``result.json`` + ``runtime.log``（执行结果与运行日志，schema: ``result/1``）。
4. ``unit_check.json``（量纲核验，schema: ``unit_check/1``）。
5. ``numeric_check.json``（数值核验，schema: ``numeric_check/1``）。
6. ``cross_check.json``（独立复核，schema: ``cross_check/1``）。
7. ``result_to_deliverable_map.json``（交付绑定，schema: ``result_to_deliverable_map/1``）。

脚本契约：
- 输入：脚本读取工作目录下的 ``inputs.json``，结构为 ``{name: {"value": float, "unit": str}}``。
- 输出：脚本向 ``stdout`` 打印恰好一个 JSON 对象，结构为
  ``{输出名: 数值 或 {"value": 数值, "unit": str}}``。

``CalculationOutcome.status`` 全集、含义与判定优先级（``execution_failed > unit_error > numeric_error
> cross_check_failed > ok``；输入阶段先判 ``input_invalid`` / ``unit_error``）：
- ``ok``：输入校验、受控执行、输出解析、量纲核验、数值核验与独立复核全部通过，
  ``results`` 包含最终换算结果。
- ``input_invalid``：输入值非有限（NaN/Inf）或非合法数值（运行层判定，不在规格层抛异常）。
- ``unit_error``：输入单位解析失败、声明输出单位解析失败、输出单位换算量纲不兼容，
  或可选 ``pint`` 交叉核对与单位注册表不一致。
- ``execution_failed``：受控执行状态非 ``ok``，或 ``stdout`` 不是恰好一个 JSON 对象，
  或缺少声明输出，或输出值非数值（含 bool）。
- ``numeric_error``：脚本输出的数值非有限（NaN/Inf），或单位换算后结果非有限；
  此时 ``results`` 为空，``numeric_check.json`` 记为 ``fail`` 并标明非有限输出。
- ``cross_check_failed``：提供了 ``cross_check_expected``，但任一复核项超出四要素容差、
  触发近零容差违规，或包含未在 ``outputs`` 中声明的输出名；此时 ``results`` 为空，
  实际计算值保留在 ``cross_check.json`` 中供审计。

防串结果与失败落盘原则：
- 每次调用 ``run_calculation`` 开跑前会清空目标目录内全部已知产物文件，绝不将上一次的输出当作新结果。
- 无论成功或任一阶段失败，全部 8 个产物文件都会齐全落盘；所有非 ``ok`` 状态的 ``results``
  均为空字典 ``{}``，且所有 JSON 产物内容保持确定性（不写入时间戳或耗时，耗时仅记录在 ``runtime.log``）。
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ple.engineering.controlled_run import ControlledRunResult, ControlledRunSpec, run_controlled
from ple.engineering.tolerance import ToleranceSpec, check_within_tolerance
from ple.engineering.units import (
    DimensionalError,
    Quantity,
    convert,
    format_value,
    parse_unit,
    pint_check,
)

VALID_STATUSES: frozenset[str] = frozenset(
    {
        "ok",
        "input_invalid",
        "unit_error",
        "execution_failed",
        "numeric_error",
        "cross_check_failed",
    }
)

_ALL_ARTIFACT_FILENAMES: tuple[str, ...] = (
    "validated_inputs.json",
    "calculation_spec.json",
    "result.json",
    "runtime.log",
    "unit_check.json",
    "numeric_check.json",
    "cross_check.json",
    "result_to_deliverable_map.json",
)


@dataclass(frozen=True)
class CalculationInput:
    """单个计算输入项定义。"""

    name: str
    value: float
    unit: str
    source: str = ""


@dataclass(frozen=True)
class CalculationOutput:
    """单个声明计算输出项定义。"""

    name: str
    unit: str
    description: str = ""


@dataclass(frozen=True)
class CalculationSpec:
    """单次工程计算的完整规格定义。

    ``__post_init__`` 仅校验结构约束（标识非空、输入输出非空且不重名、有效数字与超时合法、
    ``cross_check_expected`` 与 ``tolerance`` 配对）；输入值是否有限由 ``run_calculation`` 在运行层校验。
    """

    calc_id: str
    title: str
    code: str
    inputs: tuple[CalculationInput, ...]
    outputs: tuple[CalculationOutput, ...]
    method: str = ""
    standard: str = ""
    boundaries: str = ""
    limitations: str = ""
    tolerance: ToleranceSpec | None = None
    cross_check_expected: dict[str, float] | None = None
    deliverable_map: dict[str, str] | None = None
    sig_figs: int = 4
    timeout_sec: float = 120.0

    def __post_init__(self) -> None:
        if not self.calc_id or not self.calc_id.strip():
            raise ValueError("calc_id 不能为空。")

        if not self.inputs:
            raise ValueError("inputs 不能为空。")
        seen_inputs: set[str] = set()
        for inp in self.inputs:
            if not inp.name or not inp.name.strip():
                raise ValueError("输入项 name 不能为空。")
            if inp.name in seen_inputs:
                raise ValueError(f"输入项名称重复：{inp.name!r}")
            seen_inputs.add(inp.name)

        if not self.outputs:
            raise ValueError("outputs 不能为空。")
        seen_outputs: set[str] = set()
        for out in self.outputs:
            if not out.name or not out.name.strip():
                raise ValueError("输出项 name 不能为空。")
            if out.name in seen_outputs:
                raise ValueError(f"输出项名称重复：{out.name!r}")
            seen_outputs.add(out.name)

        if isinstance(self.sig_figs, bool) or self.sig_figs < 1:
            raise ValueError(f"sig_figs 必须为大于等于 1 的整数，实际收到 {self.sig_figs!r}")

        if isinstance(self.timeout_sec, bool) or not math.isfinite(self.timeout_sec) or self.timeout_sec <= 0.0:
            raise ValueError(f"timeout_sec 必须为大于 0 的有限数，实际收到 {self.timeout_sec!r}")

        if self.cross_check_expected is not None and self.tolerance is None:
            raise ValueError("设置 cross_check_expected 时必须同时提供 tolerance。")


@dataclass(frozen=True)
class CalculationOutcome:
    """工程计算运行结果汇总。"""

    calc_id: str
    status: str
    artifact_dir: str
    artifacts: dict[str, str]
    results: dict[str, dict[str, Any]]
    detail: str

    def to_dict(self) -> dict[str, Any]:
        """返回普通 dict。"""
        return {
            "calc_id": self.calc_id,
            "status": self.status,
            "artifact_dir": self.artifact_dir,
            "artifacts": dict(self.artifacts),
            "results": {name: dict(item) for name, item in self.results.items()},
            "detail": self.detail,
        }


def _to_finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _classify_number(value: object) -> tuple[str, float | None]:
    """区分有限数值、非有限数值与非数值（bool 视为非数值）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ("non_numeric", None)
    fval = float(value)
    if math.isfinite(fval):
        return ("finite", fval)
    return ("non_finite", fval)


def _safe_json_number(value: object) -> object:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        fval = float(value)
        if math.isfinite(fval):
            return fval
        if math.isnan(fval):
            return "nan"
        return "-inf" if fval < 0.0 else "inf"
    return repr(value)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    content = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    path.write_text(content, encoding="utf-8")


def _format_unexecuted_log(calc_id: str, reason: str) -> str:
    return (
        "=== 受控执行日志（未执行）===\n"
        f"calc_id: {calc_id}\n"
        "status: not_executed\n"
        f"detail: {reason}\n"
    )


def _format_executed_log(calc_id: str, run_result: ControlledRunResult) -> str:
    env_keys_str = ", ".join(run_result.env_keys) if run_result.env_keys else "(none)"
    findings_block = "\n".join(run_result.precheck_findings) if run_result.precheck_findings else "无"
    return (
        "=== 受控执行摘要 ===\n"
        f"calc_id: {calc_id}\n"
        f"status: {run_result.status}\n"
        f"returncode: {run_result.returncode}\n"
        f"duration_sec: {run_result.duration_sec:.6f}\n"
        f"python_executable: {run_result.python_executable}\n"
        f"env_keys: {env_keys_str}\n"
        f"detail: {run_result.detail}\n\n"
        "=== AST 预检发现 ===\n"
        f"{findings_block}\n\n"
        "=== STDOUT ===\n"
        f"{run_result.stdout}\n\n"
        "=== STDERR ===\n"
        f"{run_result.stderr}\n"
    )


def _build_spec_payload(spec: CalculationSpec) -> dict[str, Any]:
    code_sha256 = hashlib.sha256(spec.code.encode("utf-8")).hexdigest()
    return {
        "schema": "calculation_spec/1",
        "calc_id": spec.calc_id,
        "title": spec.title,
        "method": spec.method,
        "standard": spec.standard,
        "boundaries": spec.boundaries,
        "limitations": spec.limitations,
        "code": spec.code,
        "code_sha256": code_sha256,
        "inputs": [inp.name for inp in spec.inputs],
        "outputs": [
            {
                "name": out.name,
                "unit": out.unit,
                "description": out.description,
            }
            for out in spec.outputs
        ],
        "tolerance": spec.tolerance.to_dict() if spec.tolerance is not None else None,
        "timeout_sec": spec.timeout_sec,
    }


def _build_result_payload(
    calc_id: str,
    status: str,
    results: dict[str, dict[str, Any]],
    detail: str,
) -> dict[str, Any]:
    return {
        "schema": "result/1",
        "calc_id": calc_id,
        "status": status,
        "results": results,
        "detail": detail,
    }


def _build_unit_check_payload(
    calc_id: str,
    status: str,
    input_checks: list[dict[str, Any]],
    output_checks: list[dict[str, Any]],
    detail: str,
) -> dict[str, Any]:
    return {
        "schema": "unit_check/1",
        "calc_id": calc_id,
        "status": status,
        "detail": detail,
        "inputs": input_checks,
        "outputs": output_checks,
    }


def _build_numeric_check_payload(
    calc_id: str,
    status: str,
    outputs: list[dict[str, Any]],
    detail: str,
) -> dict[str, Any]:
    return {
        "schema": "numeric_check/1",
        "calc_id": calc_id,
        "status": status,
        "outputs": outputs,
        "convergence": {
            "status": "not_run",
            "detail": "单次确定性计算无迭代收敛过程",
        },
        "limiting_cases": {
            "status": "not_run",
            "detail": "未提供极限工况定义",
        },
        "detail": detail,
    }


def _build_cross_check_payload(
    spec: CalculationSpec,
    status: str,
    checks: list[dict[str, Any]],
    detail: str,
) -> dict[str, Any]:
    return {
        "schema": "cross_check/1",
        "calc_id": spec.calc_id,
        "status": status,
        "tolerance": spec.tolerance.to_dict() if spec.tolerance is not None else None,
        "checks": checks,
        "detail": detail,
    }


def _build_cross_check_not_run_payload(spec: CalculationSpec, reason: str) -> dict[str, Any]:
    if spec.cross_check_expected is None:
        detail = "未提供独立复核期望值（cross_check_expected 为 None），未执行独立复核。"
    else:
        detail = reason
    return _build_cross_check_payload(spec, "not_run", [], detail)


def _build_deliverable_map_payload(
    spec: CalculationSpec,
    outcome_status: str,
    final_results: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if spec.deliverable_map is None:
        return {
            "schema": "result_to_deliverable_map/1",
            "calc_id": spec.calc_id,
            "status": "not_provided",
            "entries": [],
            "detail": "未提供交付物映射（deliverable_map 为 None）。",
        }

    declared_names = {out.name for out in spec.outputs}
    undeclared_keys = [key for key in spec.deliverable_map if key not in declared_names]
    undeclared_suffix = (
        f"；deliverable_map 包含未声明的输出名：{', '.join(undeclared_keys)}"
        if undeclared_keys
        else ""
    )

    entries: list[dict[str, Any]] = []
    if outcome_status != "ok":
        for out in spec.outputs:
            raw_target = spec.deliverable_map.get(out.name)
            target = raw_target if raw_target is not None and raw_target.strip() else None
            entries.append(
                {
                    "name": out.name,
                    "value": None,
                    "unit": out.unit,
                    "deliverable": target,
                    "status": "blocked",
                    "detail": f"计算状态为 {outcome_status}，交付绑定被阻断。",
                }
            )
        detail = f"计算未通过（status={outcome_status}），全部输出交付绑定被阻断{undeclared_suffix}。"
        return {
            "schema": "result_to_deliverable_map/1",
            "calc_id": spec.calc_id,
            "status": "blocked",
            "entries": entries,
            "detail": detail,
        }

    bound_count = 0
    for out in spec.outputs:
        res_item = final_results[out.name]
        raw_target = spec.deliverable_map.get(out.name)
        if raw_target is not None and raw_target.strip():
            bound_count += 1
            entries.append(
                {
                    "name": out.name,
                    "value": res_item["value"],
                    "unit": res_item["unit"],
                    "deliverable": raw_target,
                    "status": "bound",
                    "detail": f"已绑定到交付物位置：{raw_target}",
                }
            )
        else:
            entries.append(
                {
                    "name": out.name,
                    "value": res_item["value"],
                    "unit": res_item["unit"],
                    "deliverable": None,
                    "status": "unbound",
                    "detail": "deliverable_map 中未指定该输出的交付物位置。",
                }
            )

    total_outputs = len(spec.outputs)
    if bound_count == total_outputs:
        overall_status = "bound"
        detail = f"全部 {total_outputs} 项声明输出已完成交付物绑定{undeclared_suffix}。"
    else:
        overall_status = "partial"
        detail = f"已完成 {bound_count}/{total_outputs} 项声明输出的交付物绑定{undeclared_suffix}。"

    return {
        "schema": "result_to_deliverable_map/1",
        "calc_id": spec.calc_id,
        "status": overall_status,
        "entries": entries,
        "detail": detail,
    }


def _unexecuted_output_checks(spec: CalculationSpec, detail: str) -> list[dict[str, Any]]:
    return [
        {
            "name": out.name,
            "declared_unit": out.unit,
            "script_unit": None,
            "conversion": "not_needed",
            "pint": "not_needed",
            "detail": detail,
        }
        for out in spec.outputs
    ]


def _compute_residual(value: float, expected_map: dict[str, float] | None, name: str) -> object:
    if expected_map is None or name not in expected_map:
        return None
    exp_raw = expected_map[name]
    exp_float = _to_finite_float(exp_raw)
    if exp_float is None:
        return None
    diff = value - exp_float
    return _safe_json_number(diff)


def run_calculation(spec: CalculationSpec, workdir: str | Path) -> CalculationOutcome:
    """按七件产物契约执行工程计算并将全部 8 个文件确定性落盘。"""
    artifact_dir = Path(workdir) / spec.calc_id
    artifact_dir.mkdir(parents=True, exist_ok=True)

    for filename in _ALL_ARTIFACT_FILENAMES:
        stale = artifact_dir / filename
        if stale.exists():
            stale.unlink()

    validated_inputs_path = artifact_dir / "validated_inputs.json"
    calculation_spec_path = artifact_dir / "calculation_spec.json"
    result_path = artifact_dir / "result.json"
    runtime_log_path = artifact_dir / "runtime.log"
    unit_check_path = artifact_dir / "unit_check.json"
    numeric_check_path = artifact_dir / "numeric_check.json"
    cross_check_path = artifact_dir / "cross_check.json"
    deliverable_map_path = artifact_dir / "result_to_deliverable_map.json"

    artifacts: dict[str, str] = {
        "validated_inputs": str(validated_inputs_path),
        "calculation_spec": str(calculation_spec_path),
        "result": str(result_path),
        "runtime_log": str(runtime_log_path),
        "unit_check": str(unit_check_path),
        "numeric_check": str(numeric_check_path),
        "cross_check": str(cross_check_path),
        "result_to_deliverable_map": str(deliverable_map_path),
    }

    def _finish_early(
        outcome_status: str,
        detail: str,
        numeric_reason: str,
        cross_reason: str,
    ) -> CalculationOutcome:
        _write_json(
            numeric_check_path,
            _build_numeric_check_payload(spec.calc_id, "not_run", [], numeric_reason),
        )
        _write_json(
            cross_check_path,
            _build_cross_check_not_run_payload(spec, cross_reason),
        )
        _write_json(
            deliverable_map_path,
            _build_deliverable_map_payload(spec, outcome_status, {}),
        )
        _write_json(result_path, _build_result_payload(spec.calc_id, outcome_status, {}, detail))
        return CalculationOutcome(
            calc_id=spec.calc_id,
            status=outcome_status,
            artifact_dir=str(artifact_dir),
            artifacts=artifacts,
            results={},
            detail=detail,
        )

    _write_json(calculation_spec_path, _build_spec_payload(spec))

    # 1. 输入冻结与校验（数值有限性 + 单位解析 + SI 换算）
    validated_entries: list[dict[str, Any]] = []
    input_unit_checks: list[dict[str, Any]] = []
    input_invalid_reasons: list[str] = []
    input_unit_reasons: list[str] = []

    for inp in spec.inputs:
        item_errors: list[str] = []
        val_float = _to_finite_float(inp.value)
        if val_float is None:
            msg = f"输入 {inp.name} 的值非有限或非数值：{inp.value!r}"
            item_errors.append(msg)
            input_invalid_reasons.append(msg)

        unit_ok = True
        unit_err = ""
        try:
            parse_unit(inp.unit)
        except DimensionalError as exc:
            unit_ok = False
            unit_err = str(exc)
            msg = f"输入 {inp.name} 的单位 {inp.unit!r} 解析失败：{unit_err}"
            item_errors.append(msg)
            input_unit_reasons.append(msg)

        si_value: float | None = None
        if val_float is not None and unit_ok:
            try:
                computed_si = float(Quantity(val_float, inp.unit).si_value)
            except DimensionalError as exc:
                unit_ok = False
                unit_err = str(exc)
                msg = f"输入 {inp.name} 换算 SI 值失败：{unit_err}"
                item_errors.append(msg)
                input_unit_reasons.append(msg)
            else:
                if math.isfinite(computed_si):
                    si_value = computed_si
                else:
                    msg = f"输入 {inp.name} 的 SI 换算结果非有限：{computed_si!r}"
                    item_errors.append(msg)
                    input_invalid_reasons.append(msg)

        entry: dict[str, Any] = {
            "name": inp.name,
            "value": _safe_json_number(inp.value),
            "unit": inp.unit,
            "source": inp.source,
            "si_value": si_value,
        }
        if item_errors:
            entry["error"] = "；".join(item_errors)
        validated_entries.append(entry)

        input_unit_checks.append(
            {
                "name": inp.name,
                "unit": inp.unit,
                "parse": "ok" if unit_ok else "error",
                "detail": "单位解析成功" if unit_ok else f"单位解析失败：{unit_err}",
            }
        )

    inputs_valid = not input_invalid_reasons and not input_unit_reasons
    _write_json(
        validated_inputs_path,
        {
            "schema": "validated_inputs/1",
            "calc_id": spec.calc_id,
            "status": "ok" if inputs_valid else "invalid",
            "inputs": validated_entries,
        },
    )

    if not inputs_valid:
        if input_invalid_reasons:
            outcome_status = "input_invalid"
            detail = "；".join(input_invalid_reasons + input_unit_reasons)
        else:
            outcome_status = "unit_error"
            detail = "；".join(input_unit_reasons)

        _write_json(
            unit_check_path,
            _build_unit_check_payload(
                spec.calc_id,
                "fail",
                input_unit_checks,
                _unexecuted_output_checks(spec, "输入校验未通过，未执行脚本。"),
                f"输入校验未通过，未执行脚本：{detail}",
            ),
        )
        runtime_log_path.write_text(_format_unexecuted_log(spec.calc_id, detail), encoding="utf-8")
        return _finish_early(
            outcome_status,
            detail,
            f"输入校验未通过（{outcome_status}），未执行脚本，未执行数值核验。",
            f"输入校验未通过（{outcome_status}），未执行脚本，未执行独立复核。",
        )

    # 2. 执行前校验声明的输出单位均可解析
    declared_output_errors: dict[str, str] = {}
    for out in spec.outputs:
        try:
            parse_unit(out.unit)
        except DimensionalError as exc:
            declared_output_errors[out.name] = str(exc)

    if declared_output_errors:
        detail = "；".join(
            f"声明输出 {name} 的单位解析失败：{err}" for name, err in declared_output_errors.items()
        )
        pre_output_checks: list[dict[str, Any]] = []
        for out in spec.outputs:
            if out.name in declared_output_errors:
                pre_output_checks.append(
                    {
                        "name": out.name,
                        "declared_unit": out.unit,
                        "script_unit": None,
                        "conversion": "error",
                        "pint": "not_needed",
                        "detail": f"声明输出单位 {out.unit!r} 解析失败：{declared_output_errors[out.name]}",
                    }
                )
            else:
                pre_output_checks.append(
                    {
                        "name": out.name,
                        "declared_unit": out.unit,
                        "script_unit": None,
                        "conversion": "not_needed",
                        "pint": "not_needed",
                        "detail": "因存在其他无效声明输出单位，未执行脚本。",
                    }
                )
        _write_json(
            unit_check_path,
            _build_unit_check_payload(
                spec.calc_id,
                "fail",
                input_unit_checks,
                pre_output_checks,
                f"声明输出单位校验失败，未执行脚本：{detail}",
            ),
        )
        runtime_log_path.write_text(_format_unexecuted_log(spec.calc_id, detail), encoding="utf-8")
        return _finish_early(
            "unit_error",
            detail,
            "声明输出单位校验失败，未执行脚本，未执行数值核验。",
            "声明输出单位校验失败，未执行脚本，未执行独立复核。",
        )

    # 3. 受控执行
    controlled_inputs: dict[str, Any] = {
        inp.name: {"value": float(inp.value), "unit": inp.unit}
        for inp in spec.inputs
    }
    run_result = run_controlled(
        ControlledRunSpec(
            code=spec.code,
            inputs=controlled_inputs,
            timeout_sec=spec.timeout_sec,
        )
    )
    runtime_log_path.write_text(_format_executed_log(spec.calc_id, run_result), encoding="utf-8")

    if run_result.status != "ok":
        detail = f"受控执行未成功（status={run_result.status}）：{run_result.detail}"
        unit_reason = f"受控执行未成功（{run_result.status}），未执行到输出量纲核验。"
        _write_json(
            unit_check_path,
            _build_unit_check_payload(
                spec.calc_id,
                "fail",
                input_unit_checks,
                _unexecuted_output_checks(spec, unit_reason),
                unit_reason,
            ),
        )
        return _finish_early(
            "execution_failed",
            detail,
            f"受控执行未成功（{run_result.status}），未获得输出值，未执行数值核验。",
            f"受控执行未成功（{run_result.status}），未获得输出值，未执行独立复核。",
        )

    # 4. 解析 stdout（必须是恰好一个 JSON 对象）
    stdout_text = run_result.stdout.strip()
    parsed_stdout: object = None
    parse_error: str | None = None
    if not stdout_text:
        parse_error = "脚本 stdout 为空，未输出 JSON 对象。"
    else:
        try:
            parsed_stdout = json.loads(stdout_text)
        except json.JSONDecodeError as exc:
            parse_error = f"脚本 stdout 不是合法的单个 JSON 对象：{exc}"
        else:
            if not isinstance(parsed_stdout, dict):
                parse_error = f"脚本 stdout 必须为 JSON 对象，实际解析得到 {type(parsed_stdout).__name__}。"

    if parse_error is not None or not isinstance(parsed_stdout, dict):
        detail = parse_error if parse_error is not None else "脚本 stdout 解析失败。"
        unit_reason = f"stdout 解析失败，未执行到输出量纲核验：{detail}"
        _write_json(
            unit_check_path,
            _build_unit_check_payload(
                spec.calc_id,
                "fail",
                input_unit_checks,
                _unexecuted_output_checks(spec, unit_reason),
                unit_reason,
            ),
        )
        return _finish_early(
            "execution_failed",
            detail,
            f"stdout 解析失败，未获得输出值，未执行数值核验：{detail}",
            f"stdout 解析失败，未获得输出值，未执行独立复核：{detail}",
        )

    # 5. 输出项校验、单位换算、可选 pint 交叉核对与数值核验采样
    execution_errors: list[str] = []
    unit_errors: list[str] = []
    numeric_errors: list[str] = []
    output_unit_checks: list[dict[str, Any]] = []
    numeric_entries: list[dict[str, Any]] = []
    computed_results: dict[str, dict[str, Any]] = {}

    for out in spec.outputs:
        if out.name not in parsed_stdout:
            msg = f"脚本输出缺少声明项：{out.name}"
            execution_errors.append(msg)
            output_unit_checks.append(
                {
                    "name": out.name,
                    "declared_unit": out.unit,
                    "script_unit": None,
                    "conversion": "not_needed",
                    "pint": "not_needed",
                    "detail": msg,
                }
            )
            continue

        raw_item: object = parsed_stdout[out.name]
        raw_val: object
        script_unit: str | None
        if isinstance(raw_item, dict):
            if "value" not in raw_item:
                msg = f"输出 {out.name} 对象缺少 'value' 字段。"
                execution_errors.append(msg)
                output_unit_checks.append(
                    {
                        "name": out.name,
                        "declared_unit": out.unit,
                        "script_unit": None,
                        "conversion": "not_needed",
                        "pint": "not_needed",
                        "detail": msg,
                    }
                )
                continue
            raw_val = raw_item["value"]
            raw_unit: object = raw_item.get("unit")
            if raw_unit is not None and not isinstance(raw_unit, str):
                msg = f"输出 {out.name} 的 unit 字段必须为字符串或 null，实际收到 {raw_unit!r}。"
                execution_errors.append(msg)
                output_unit_checks.append(
                    {
                        "name": out.name,
                        "declared_unit": out.unit,
                        "script_unit": None,
                        "conversion": "not_needed",
                        "pint": "not_needed",
                        "detail": msg,
                    }
                )
                continue
            script_unit = raw_unit
        else:
            raw_val = raw_item
            script_unit = None

        num_kind, out_float = _classify_number(raw_val)
        if num_kind == "non_numeric" or out_float is None:
            msg = f"输出 {out.name} 的值必须为数值，实际收到 {raw_val!r}。"
            execution_errors.append(msg)
            output_unit_checks.append(
                {
                    "name": out.name,
                    "declared_unit": out.unit,
                    "script_unit": script_unit,
                    "conversion": "not_needed",
                    "pint": "not_needed",
                    "detail": msg,
                }
            )
            continue

        if num_kind == "non_finite":
            if script_unit is not None and script_unit != out.unit:
                try:
                    convert(1.0, script_unit, out.unit)
                except DimensionalError as exc:
                    umsg = f"输出 {out.name} 从 {script_unit!r} 换算到 {out.unit!r} 失败：{exc}"
                    unit_errors.append(umsg)
                    output_unit_checks.append(
                        {
                            "name": out.name,
                            "declared_unit": out.unit,
                            "script_unit": script_unit,
                            "conversion": "error",
                            "pint": "not_needed",
                            "detail": umsg,
                        }
                    )
                    continue
                output_unit_checks.append(
                    {
                        "name": out.name,
                        "declared_unit": out.unit,
                        "script_unit": script_unit,
                        "conversion": "not_needed",
                        "pint": "not_needed",
                        "detail": f"单位 {script_unit!r} 与 {out.unit!r} 量纲兼容；输出值非有限，移交数值核验。",
                    }
                )
            else:
                output_unit_checks.append(
                    {
                        "name": out.name,
                        "declared_unit": out.unit,
                        "script_unit": script_unit,
                        "conversion": "not_needed",
                        "pint": "not_needed",
                        "detail": "无需单位换算；输出值非有限，移交数值核验。",
                    }
                )

            nmsg = f"输出 {out.name} 的值非有限：{out_float!r}"
            numeric_errors.append(nmsg)
            numeric_entries.append(
                {
                    "name": out.name,
                    "value": _safe_json_number(out_float),
                    "unit": out.unit,
                    "finite": False,
                    "formatted": None,
                    "residual_vs_expected": None,
                    "detail": nmsg,
                }
            )
            continue

        final_val: float
        if script_unit is None:
            final_val = out_float
            output_unit_checks.append(
                {
                    "name": out.name,
                    "declared_unit": out.unit,
                    "script_unit": None,
                    "conversion": "not_needed",
                    "pint": "not_needed",
                    "detail": f"脚本未提供单位，按声明单位 {out.unit!r} 采信。",
                }
            )
        elif script_unit == out.unit:
            final_val = out_float
            output_unit_checks.append(
                {
                    "name": out.name,
                    "declared_unit": out.unit,
                    "script_unit": script_unit,
                    "conversion": "not_needed",
                    "pint": "not_needed",
                    "detail": f"脚本单位与声明单位一致（{out.unit!r}），无需换算。",
                }
            )
        else:
            try:
                converted_val = float(convert(out_float, script_unit, out.unit))
            except DimensionalError as exc:
                msg = f"输出 {out.name} 从 {script_unit!r} 换算到 {out.unit!r} 失败：{exc}"
                unit_errors.append(msg)
                output_unit_checks.append(
                    {
                        "name": out.name,
                        "declared_unit": out.unit,
                        "script_unit": script_unit,
                        "conversion": "error",
                        "pint": "not_needed",
                        "detail": msg,
                    }
                )
                continue

            if not math.isfinite(converted_val):
                nmsg = f"输出 {out.name} 从 {script_unit!r} 换算到 {out.unit!r} 后结果非有限：{converted_val!r}"
                numeric_errors.append(nmsg)
                output_unit_checks.append(
                    {
                        "name": out.name,
                        "declared_unit": out.unit,
                        "script_unit": script_unit,
                        "conversion": "ok",
                        "pint": "not_needed",
                        "detail": f"单位 {script_unit!r} 到 {out.unit!r} 量纲兼容，但换算结果非有限，移交数值核验。",
                    }
                )
                numeric_entries.append(
                    {
                        "name": out.name,
                        "value": _safe_json_number(converted_val),
                        "unit": out.unit,
                        "finite": False,
                        "formatted": None,
                        "residual_vs_expected": None,
                        "detail": nmsg,
                    }
                )
                continue

            pint_verdict = pint_check(out_float, script_unit, out.unit)
            if pint_verdict is True:
                pint_status = "agree"
                conv_detail = f"已从 {script_unit!r} 换算到 {out.unit!r}，pint 交叉核对一致。"
            elif pint_verdict is False:
                pint_status = "disagree"
                conv_detail = (
                    f"输出 {out.name} 从 {script_unit!r} 换算到 {out.unit!r} 时注册表与 pint 交叉核对不一致。"
                )
                unit_errors.append(conv_detail)
            else:
                pint_status = "not_available"
                conv_detail = f"已从 {script_unit!r} 换算到 {out.unit!r}（pint 未安装，未执行交叉核对）。"

            output_unit_checks.append(
                {
                    "name": out.name,
                    "declared_unit": out.unit,
                    "script_unit": script_unit,
                    "conversion": "ok",
                    "pint": pint_status,
                    "detail": conv_detail,
                }
            )
            if pint_verdict is False:
                continue
            final_val = converted_val

        computed_results[out.name] = {"value": final_val, "unit": out.unit}
        formatted_str = format_value(final_val, out.unit, spec.sig_figs)
        residual = _compute_residual(final_val, spec.cross_check_expected, out.name)
        numeric_entries.append(
            {
                "name": out.name,
                "value": final_val,
                "unit": out.unit,
                "finite": True,
                "formatted": formatted_str,
                "residual_vs_expected": residual,
                "detail": "数值有限，已完成格式化。",
            }
        )

    # 判定优先级：execution_failed > unit_error > numeric_error > cross_check_failed > ok
    if execution_errors:
        detail = "；".join(execution_errors + unit_errors + numeric_errors)
        _write_json(
            unit_check_path,
            _build_unit_check_payload(
                spec.calc_id,
                "fail",
                input_unit_checks,
                output_unit_checks,
                f"输出校验失败，未能完成量纲核验：{detail}",
            ),
        )
        return _finish_early(
            "execution_failed",
            detail,
            f"输出校验失败（execution_failed），未获得完整输出值，未执行数值核验：{detail}",
            f"输出校验失败（execution_failed），未获得完整输出值，未执行独立复核：{detail}",
        )

    if unit_errors:
        detail = "；".join(unit_errors + numeric_errors)
        _write_json(
            unit_check_path,
            _build_unit_check_payload(
                spec.calc_id,
                "fail",
                input_unit_checks,
                output_unit_checks,
                f"量纲核验失败：{detail}",
            ),
        )
        return _finish_early(
            "unit_error",
            detail,
            f"量纲核验失败（unit_error），未获得完整换算结果，未执行数值核验：{detail}",
            f"量纲核验失败（unit_error），未获得完整换算结果，未执行独立复核：{detail}",
        )

    # 到此输入、执行与量纲核验全部通过
    _write_json(
        unit_check_path,
        _build_unit_check_payload(
            spec.calc_id,
            "pass",
            input_unit_checks,
            output_unit_checks,
            "所有输入单位解析与输出量纲核验均通过。",
        ),
    )

    if numeric_errors:
        detail = "；".join(numeric_errors)
        _write_json(
            numeric_check_path,
            _build_numeric_check_payload(
                spec.calc_id,
                "fail",
                numeric_entries,
                f"数值核验失败：{detail}",
            ),
        )
        _write_json(
            cross_check_path,
            _build_cross_check_not_run_payload(
                spec,
                f"数值核验失败（numeric_error），未执行独立复核：{detail}",
            ),
        )
        _write_json(
            deliverable_map_path,
            _build_deliverable_map_payload(spec, "numeric_error", {}),
        )
        _write_json(result_path, _build_result_payload(spec.calc_id, "numeric_error", {}, detail))
        return CalculationOutcome(
            calc_id=spec.calc_id,
            status="numeric_error",
            artifact_dir=str(artifact_dir),
            artifacts=artifacts,
            results={},
            detail=detail,
        )

    _write_json(
        numeric_check_path,
        _build_numeric_check_payload(
            spec.calc_id,
            "pass",
            numeric_entries,
            "所有声明输出均为有限数值，数值核验通过。",
        ),
    )

    # 6. 独立复核（cross_check）
    if spec.cross_check_expected is None:
        _write_json(
            cross_check_path,
            _build_cross_check_payload(
                spec,
                "not_run",
                [],
                "未提供独立复核期望值（cross_check_expected 为 None），未执行独立复核。",
            ),
        )
    else:
        tol_spec = spec.tolerance
        if tol_spec is None:
            raise ValueError("设置 cross_check_expected 时必须同时提供 tolerance。")

        cross_checks: list[dict[str, Any]] = []
        cross_fail_reasons: list[str] = []

        for exp_name, exp_val in spec.cross_check_expected.items():
            if exp_name not in computed_results:
                msg = f"期望复核项 {exp_name!r} 未在声明输出中定义。"
                cross_fail_reasons.append(msg)
                cross_checks.append(
                    {
                        "name": exp_name,
                        "value": None,
                        "expected": _safe_json_number(exp_val),
                        "verdict": None,
                        "detail": msg,
                    }
                )
                continue

            actual_val = float(computed_results[exp_name]["value"])
            try:
                verdict = check_within_tolerance(actual_val, float(exp_val), tol_spec)
            except ValueError as exc:
                msg = f"输出 {exp_name} 独立复核容差判定异常：{exc}"
                cross_fail_reasons.append(msg)
                cross_checks.append(
                    {
                        "name": exp_name,
                        "value": actual_val,
                        "expected": _safe_json_number(exp_val),
                        "verdict": None,
                        "detail": msg,
                    }
                )
                continue

            cross_checks.append(
                {
                    "name": exp_name,
                    "value": actual_val,
                    "expected": _safe_json_number(exp_val),
                    "verdict": verdict.to_dict(),
                    "detail": verdict.reason,
                }
            )
            if not verdict.passed:
                cross_fail_reasons.append(f"输出 {exp_name} 未通过独立复核：{verdict.reason}")

        if cross_fail_reasons:
            detail = "；".join(cross_fail_reasons)
            _write_json(
                cross_check_path,
                _build_cross_check_payload(
                    spec,
                    "fail",
                    cross_checks,
                    f"独立复核未通过：{detail}",
                ),
            )
            _write_json(
                deliverable_map_path,
                _build_deliverable_map_payload(spec, "cross_check_failed", {}),
            )
            _write_json(
                result_path,
                _build_result_payload(spec.calc_id, "cross_check_failed", {}, detail),
            )
            return CalculationOutcome(
                calc_id=spec.calc_id,
                status="cross_check_failed",
                artifact_dir=str(artifact_dir),
                artifacts=artifacts,
                results={},
                detail=detail,
            )

        _write_json(
            cross_check_path,
            _build_cross_check_payload(
                spec,
                "pass",
                cross_checks,
                f"全部 {len(cross_checks)} 项独立复核均通过容差判定。",
            ),
        )

    # 7. 交付绑定与最终结果落盘
    ok_detail = "计算执行、量纲核验、数值核验与独立复核全部通过。"
    _write_json(
        deliverable_map_path,
        _build_deliverable_map_payload(spec, "ok", computed_results),
    )
    _write_json(result_path, _build_result_payload(spec.calc_id, "ok", computed_results, ok_detail))
    return CalculationOutcome(
        calc_id=spec.calc_id,
        status="ok",
        artifact_dir=str(artifact_dir),
        artifacts=artifacts,
        results=computed_results,
        detail=ok_detail,
    )
