"""Controlled replay of recorded calculations (Rev 3.0 section 11.4,
section 15.4 Phase 3, Gate G3).

Gate G3 requires that core calculation scripts be independently
re-run with consistent results. This module does that replay: it
takes a ``CalculationRecord`` from the engineering ledger, writes the
recorded inputs to ``inputs.json`` in a fresh temporary directory,
runs the recorded code there, and compares the replayed outputs to
the recorded outputs with the mixed tolerance of Rev 3.0 section
11.5 (``|a - b| <= abs_tol + rel_tol * max(|a|, |b|)``).

Replay contract for model-written code
----------------------------------------
- The code is run as ``[sys.executable, code_path]`` with its working
  directory set to the fresh temporary directory.
- It must read ``inputs.json`` from its working directory. That file
  holds ``{"name": {"value": ..., "unit": ...}}`` for every input
  parameter named by the calculation.
- It must print exactly ONE JSON object of outputs to stdout, mapping
  each output name to either a number or ``{"value": ..., "unit": ...}``.
  Anything else on stdout (or a non-zero exit code) is an error.
- The code must not depend on files outside its working directory,
  on network access, or on interactive input.

Safety limits
-------------
- ``code_path`` must resolve to a file UNDER ``workdir``; anything
  else (absolute paths elsewhere, ``..`` escapes, symlinks out) is
  refused with status ``"no_code"``. A missing code file is also
  ``"no_code"``.
- Each replay runs with a wall-clock timeout (default 120 s) and no
  shell. Captured stdout is capped at 1 MB.
- No POSIX-only calls are used (no ``os.setsid``, ``pass_fds``,
  ``os.killpg``, ``fcntl``, ``O_NOFOLLOW``), so this runs unchanged
  on the Windows task container.
- Replayed values that are not finite (NaN / Inf) are an error, never
  a comparison.

Standard library only.
"""

import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# P3-D6: wire replay tolerance checks through the 4-element tolerance module.
from .tolerance import ToleranceSpec, check_within_tolerance

MAX_STDOUT_BYTES = 1_000_000

DEFAULT_ABS_TOL = 0.0
DEFAULT_REL_TOL = 1e-9


def _build_tolerance_spec(tolerances):
    """P3-D6: build ToleranceSpec from a calc record's tolerances dict."""
    if not isinstance(tolerances, dict):
        return ToleranceSpec(
            task_abs_tol=DEFAULT_ABS_TOL,
            task_rel_tol=DEFAULT_REL_TOL,
        )
    task_abs_tol = tolerances.get("task_abs_tol", tolerances.get("abs_tol"))
    task_rel_tol = tolerances.get("task_rel_tol", tolerances.get("rel_tol"))
    standard_abs_tol = tolerances.get("standard_abs_tol")
    standard_rel_tol = tolerances.get("standard_rel_tol")
    standard_source = tolerances.get("standard_source")
    input_precision = tolerances.get("input_precision")
    numeric_residual = tolerances.get("numeric_residual")
    if all(
        v is None
        for v in (
            task_abs_tol,
            task_rel_tol,
            standard_abs_tol,
            standard_rel_tol,
            input_precision,
            numeric_residual,
        )
    ):
        return ToleranceSpec(
            task_abs_tol=DEFAULT_ABS_TOL,
            task_rel_tol=DEFAULT_REL_TOL,
        )
    return ToleranceSpec(
        task_abs_tol=task_abs_tol,
        task_rel_tol=task_rel_tol,
        standard_abs_tol=standard_abs_tol,
        standard_rel_tol=standard_rel_tol,
        standard_source=standard_source,
        input_precision=input_precision,
        numeric_residual=numeric_residual,
    )


def _within_tol(a, b, abs_tol, rel_tol):
    """Mixed tolerance of Rev 3.0 section 11.5 (P3-D6: backed by tolerance.py)."""
    spec = ToleranceSpec(task_abs_tol=abs_tol, task_rel_tol=rel_tol)
    return check_within_tolerance(a, b, spec).passed


def _result(calc_id, status, compared, detail=""):
    return {
        "calc_id": calc_id,
        "status": status,
        "compared": compared,
        "python": sys.version,
        "detail": str(detail),
    }


def _resolve_under_workdir(code_path, workdir):
    """Resolves ``code_path`` against ``workdir``; returns ``None``
    when it does not resolve to a path under ``workdir``."""
    base = Path(workdir).resolve()
    candidate = Path(code_path)
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None
    try:
        resolved.relative_to(base)
    except ValueError:
        return None
    return resolved


def replay_calculation(calc, ledger, workdir, timeout_sec=120):
    """Replays one recorded calculation and compares its outputs.

    Args:
        calc: A ``CalculationRecord`` dict (see
            :func:`ple.engineering.ledger.new_calculation`): ``inputs``
            (parameter names), ``code_path`` (workspace path), ``output``
            (recorded ``{name: {"value", "unit"}}``), ``tolerances``
            (``{"abs_tol", "rel_tol"}``).
        ledger: The ledger dict holding the input parameters.
        workdir: Root directory the code must live under.
        timeout_sec: Wall-clock limit for the replayed process.

    Returns:
        ``{"calc_id", "status", "compared", "python", "detail"}`` where
        ``status`` is ``"reproduced"`` (every output matches within
        tolerance), ``"mismatch"`` (at least one output disagrees),
        ``"error"`` (the code could not be run or its output could not
        be used), ``"timeout"``, or ``"no_code"`` (no usable code
        file: missing, or outside ``workdir``). ``compared`` is a list
        of ``{"name", "recorded", "replayed", "passed"}``.
    """
    calc_id = calc.get("calc_id", "?") if isinstance(calc, dict) else "?"
    if not isinstance(calc, dict):
        return _result(calc_id, "error", [],
                       "calculation record must be a dict")
    workdir = Path(workdir)
    code_path = calc.get("code_path")
    if not code_path:
        return _result(calc_id, "no_code", [],
                       "calculation has no code_path")
    resolved = _resolve_under_workdir(code_path, workdir)
    if resolved is None:
        return _result(calc_id, "no_code", [],
                       f"code_path {code_path!r} does not resolve "
                       f"under workdir {str(workdir)!r}")
    if not resolved.is_file():
        return _result(calc_id, "no_code", [],
                       f"code file not found: {resolved}")

    params = ledger.get("parameters") or {} \
        if isinstance(ledger, dict) else {}
    inputs = {}
    for name in calc.get("inputs") or []:
        param = params.get(name)
        if param is None:
            return _result(calc_id, "error", [],
                           f"input parameter {name!r} is not in the "
                           "ledger")
        if not isinstance(param, dict):
            return _result(calc_id, "error", [],
                           f"input parameter {name!r} is not a record")
        inputs[name] = {"value": param.get("value"),
                        "unit": param.get("unit", "")}

    # P3-D6: construct ToleranceSpec from 4-element tolerances dict;
    # invalid spec (e.g. standard tol without standard_source) is recorded
    # as mismatch rather than crashing replay.
    tolerances = calc.get("tolerances") or {}
    tol_spec = None
    tol_spec_error = None
    try:
        tol_spec = _build_tolerance_spec(tolerances)
    except ValueError as exc:
        tol_spec_error = str(exc)

    recorded = calc.get("output") or {}
    compared = []

    tmpdir = tempfile.mkdtemp(prefix="calc-replay-", dir=str(workdir))
    try:
        (Path(tmpdir) / "inputs.json").write_text(
            json.dumps(inputs, ensure_ascii=False), encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, str(resolved)],
                cwd=tmpdir,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return _result(calc_id, "timeout", [],
                           f"replay exceeded {timeout_sec} s")
        except OSError as exc:
            return _result(calc_id, "error", [],
                           f"could not start replay: {exc}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    stdout = (proc.stdout or "")[:MAX_STDOUT_BYTES]
    if proc.returncode != 0:
        return _result(
            calc_id, "error", [],
            f"replay exited with code {proc.returncode}: "
            f"{(proc.stderr or '')[:500]}")
    try:
        replayed = json.loads(stdout.strip())
    except (ValueError, TypeError) as exc:
        return _result(calc_id, "error", [],
                       f"stdout is not one JSON object: {exc}")
    if not isinstance(replayed, dict):
        return _result(calc_id, "error", [],
                       "stdout JSON must be an object of outputs")

    # Lazy unit conversion for replayed outputs that carry a unit
    # different from the recorded one. The units registry is stdlib
    # only; if it cannot be imported, differing units are a mismatch.
    def _as_value(name, entry, recorded_unit):
        if isinstance(entry, dict) and "value" in entry:
            value = entry["value"]
            unit = entry.get("unit")
            if unit is not None and recorded_unit is not None \
                    and str(unit) != str(recorded_unit):
                try:
                    from . import units as _units
                    value = _units.convert(value, str(unit),
                                           str(recorded_unit))
                except Exception:
                    return None, (
                        f"output {name!r} unit {unit!r} cannot be "
                        f"compared with recorded unit "
                        f"{recorded_unit!r}")
            return value, None
        return entry, None

    # P3-D6: collect tolerance ValueError reasons (near-zero / invalid spec)
    # so replay reports mismatch with detail instead of raising.
    tol_reasons = []
    if tol_spec_error is not None:
        tol_reasons.append(f"tolerance spec error: {tol_spec_error}")

    for name, rec in recorded.items():
        if not isinstance(rec, dict) or "value" not in rec:
            return _result(calc_id, "error", compared,
                           f"recorded output {name!r} has no value")
        recorded_value = rec["value"]
        if not isinstance(recorded_value, (int, float)) \
                or isinstance(recorded_value, bool) \
                or not math.isfinite(recorded_value):
            return _result(calc_id, "error", compared,
                           f"recorded output {name!r} is not a finite "
                           "number")
        if name not in replayed:
            compared.append({"name": name, "recorded": recorded_value,
                             "replayed": None, "passed": False})
            continue
        value, problem = _as_value(name, replayed[name],
                                   rec.get("unit"))
        if problem is not None:
            return _result(calc_id, "error", compared, problem)
        if not isinstance(value, (int, float)) \
                or isinstance(value, bool):
            return _result(calc_id, "error", compared,
                           f"replayed output {name!r} is not a number")
        if not math.isfinite(value):
            return _result(calc_id, "error", compared,
                           f"replayed output {name!r} is not finite "
                           f"(NaN / Inf)")
        if tol_spec is None:
            passed = False
        else:
            try:
                passed = check_within_tolerance(
                    recorded_value, value, tol_spec
                ).passed
            except ValueError as exc:
                passed = False
                tol_reasons.append(f"{name}: {exc}")
        compared.append({
            "name": name,
            "recorded": recorded_value,
            "replayed": value,
            "passed": passed,
        })

    status = "reproduced" if (
        tol_spec is not None and all(c["passed"] for c in compared)
    ) else "mismatch"
    detail = ""
    if status == "mismatch":
        bad = [c["name"] for c in compared if not c["passed"]]
        parts = []
        if bad:
            parts.append("outputs disagree beyond tolerance: "
                         + ", ".join(bad))
        if tol_reasons:
            parts.append("; ".join(tol_reasons))
        detail = "; ".join(parts)
    return _result(calc_id, status, compared, detail)


def replay_ledger(ledger, workdir, timeout_sec=120):
    """Replays every ledger calculation that has a ``code_path``.

    Returns:
        ``{"results": [per-calculation results], "reproduced": n,
        "failed": n}`` where ``failed`` counts every replay whose
        status is not ``"reproduced"``.
    """
    from .ledger import normalize_ledger_sections
    normalize_ledger_sections(ledger)
    results = []
    if isinstance(ledger, dict):
        for calc in ledger.get("calculations") or []:
            if isinstance(calc, dict) and calc.get("code_path"):
                results.append(replay_calculation(
                    calc, ledger, workdir, timeout_sec=timeout_sec))
    reproduced = sum(1 for r in results if r["status"] == "reproduced")
    return {
        "results": results,
        "reproduced": reproduced,
        "failed": len(results) - reproduced,
    }