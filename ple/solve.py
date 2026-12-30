"""Planner -> worker -> verifier orchestration for one task session.

Phase 2 wiring (Rev 3.0 section 15.3):

- WP2-3: the workspace is snapshotted first; the planner gets a compact
  manifest, and the worker's writes are guarded against overwriting the
  task's original inputs unless the plan lists them as deliverables.
- WP2-2: when the task exposes MCP servers, their tools are discovered
  (initialize -> list, filtered to the task) and offered to the model as
  ``mcp_*`` tools backed by the serve protocol's ``http`` requests.
- WP2-1: the planner replies with a structured JSON TaskPlan, validated
  with up to one repair round; on failure the run falls back to the
  free-text plan (Phase 1 behavior) and the final check is skipped.
- WP2-5: after the verifier loop, the deliverables are checked against
  the plan contract and the final message is built honestly from the
  results -- a failed deliverable is never reported as done.

Phase 3 wiring (Rev 3.0 sections 4.2, 6.2-6.4, 7.3, 11.1-11.3, 12.2-12.4,
13.1-13.3; section 15.4):

- When the plan lists ``work_items``, the work runs staged (Appendix B):
  each item in its own fresh conversation with a ledger checkpoint
  afterwards (harness-side validation, one repair round), then
  calculation replay, programmatic generation from the ledger, the
  independent critic, arbitration of independent paths, the finalize
  gate, and a fresh-context auditor before the verifier loop. The
  ledger is the state that carries between stages, so context stops
  bloating and early errors stop persisting.
- When the plan has no ``work_items`` the Phase 2 single-conversation
  worker runs exactly as before, so existing runs and tests are
  unaffected.
"""

import hashlib
import json
import math
import re
import shlex
import tempfile
import traceback
from pathlib import Path
from types import ModuleType

from .agent import agent, conversation
from .artifact_check import ArtifactFinalizer
from .quality.artifact_check import build_failure_report, can_finish
from .config import (
    CHECK_SHARE,
    LEDGER_FILENAME,
    MAX_FIX_ROUNDS,
    MIN_STEP_SEC,
    PLAN_SHARE,
    WRAP_UP_SEC,
)
from .engineering import calc_runner
from .engineering import ledger as ledger_mod
from .engineering import validators as validators_mod

# P2-D1: the agent loop is wired through the canonical brain modules.
# critic_legacy is deliberately NOT imported here any more: it remains
# importable for the original base tests (tests/test_critic.py) but must
# not enter the live run path (taskbook §三.1).
from .fsm import AgentFSM, FSMError, RunState

# P2-D3: MCP discovery now goes through ple.mcp (ToolCatalog + two-stage
# ToolSelector + SafeMcpExecutor). The old single-stage filter_tools path is
# kept in ple.mcp.client for compatibility, but no longer drives discovery.
from .mcp import discover_mcp
from .plan_schema import (
    PLAN_JSON_INSTRUCTION,
    parse_plan,
    render_plan,
    repair_prompt,
)
from .planner.dag import CycleError
from .planner.requirements import compile_requirements_and_coverage
from .prompts import AUDITOR, PLANNER, VERIFIER, WORKER
from .protocol.session import (
    ExecReplanRequired,
    GuardedSessionWrapper,
    SessionCancelledError,
    SessionWrapupError,
    TaskSessionContext,
    TruncatedReadError,
)
from .quality import arbitration as arbitration_mod
from .quality import delivery_gate as delivery_gate_mod
from .quality import register_gate as register_gate_mod
from .quality import risk as risk_mod
from .quality.verifier import IndependentVerifier, VerificationStatus
from .solve_wiring import (
    build_capped_budget_manager,
    build_work_dag_from_plan,
    prioritize_ready_queue,
)
from .solvers.registry import get_default_registry
from .tools import READ_ONLY, TOOLS
from .workspace import WorkspaceInspector

_TASK_BOOKS: ModuleType | None = None
try:
    from . import task_books as _TASK_BOOKS
except ImportError:  # the harness still runs without the manuals
    pass

# MCP discovery is skipped when less than this long is left: the planner
# still needs its share of the time.
MCP_MIN_TIME_SEC = 180

# P2-D5 (D4 gap G-6): bounded P-04 replan attempts per stage/worker after
# GuardedSessionWrapper raises ExecReplanRequired (never infinite retries).
MAX_EXEC_REPLANS = 1

# P4 fix (T24 pilot): a plan that fails the Rev 4.0 §8.2 mandatory
# coverage gate gets bounded repair rounds with the unmapped list fed
# back to the planner; if it still fails, the run degrades to
# execute-with-limitation instead of finalizing with no work done.
MAX_PLAN_GATE_REPAIRS = 2

# P4 fix5: bounded repair rounds for the pre-delivery gate before
# degrading with disclosed limitations (never a blank submission).
# 2026-12-18 fix 4 (register-gate review): rounds are adaptive, not a
# fixed 2 -- error counts fell only part-way per round (17->13, 9->4)
# and two rounds never converged on constraint-heavy tasks. Keep
# repairing while the error count is still falling, up to this cap;
# stop early when a round fails to reduce errors. The time-share
# guard in the loop remains the hard stop.
MAX_DELIVERY_GATE_ROUNDS = 4


def delivery_gate_should_continue(prev_errors, new_errors, rounds_done,
                                  max_rounds=MAX_DELIVERY_GATE_ROUNDS):
    """Adaptive delivery-gate repair decision (2026-12-18 fix 4).

    Continue only while errors remain, the round cap is not reached,
    and the last round actually reduced the error count. Equal or
    rising errors mean the repair prompt is not converging -- stop
    and degrade with disclosed limitations instead of burning quota.
    """
    if new_errors <= 0:
        return False
    if rounds_done >= max_rounds:
        return False
    return new_errors < prev_errors


def harness_write_guard(path, base_guard=None):
    """Refuse worker writes under ``_harness/`` (2026-12-25).

    1224 repair rounds edited ``_harness/spec.json`` guessing section
    names; the gate never reads it, so those rounds could not
    converge. The harness itself writes ``_harness/`` through the
    session directly (not worker tools), so blocking worker
    ``write_file`` there is safe. Bash cannot be guarded this way --
    the repair prompt states the same rule for every code.
    """
    norm = str(path or "").replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    if norm == "_harness" or norm.startswith("_harness/") \
            or "/_harness/" in norm:
        return (
            "error: writes under _harness/ are refused -- the delivery "
            "gate re-checks the deliverable files and "
            "engineering_ledger.json, never _harness/spec.json. Fix "
            "the deliverable/ledger directly instead."
        )
    if base_guard is not None:
        return base_guard(path)
    return None


async def _log_gate_issues(session, issues, label="delivery gate"):
    """Log every gate error item, not just the count (2026-12-25).

    1224 logs showed only ``delivery gate: 12 error(s)`` -- neither
    the repair worker's operator nor the batch ledger could see WHICH
    errors remained. One log line per error (chunked under the
    notebook session's 500-char log truncation).
    """
    errors = [i for i in issues or [] if i.get("severity") == "error"]
    for idx, item in enumerate(errors, start=1):
        loc = item.get("location") or ""
        where = f" ({loc})" if loc else ""
        text = (
            f"{label} error {idx}/{len(errors)}: "
            f"[{item.get('code', 'DG_UNKNOWN')}]{where} "
            f"{item.get('message', '')}"
        )
        while text:
            await session.log(text[:420])
            text = text[420:]


class _RawSessionAdapter:
    """Compatibility shim between raw session mocks and GuardedSessionWrapper.

    Real ``taskbridge.Session`` returns ``bytes`` from ``read_file`` and
    accepts ``timeout_sec=`` on ``exec``. Some legacy unit-test fakes return
    plain ``str`` from ``read_file`` or accept only positional ``exec(cmd)``.
    This adapter preserves real ``bytes`` / ``Mapping`` / exception behavior
    verbatim for ``GuardedSessionWrapper`` while keeping legacy fakes working.
    """

    def __init__(self, raw_session):
        self._raw = raw_session

    async def exec(self, command: str, *, timeout_sec: float | None = None):
        try:
            return await self._raw.exec(command, timeout_sec=timeout_sec)
        except TypeError as exc:
            if "timeout_sec" in str(exc):
                return await self._raw.exec(command)
            raise

    async def read_file(self, path: str, **kwargs):
        if kwargs:
            result = await self._raw.read_file(path, **kwargs)
        else:
            result = await self._raw.read_file(path)
        if isinstance(result, str):
            return result.encode("utf-8")
        return result

    async def write_file(self, path: str, content: str):
        return await self._raw.write_file(path, content)

    def __getattr__(self, name: str):
        return getattr(self._raw, name)


class _LiveGuardedSession:
    """Adapts ``GuardedSessionWrapper`` to the ``taskbridge.Session`` API.

    P2-D5 (D4 gap G-6): routes ``exec``, ``read_file``, and ``write_file`` in
    the live ``solve()`` path through ``GuardedSessionWrapper`` so P-04
    (exec timeout -> bounded replan), P-05 (truncated read_file -> segmented
    re-read), and P-06 (cancel -> stop new requests + concise done) are
    enforced inside the agent loop, not only at the serve layer.
    """

    def __init__(self, raw_session, wrapper: GuardedSessionWrapper) -> None:
        self._raw = raw_session
        self._wrapper = wrapper

    @property
    def raw_session(self):
        return self._raw

    @property
    def guard_wrapper(self) -> GuardedSessionWrapper:
        return self._wrapper

    @property
    def context(self) -> TaskSessionContext:
        return self._wrapper.context

    @property
    def final_message(self):
        return getattr(self._raw, "final_message", "")

    @final_message.setter
    def final_message(self, value) -> None:
        self._raw.final_message = value

    async def exec(self, command: str, *args, **kwargs):
        timeout_s = kwargs.pop("timeout_sec", None)
        if timeout_s is None:
            timeout_s = kwargs.pop("timeout", None)
        if timeout_s is None and args:
            timeout_s = args[0]
        max_retries = kwargs.pop("max_retries", None)
        return await self._wrapper.exec_guarded(
            command,
            timeout_s=timeout_s,
            max_retries=max_retries,
        )

    async def read_file(self, path: str, *args, **kwargs) -> bytes:
        chunk_bytes = kwargs.pop("chunk_bytes", None)
        text = await self._wrapper.read_file_guarded(
            path,
            chunk_bytes=chunk_bytes,
        )
        return text.encode("utf-8")

    async def write_file(self, path: str, content):
        if isinstance(content, (bytes, bytearray)):
            content = bytes(content).decode("utf-8", errors="replace")
        return await self._wrapper.write_file_guarded(path, content)

    async def emit_done(self, summary: str, *, status: str | None = None):
        return await self._wrapper.emit_done(summary, status=status)

    def __getattr__(self, name: str):
        return getattr(self._raw, name)


def _wrap_live_session(session, total) -> _LiveGuardedSession:
    """Wraps ``session`` in ``_LiveGuardedSession`` idempotently (P2-D5)."""
    if isinstance(session, _LiveGuardedSession):
        return session
    if isinstance(session, GuardedSessionWrapper):
        return _LiveGuardedSession(session.raw_session, session)
    existing_wrapper = getattr(session, "guard_wrapper", None)
    if isinstance(existing_wrapper, GuardedSessionWrapper):
        return _LiveGuardedSession(session, existing_wrapper)
    existing_ctx = getattr(session, "session_context", None)
    if not isinstance(existing_ctx, TaskSessionContext):
        existing_ctx = getattr(session, "context", None)
    if isinstance(existing_ctx, TaskSessionContext):
        ctx = existing_ctx
    else:
        timeout_s = float(total) if total and total > 0 else 6 * 3600.0
        wrapup_s = min(float(WRAP_UP_SEC), max(0.0, timeout_s * 0.25))
        task_id = str(getattr(session, "task_id", None) or "task")
        ctx = TaskSessionContext(
            task_id=task_id,
            timeout_s=timeout_s,
            wrapup_window_s=wrapup_s,
        )
    wrapper = GuardedSessionWrapper(_RawSessionAdapter(session), ctx)
    return _LiveGuardedSession(session, wrapper)


async def _discover_mcp(
    session,
    *,
    work_item=None,
    plan_discipline="",
    top_n=8,
    safety_policy=None,
):
  """Discovers one task's MCP servers and builds the model tool lists.

  P2-D3: delegates to ``ple.mcp.discover_mcp`` -- ToolCatalog (SHA-256
  incremental refresh) + two-stage ToolSelector (Stage 1 coarse filter,
  Stage 2 BM25 top N=8) + SafeMcpExecutor (R0/R1/R2, post-write read-back).
  At task level the selector works from ``session.instruction`` (no work
  item / plan discipline exists yet at discovery time); in ``_run_staged``
  each model-worker item re-discovers with ``work_item`` and
  ``plan_discipline`` (P2-D5).

  Args:
    session: Active `taskbridge.Session` whose `mcp_servers` list the
      servers to connect to.
    work_item: Optional work-item dict (``id``/``title``/``description``/
      ``depends_on``) to focus Stage 1/2 selection; ``None`` selects from
      the task instruction alone.
    plan_discipline: Optional plan-level discipline (D2 gap G-1: work
      items carry no per-item discipline).
    top_n: Stage 2 selection size (default 8, Rev 4.0 §10.2).
    safety_policy: Optional ``ple.mcp.safety.SafetyPolicy``.

  Returns:
    ``(dispatcher, worker_defs, read_only_defs, catalog_text)``: the
    dispatcher routing ``mcp_*`` calls, the full tool definitions for
    the worker, the read-only subset for planner and verifier, and a
    short catalog text for the planner prompt.

  Raises:
    Exception: Any discovery failure; the caller logs it and continues
      without MCP tools.
  """
  return await discover_mcp(
      session,
      work_item=work_item,
      plan_discipline=plan_discipline,
      top_n=top_n,
      safety_policy=safety_policy,
  )


def _seed_ledger(task_plan):
    """Builds the empty ledger skeleton for a staged run (Rev 3.0 6.3)."""
    ledger = ledger_mod.empty_ledger(
        task_plan.task_id,
        unit_system=task_plan.unit_system,
        governing_standard=task_plan.governing_standard or None,
    )
    ledger["deliverables"] = {
        item.path: [] for item in task_plan.deliverables
    }
    ledger["unresolved_questions"] = list(
        task_plan.unresolved_questions or []
    )
    return ledger


async def _read_ledger(session):
    """Reads the ledger from the task container.

    Returns:
        ``(ledger_dict, None)`` on success, ``(None, error)`` when the
        file is missing or is not valid JSON.
    """
    try:
        raw = await session.read_file(LEDGER_FILENAME)
    except (SessionCancelledError, SessionWrapupError, TruncatedReadError):
        raise
    except Exception as exc:  # noqa: BLE001 - missing file is a finding
        return None, f"ledger not found in container: {exc}"
    try:
        ledger = json.loads(raw)
    except (ValueError, TypeError) as exc:
        return None, f"ledger is not valid JSON: {exc}"
    if not isinstance(ledger, dict):
        return None, "ledger is not a JSON object"
    # Model type drift: dict-shaped list sections (T05 KeyError: 0)
    # normalized once at the read boundary for every consumer.
    return ledger_mod.normalize_ledger_sections(ledger), None


def _solver_output_mapping(outputs):
    """Maps a solver result onto ledger calculation outputs.

    Dataclass results (e.g. T14 ``SettlementResult``) are converted
    with :func:`dataclasses.asdict` first; scalars pass through;
    nested values are JSON-stringified (capped); non-finite floats are
    dropped so validate_ledger never sees E_NAN.
    """
    import dataclasses

    if dataclasses.is_dataclass(outputs):
        outputs = dataclasses.asdict(outputs)
    mapped = {}
    if not isinstance(outputs, dict):
        outputs = {"result": outputs}
    for key, value in outputs.items():
        name = str(key)
        if isinstance(value, float) and not math.isfinite(value):
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            mapped[name] = {"value": value, "unit": ""}
        else:
            text = json.dumps(value, ensure_ascii=False, default=str)
            mapped[name] = {"value": text[:2000], "unit": ""}
    return mapped


def _solver_ledger_records(item, decision, result):
    """Builds (evidence_entry, calc_entry, evidence_id) for a solver run.

    The evidence_id format matches
    ``ple/solvers/registry_wiring.py::record_solver_evidence``
    (``ev_solver_<code>_<item>_<digest12>``). The calculation is
    recorded with status ``draft``: a deterministic solver result is
    real work, but it has not been independently verified yet — that
    happens in the VERIFY stage (verifier.py + UnifiedCritic).
    """
    spec = decision.solver
    digest = hashlib.sha256(
        json.dumps(result.outputs, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:12]
    item_id = str(item.get("id") or "unknown")
    evidence_id = (
        f"ev_solver_{spec.pairing_code.lower()}_{item_id}_{digest}"
    )
    evidence_entry = ledger_mod.new_evidence(
        evidence_id,
        f"{spec.module_path}:{spec.entrypoint}",
        locator=item_id,
        excerpt_hash=digest,
        retrieved_by="solver",
    )
    calc_entry = ledger_mod.new_calculation(
        f"solver-{spec.pairing_code.lower()}-{item_id}",
        spec.name,
        [],
        [f"{spec.module_path}:{spec.entrypoint}"],
        output=_solver_output_mapping(result.outputs),
        # Declared comparison tolerance (Rev 3.0 §11.5): the solver is
        # deterministic, so this only declares the tolerance a replay
        # comparison would use; solver calcs carry no code_path and
        # are not replayed by _replay_calculations.
        tolerances={"rel_tol": 1e-6},
        status="draft",
    )
    return evidence_entry, calc_entry, evidence_id


async def _merge_solver_records_into_container_ledger(session, records):
    """Appends solver (evidence, calc) records to the container ledger.

    Idempotent by evidence_id / calc_id. Returns the evidence_ids
    merged. When the container ledger cannot be read or written the
    caller keeps the records harness-side for the pre-VERIFY re-merge.
    """
    ledger, error = await _read_ledger(session)
    if ledger is None:
        await session.log(
            "registry: container ledger unreadable "
            f"({error}); solver records kept harness-side only"
        )
        return []
    # Scalar-only: model-written dict/list ids must not hash-crash
    # the merge (T28 2026-12-17 unhashable dict).
    existing_ev = {
        entry.get("evidence_id")
        for entry in (ledger.get("evidence") or [])
        if isinstance(entry, dict)
        and isinstance(entry.get("evidence_id"), (str, int, float))
    }
    existing_calc = {
        entry.get("calc_id")
        for entry in (ledger.get("calculations") or [])
        if isinstance(entry, dict)
        and isinstance(entry.get("calc_id"), (str, int, float))
    }
    merged_ids = []
    for ev_entry, calc_entry, evidence_id in records:
        if evidence_id not in existing_ev:
            ledger.setdefault("evidence", []).append(ev_entry)
            existing_ev.add(evidence_id)
        if calc_entry.get("calc_id") not in existing_calc:
            ledger.setdefault("calculations", []).append(calc_entry)
            existing_calc.add(calc_entry.get("calc_id"))
        merged_ids.append(evidence_id)
    try:
        await session.write_file(
            LEDGER_FILENAME, json.dumps(ledger, ensure_ascii=False)
        )
    except (SessionCancelledError, SessionWrapupError):
        raise
    except Exception as exc:  # noqa: BLE001 - harness-side fallback below
        await session.log(
            "registry: failed to write solver records to container "
            f"ledger: {exc}; kept harness-side only"
        )
        return []
    return merged_ids


def _merge_solver_records_into_local_ledger(ledger, records):
    """Re-merges harness-side solver records into the local ledger dict.

    Safety net before the VERIFY stage: if the model worker rewrote
    the container ledger file without the solver records, they are
    restored here (idempotent by evidence_id / calc_id) so the
    verifier still sees deterministic solver outputs.
    """
    if ledger is None:
        return
    ledger_mod.normalize_ledger_sections(ledger)
    # Scalar-only: model-written dict/list ids must not hash-crash
    # the merge (T28 2026-12-17 unhashable dict).
    existing_ev = {
        entry.get("evidence_id")
        for entry in (ledger.get("evidence") or [])
        if isinstance(entry, dict)
        and isinstance(entry.get("evidence_id"), (str, int, float))
    }
    existing_calc = {
        entry.get("calc_id")
        for entry in (ledger.get("calculations") or [])
        if isinstance(entry, dict)
        and isinstance(entry.get("calc_id"), (str, int, float))
    }
    for ev_entry, calc_entry, evidence_id in records:
        if evidence_id not in existing_ev:
            ledger.setdefault("evidence", []).append(ev_entry)
        if calc_entry.get("calc_id") not in existing_calc:
            ledger.setdefault("calculations", []).append(calc_entry)


async def _ledger_checkpoint(session, task_plan):
    """Validates the ledger in the container (Rev 3.0 6.3, 15.4).

    Returns:
        ``(ledger_dict_or_None, issues)``: the parsed ledger (or None
        when it could not be read) and the combined harness-side issues
        from :func:`ledger.validate_ledger`,
        :func:`validators.check_scenarios_complete`, and register
        coverage against the plan's verification families.
    """
    ledger, error = await _read_ledger(session)
    if ledger is None:
        return None, [{
            "severity": "error", "code": "E_LEDGER_MISSING",
            "message": error, "location": LEDGER_FILENAME,
        }]
    issues = ledger_mod.validate_ledger(ledger)
    issues.extend(validators_mod.check_scenarios_complete(ledger))
    if not ledger.get("parameters") and not ledger.get("calculations") \
            and not ledger.get("register") and not ledger.get("evidence"):
        # The seed is valid but empty; a stage that leaves it that way
        # did no verifiable work, and the gates below would otherwise
        # pass an empty ledger silently.
        issues.append({
            "severity": "error", "code": "E_LEDGER_EMPTY",
            "message": "the ledger is still empty after this stage: "
                       "no parameters, calculations, register rows, or "
                       "evidence",
            "location": LEDGER_FILENAME,
        })
    families = [
        {"key": entry.get("key")}
        for entry in (task_plan.verification_plan or [])
        if isinstance(entry, dict) and entry.get("key")
    ]
    if families:
        coverage = ledger_mod.register_coverage(ledger, families)
        for key in coverage["missing"]:
            issues.append({
                "severity": "error", "code": "V_REGISTER_COVERAGE",
                "message": f"check family {key!r} has no register row "
                           "(unscored however correct its values are)",
                "location": "register",
            })
    return ledger, issues


async def _replay_calculations(session, ledger):
    """Replays the ledger's calculations (Rev 3.0 11.1, 11.4).

    Fetches each calculation's ``code_path`` from the container into a
    temporary directory and replays it with
    :func:`calc_runner.replay_ledger`. Best effort: a failure is
    reported, never fatal.

    Returns:
        ``(reproduced, failed, details)``: counts and one line per
        replayed calculation.
    """
    calcs = [
        calc for calc in (ledger.get("calculations") or [])
        if isinstance(calc, dict) and calc.get("code_path")
    ]
    if not calcs:
        return 0, 0, ["no calculations with code_path to replay"]
    details = []
    try:
        with tempfile.TemporaryDirectory(prefix="ple-replay-") as tmpdir:
            for calc in calcs:
                code_path = calc["code_path"]
                if ".." in Path(code_path).parts \
                        or Path(code_path).is_absolute():
                    details.append(
                        f"{calc.get('calc_id', '?')}: skipped, "
                        f"code_path {code_path!r} escapes the workdir")
                    continue
                try:
                    raw = await session.read_file(code_path)
                except (SessionCancelledError, SessionWrapupError, TruncatedReadError):
                    raise
                except Exception as exc:  # noqa: BLE001 - missing code
                    details.append(
                        f"{calc.get('calc_id', '?')}: no code, "
                        f"could not read {code_path!r}: {exc}")
                    continue
                target = Path(tmpdir) / code_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
            result = calc_runner.replay_ledger(ledger, tmpdir)
    except (SessionCancelledError, SessionWrapupError, ExecReplanRequired, TruncatedReadError):
        raise
    except Exception as exc:  # noqa: BLE001 - replay never kills a run
        return 0, len(calcs), [f"replay failed to run: {exc}"]
    for entry in result["results"]:
        details.append(
            f"{entry['calc_id']}: {entry['status']}"
            + (f" ({entry['detail']})" if entry.get("detail") else "")
        )
    return result["reproduced"], result["failed"], details


# Driver the harness ships into the container to generate deliverables
# from the ledger (Rev 3.0 13.1). It reads spec.json + ledger.json
# beside itself, generates one output at a time so a single failing
# format cannot kill the rest, and prints one
# ``PLE_GENERATE_RESULT <json>`` line. Standard library only.
_GENERATE_DRIVER = '''\
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import generate

base = Path(__file__).parent
spec = json.loads((base / "spec.json").read_text(encoding="utf-8"))
ledger = json.loads((base / "ledger.json").read_text(encoding="utf-8"))
files, fallbacks, errors = [], [], []
for output in spec.get("outputs") or []:
    try:
        result = generate.generate({"outputs": [output]}, ledger,
                                   outdir=".")
        files.extend(result["files"])
        fallbacks.extend(result["fallbacks"])
    except Exception as exc:  # noqa: BLE001 - per-output failure
        errors.append(
            f"{output.get('path', '?')}: {type(exc).__name__}: {exc}")
print("PLE_GENERATE_RESULT " + json.dumps(
    {"files": files, "fallbacks": fallbacks, "errors": errors},
    ensure_ascii=False))
'''


async def _generate_deliverables(session, task_plan, ledger):
    """Generates deliverables from the ledger in the container.

    Ships :mod:`ple.engineering.generate` plus a driver into the
    container (``_harness/``), runs it with ``python3``, and parses
    the result line. Best effort: failures are reported, never fatal.

    Returns:
        ``(files, fallbacks, errors)`` from the driver, or
        ``([], [], [reason])`` when generation could not run at all.
    """
    if not task_plan.generation:
        return [], [], ["no generation spec in plan"]
    try:
        source = (
            Path(__file__).parent / "engineering" / "generate.py"
        ).read_text(encoding="utf-8")
    except OSError as exc:
        return [], [], [f"could not read generate.py on host: {exc}"]
    try:
        await session.write_file("_harness/generate.py", source)
        await session.write_file(
            "_harness/spec.json",
            json.dumps(task_plan.generation, ensure_ascii=False),
        )
        await session.write_file(
            "_harness/ledger.json",
            json.dumps(ledger, ensure_ascii=False),
        )
        await session.write_file(
            "_harness/run_generate.py", _GENERATE_DRIVER
        )
        result = await session.exec("python3 _harness/run_generate.py")
    except (SessionCancelledError, SessionWrapupError, ExecReplanRequired):
        raise
    except Exception as exc:  # noqa: BLE001 - generation never kills
        return [], [], [f"generation could not run: {exc}"]
    output = (result.get("output") or "") if isinstance(result, dict) \
        else ""
    for line in output.splitlines():
        if line.startswith("PLE_GENERATE_RESULT "):
            try:
                parsed = json.loads(line[len("PLE_GENERATE_RESULT "):])
                return (
                    parsed.get("files") or [],
                    parsed.get("fallbacks") or [],
                    parsed.get("errors") or [],
                )
            except ValueError:
                return [], [], [
                    "generation ran but its result line was not JSON"
                ]
    return [], [], [
        "generation produced no result"
        + (f" (exit {result.get('exit_code')}, "
           f"output: {output[:300]})" if output else
           f" (exit {result.get('exit_code') if isinstance(result, dict) else '?'})")
    ]


async def _delivery_gate_states(session, task_plan, label="delivery gate"):
    """Deliverable landing states for run_delivery_gate (fix6).

    Same ArtifactFinalizer the final check uses, so gate and final
    verdict share one source of truth. On error (2026-12-19 merge):
    never silently deactivate the landing check -- return synthetic
    not-landed states for every planned deliverable so the gate
    reports the failure instead of passing blind.
    """
    try:
        results = await ArtifactFinalizer(session, task_plan).check_all()
    except (SessionCancelledError, SessionWrapupError):
        raise
    except Exception as exc:  # noqa: BLE001 - report, never silent-pass
        await session.log(f"{label}: deliverable check failed: {exc}")
        return [
            {
                "path": str(getattr(item, "path", "") or ""),
                "exists": False,
                "non_empty": False,
                "sections_missing": list(
                    getattr(item, "required_sections", None) or []),
                "check_error": f"{type(exc).__name__}: {exc}",
            }
            for item in (getattr(task_plan, "deliverables", None) or [])
        ]
    return [
        {
            "path": str(getattr(r, "path", "") or ""),
            "exists": bool(getattr(r, "exists", False)),
            "non_empty": bool(getattr(r, "non_empty", False)),
            "sections_missing": list(
                getattr(r, "sections_missing", None) or []),
        }
        for r in results or []
    ]


async def _deliverable_metadata(session, task_plan):
    """Reads real section data for the critic from the container.

    Runs the artifact finalizer's checks (existence, size, format,
    required sections extracted from the actual files) and returns
    ``{path: {"format": fmt, "sections": [...]}}`` for the critic.
    The finalizer runs again at the end of the run for the final
    message; this early run only feeds the critic real data instead of
    spec promises.
    """
    finalizer = ArtifactFinalizer(session, task_plan)
    try:
        results = await finalizer.check_all()
    except (SessionCancelledError, SessionWrapupError):
        raise
    except Exception as exc:  # noqa: BLE001 - critic gets plan data
        await session.log(f"early final check failed: {exc}")
        return {
            item.path: {"format": item.format, "sections": []}
            for item in task_plan.deliverables
        }
    metadata = {}
    for item, result in zip(task_plan.deliverables, results, strict=True):
        metadata[item.path] = {
            "format": item.format,
            "sections": list(result.sections_found or []),
        }
    return metadata


async def _run_independent_verification(
    session, task_plan, ledger, requirement_mapper, replay_details
):
    """Runs the P2-D1 IndependentVerifier + UnifiedCritic in the live path.

    Fetches the plan's deliverables (and source files) from the task
    container into a temporary directory and verifies them there, so the
    verifier never trusts the worker's own claims. Returns the
    VerificationReport, or None when verification could not run at all
    (a failure to verify is logged, never fatal).
    """
    paths = []
    for item in task_plan.deliverables:
        if item.path and item.path not in paths:
            paths.append(item.path)
        for src in (item.source_files or []):
            if src and src not in paths:
                paths.append(src)
    try:
        with tempfile.TemporaryDirectory(prefix="ple-verify-") as tmpdir:
            for rel in paths:
                if ".." in Path(rel).parts or Path(rel).is_absolute():
                    continue
                try:
                    data = await session.read_file(rel)
                except (SessionCancelledError, SessionWrapupError, TruncatedReadError):
                    raise
                except Exception:  # noqa: BLE001, S112 - missing file is a finding
                    continue
                target = Path(tmpdir) / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(
                    data if isinstance(data, (bytes, bytearray))
                    else str(data).encode("utf-8")
                )
            replay_records = []
            for detail in replay_details or []:
                head, _, rest = str(detail).partition(": ")
                status = rest.split(" ", 1)[0] if rest else ""
                if head and status in ("reproduced", "failed"):
                    # FIX (local verification): a replay record with an
                    # empty file_path was reported NOT_VERIFIABLE even
                    # when the replay passed, because the verifier
                    # requires an evidence location for PASS. The
                    # replayed calculation's id IS its evidence locator.
                    replay_records.append({
                        "calc_id": head,
                        "passed": status == "reproduced",
                        "file_path": head,
                        "location": "replay",
                        "detail": str(detail),
                    })
            verifier = IndependentVerifier()
            return verifier.verify(
                workspace_root=tmpdir,
                requirement_mapper=requirement_mapper,
                artifact_paths=paths,
                replay_results=replay_records,
                ledger=ledger,
                worker_claims=[],
            )
    except (SessionCancelledError, SessionWrapupError, TruncatedReadError):
        raise
    except Exception as exc:  # noqa: BLE001 - verification never kills a run
        await session.log(f"independent verification could not run: {exc}")
        return None


def _verification_findings_as_critic(report):
    """Converts an IndependentVerifier report to critic-shaped findings.

    The finalize gate reads finding["severity"] ("error" blocks,
    "warning" discloses) and finding["message"], so the gate behaves
    exactly as before when verification is clean.
    """
    findings = []
    for item in report.items:
        if item.status is VerificationStatus.PASS:
            continue
        if item.mandatory or item.status is VerificationStatus.FAIL:
            severity = "error"
        else:
            severity = "warning"
        findings.append({
            "severity": severity,
            "message": (
                f"{item.item_id}: {item.description}"
                + (f" — {item.detail}" if item.detail else "")
            ),
            "code": item.item_id,
            "location": item.evidence.format() if item.evidence else "",
        })
    return findings


async def _run_staged(session, task, task_plan, plan_rendered,
                      worker_tools, guard, dispatcher, mcp_defs,
                      worker_note, until, time_for,
                      budget=None, requirement_mapper=None):
    """Runs the staged flow for a plan with ``work_items`` (Appendix B).

    Each work item runs in its own fresh conversation; after each item
    the ledger is validated harness-side with one repair round. Then
    calculations are replayed, deliverables are generated from the
    ledger, the critic and arbitration run, the finalize gate decides,
    and a fresh-context auditor reviews before the verifier loop.

    Returns:
        The staged summary string, carrying the stage results, the
        gate outcome, and every limitation the final message must
        disclose (Rev 3.0 13.3).
    """
    lines = ["Staged run (fresh conversation per work item):"]
    limitations = []
    items = list(task_plan.work_items)
    items_by_id = {}
    for _pos, _it in enumerate(items):
        _iid = _it.get("id") or f"W{_pos + 1}"
        items_by_id[_iid] = _it

    # P2-D1: build the canonical WorkDAG (cycle detection, blocked
    # propagation) and drive items from its ready queue, ordered by the
    # Rev 4.0 §8.3 priority formula. A cycle aborts the staged run
    # before any item executes.
    try:
        dag = build_work_dag_from_plan(task_plan)
    except CycleError as exc:
        await session.log(f"staged: WorkDAG cycle detected: {exc}")
        lines.append(f"WorkDAG cycle detected, staged run aborted: {exc}")
        limitations.append(f"WorkDAG cycle detected: {exc}")
        lines.append("")
        lines.append("Stage summaries:")
        return "\n".join(lines)

    # Seed the ledger in the container; it is the state that carries
    # between stages.
    try:
        await session.write_file(
            LEDGER_FILENAME,
            json.dumps(_seed_ledger(task_plan), ensure_ascii=False),
        )
        await session.log("ledger seeded: " + LEDGER_FILENAME)
    except (SessionCancelledError, SessionWrapupError):
        raise
    except Exception as exc:  # noqa: BLE001 - stages may still write it
        await session.log(f"ledger seed failed: {exc}")
        limitations.append(f"ledger seed failed: {exc}")

    stage_summaries = []
    ledger = None
    # P2-D2: harness-side solver records, kept so the VERIFY stage can
    # still see deterministic solver outputs even if the model worker
    # rewrites the container ledger file without them.
    solver_evidence_records = []
    attempted: set[str] = set()
    while True:
        if isinstance(session, _LiveGuardedSession):
            session.context.ensure_can_start_request()
        # P2-D1: the canonical BudgetManager gates stage entry
        # (FINALIZE capped at 300 s); until()/time_for() remain the
        # wall-clock source for the agent deadlines below.
        if budget is not None and budget.must_enter_finalize():
            lines.append("Staged run stopped: entering FINALIZE (budget).")
            limitations.append(
                "staged run stopped early: entering FINALIZE (budget)")
            await session.log("staged: stopped, entering FINALIZE (budget)")
            break
        ready_ids = [
            rid for rid in prioritize_ready_queue(dag, None)
            if rid not in attempted
        ]
        if not ready_ids:
            break
        if budget is not None and not budget.can_start_work_item(0.0):
            lines.append("Staged run stopped: no work budget left.")
            limitations.append("staged run stopped early: no work budget left")
            await session.log("staged: stopped, no work budget left")
            break
        item_id = ready_ids[0]
        item = items_by_id.get(item_id)
        if item is None:
            attempted.add(item_id)
            continue
        title = item.get("title") or item_id
        deadline = until(CHECK_SHARE)
        if not time_for(deadline):
            lines.append(f"- {item_id} {title}: SKIPPED (out of time)")
            limitations.append(
                f"work item {item_id} {title!r} skipped: out of time")
            await session.log(f"staged: {item_id} skipped, out of time")
            break
        attempted.add(item_id)
        # P2-D2: ask the solver registry FIRST for this work item. A
        # matched solver with structured inputs runs deterministically
        # and its result is written to the ledger with evidence_ids;
        # anything else falls through to the model worker below. The
        # VERIFY stage still runs verifier.py + UnifiedCritic over the
        # ledger, so solver outputs are never exempted from checks.
        registry = get_default_registry()
        decision = registry.dispatch(item, task_plan=task_plan)
        if decision.route == "SOLVER" and decision.solver is not None:
            structured_inputs = item.get("solver_inputs")
            if isinstance(structured_inputs, dict) and structured_inputs:
                solver_result = registry.invoke(decision, structured_inputs)
                if solver_result.ok:
                    solver_records = _solver_ledger_records(
                        item, decision, solver_result
                    )
                    solver_evidence_ids = (
                        await _merge_solver_records_into_container_ledger(
                            session, [solver_records]
                        )
                    )
                    if not solver_evidence_ids:
                        solver_evidence_ids = [solver_records[2]]
                    solver_evidence_records.append(solver_records)
                    solver_summary = (
                        f"solved by registry solver "
                        f"{decision.solver.solver_id} "
                        f"(score {decision.score:.2f}); evidence "
                        f"{', '.join(solver_evidence_ids)}; "
                        f"requires verifier.py + UnifiedCritic review."
                    )
                    stage_summaries.append(solver_summary)
                    lines.append(
                        f"- {item_id} {title}: {solver_summary[:300]}"
                    )
                    await session.log(
                        f"registry: {item_id} solved by "
                        f"{decision.solver.solver_id}; evidence "
                        f"{', '.join(solver_evidence_ids)}"
                    )
                    dag.mark_done(item_id)
                    continue
                await session.log(
                    f"registry: solver {decision.solver.solver_id} "
                    f"failed for {item_id} "
                    f"({solver_result.error}); falling back to model worker"
                )
            else:
                await session.log(
                    f"registry: solver {decision.solver.solver_id} "
                    f"matched for {item_id} but no structured "
                    f"solver_inputs; falling back to model worker"
                )
        else:
            await session.log(
                f"registry: no solver for {item_id} "
                f"({decision.reason}); model worker"
            )
        stage_prompt = (
            f"{task}\n\n## Plan\n{plan_rendered}\n\n"
            f"## This stage: {item_id} — {title}\n"
            f"{item.get('description') or ''}\n\n"
            "Work ONLY on this stage. Maintain the engineering ledger "
            f"({LEDGER_FILENAME}) in the workdir as you go: every "
            "parameter with value, unit, provenance, and evidence; "
            "every calculation with its code_path, inputs, outputs, "
            "tolerances, and independent check; one register row per "
            "check family in the verification plan; one value per "
            "scenario, never one constant across scenarios. A "
            "calculation script must read inputs.json from its own "
            "directory (parameters as {name: {value, unit}}) and print "
            "exactly one JSON object of outputs to stdout. "
        )
        if task_plan.generation:
            stage_prompt += (
                "Do NOT write deliverable files yourself: after all "
                "stages the harness generates them from the ledger. "
            )
        stage_prompt += worker_note
        # P2-D5 (Item 2: D3 gap G-1 / D2 gap G-1): per-item MCP re-discovery.
        # Uses work_item["discipline"] when present, falls back to plan-level
        # task_plan.discipline when absent, and never hard-guesses a discipline.
        item_dispatcher = dispatcher
        item_worker_tools = worker_tools
        if getattr(session, "mcp_servers", None) and time_for(deadline):
            item_disc = str(item.get("discipline") or "").strip()
            plan_disc = str(getattr(task_plan, "discipline", "") or "").strip()
            resolved_discipline = item_disc or plan_disc
            disc_source = (
                "work_item"
                if item_disc
                else ("plan" if plan_disc else "none")
            )
            try:
                _item_disp, _item_mcp_defs, _item_ro, _item_cat = (
                    await _discover_mcp(
                        session,
                        work_item=item,
                        plan_discipline=resolved_discipline,
                    )
                )
                item_dispatcher = _item_disp
                item_worker_tools = TOOLS + _item_mcp_defs
                await session.log(
                    f"mcp per-item {item_id}: {len(_item_mcp_defs)} tool(s), "
                    f"discipline={resolved_discipline or 'none'} "
                    f"(source={disc_source})"
                )
            except (SessionCancelledError, SessionWrapupError):
                raise
            except Exception as exc:  # noqa: BLE001 - keep task-level MCP
                await session.log(
                    f"mcp per-item {item_id} failed ({exc}); "
                    "keeping task-level MCP tools"
                )
        messages = conversation(WORKER, session, stage_prompt)
        # P2-D5 (Item 1: P-04): exec timeout -> bounded replan (never infinite).
        replan_exhausted = False
        try:
            stage_summary = await agent(
                session, messages, item_worker_tools, deadline, final=True,
                mcp=item_dispatcher, guard=guard,
            )
        except ExecReplanRequired as exc:
            await session.log(
                f"guard P-04: {item_id} exec timeout after "
                f"{exc.attempts} attempt(s): {exc.command!r}; "
                "starting bounded replan"
            )
            if MAX_EXEC_REPLANS > 0 and time_for(deadline):
                messages.append({
                    "role": "user",
                    "content": (
                        f"Command timed out after {exc.attempts} bounded "
                        f"attempt(s): {exc.command!r}. Do not repeat the same "
                        "command; replan with a smaller/faster command or "
                        "alternative approach, then reply with your updated "
                        "summary."
                    ),
                })
                try:
                    stage_summary = await agent(
                        session, messages, item_worker_tools, deadline,
                        final=True, mcp=item_dispatcher, guard=guard,
                    )
                except ExecReplanRequired as exc2:
                    await session.log(
                        f"guard P-04: {item_id} bounded replan also timed out "
                        f"({exc2.command!r}); stopping retries"
                    )
                    replan_exhausted = True
                    stage_summary = (
                        f"P-04 bounded replan exhausted after exec timeout: "
                        f"{exc2.command!r}"
                    )
                    limitations.append(
                        f"guard P-04 {item_id}: exec timed out again during "
                        f"bounded replan ({exc2.command!r})"
                    )
            else:
                replan_exhausted = True
                stage_summary = (
                    f"P-04 exec timeout (no time left for replan): "
                    f"{exc.command!r}"
                )
                limitations.append(
                    f"guard P-04 {item_id}: exec timed out with no time for "
                    f"replan ({exc.command!r})"
                )
        stage_summaries.append(stage_summary or "")
        lines.append(
            f"- {item_id} {title}: "
            f"{(stage_summary or '(no summary)')[:300]}"
        )
        if replan_exhausted:
            dag.mark_failed(item_id, stage_summary)
            continue
        # Ledger checkpoint: harness-side validation, one repair round.
        ledger, issues = await _ledger_checkpoint(session, task_plan)
        errors = [i for i in issues if i.get("severity") == "error"]
        warnings = [i for i in issues if i.get("severity") == "warning"]
        await session.log(
            f"ledger checkpoint {item_id}: {len(errors)} errors, "
            f"{len(warnings)} warnings"
        )
        if errors and time_for(deadline):
            detail = "\n".join(
                f"- {issue['code']}: {issue['message']}"
                for issue in errors
            )
            messages.append({
                "role": "user",
                "content": (
                    "The ledger check found these errors; fix the "
                    f"ledger and the affected files, then reply with "
                    f"your updated summary:\n{detail}"
                ),
            })
            try:
                repaired = await agent(
                    session, messages, item_worker_tools, deadline, final=True,
                    mcp=item_dispatcher, guard=guard,
                )
            except ExecReplanRequired as exc:
                await session.log(
                    f"guard P-04: {item_id} ledger repair timed out "
                    f"({exc.command!r}); stopping repair"
                )
                limitations.append(
                    f"guard P-04 {item_id} repair: exec timed out "
                    f"({exc.command!r})"
                )
                repaired = None
            stage_summaries[-1] = repaired or stage_summaries[-1]
            ledger, issues = await _ledger_checkpoint(session, task_plan)
            errors = [i for i in issues if i.get("severity") == "error"]
            warnings = [
                i for i in issues if i.get("severity") == "warning"
            ]
            await session.log(
                f"ledger checkpoint {item_id} after repair: "
                f"{len(errors)} errors, {len(warnings)} warnings"
            )
        for issue in issues:
            limitations.append(
                f"ledger {item_id} {issue['code']}: {issue['message']}"
            )

        # P2-D1: record the item outcome in the WorkDAG. A checkpoint
        # failure is recorded once (the staged flow does one repair
        # round per item and moves on; it never exhausts the DAG retry
        # budget), and downstream items stay unready until this node is
        # DONE, so a broken ledger blocks dependent work instead of
        # letting it compute on unverified inputs.
        if errors:
            dag.mark_failed(
                item_id, "; ".join(i["message"] for i in errors)
            )
        else:
            dag.mark_done(item_id)

    for _nid in items_by_id:
        if _nid not in attempted:
            lines.append(f"- {_nid}: SKIPPED (not reached)")
            limitations.append(
                f"work item {_nid!r} skipped: not reached "
                "(blocked or out of time)")

    # P2-D2: when every item ran through the registry (no model worker
    # stage), no ledger checkpoint ever ran and `ledger` is still None
    # even though the container ledger file holds the solver records.
    # Load it here so replay / verification / generation still see it.
    if ledger is None:
        ledger, _read_error = await _read_ledger(session)
        if ledger is not None:
            await session.log(
                "registry: ledger loaded from container for VERIFY "
                "(no worker checkpoint ran)"
            )

    # P2-D2: restore any solver records the model worker may have
    # dropped when rewriting the container ledger, so VERIFY still
    # sees deterministic solver outputs.
    if ledger is not None and solver_evidence_records:
        _merge_solver_records_into_local_ledger(
            ledger, solver_evidence_records
        )

    # Calculation replay (independent re-run of the recorded scripts).
    # P2-D1: the detail lines are kept for the independent verifier below.
    replay_details: list[str] = []
    if ledger is not None:
        reproduced, failed, details = await _replay_calculations(
            session, ledger
        )
        replay_details = list(details)
        await session.log(
            f"calc replay: {reproduced} reproduced, {failed} failed"
        )
        lines.append(
            f"Calculation replay: {reproduced} reproduced, "
            f"{failed} failed."
        )
        for detail in details:
            lines.append(f"  - {detail}")
        if failed:
            limitations.append(
                f"{failed} calculation(s) did not reproduce on replay")
    else:
        lines.append("Calculation replay: skipped (no ledger).")
        limitations.append("no ledger: calculations could not be replayed")

    # Programmatic generation from the ledger (no hand-typed numbers).
    if ledger is not None and task_plan.generation:
        files, fallbacks, errors = await _generate_deliverables(
            session, task_plan, ledger
        )
        await session.log(
            f"generation: {len(files)} files, "
            f"{len(fallbacks)} fallbacks, {len(errors)} errors"
        )
        lines.append(
            f"Generation from ledger: {len(files)} file(s)"
            + (f", fallbacks: {'; '.join(fallbacks)}" if fallbacks
               else "")
            + (f", errors: {'; '.join(errors)}" if errors else "")
        )
        for error in errors:
            limitations.append(f"generation: {error}")
        for fallback in fallbacks:
            limitations.append(f"generation fallback: {fallback}")

    # Independent verification + arbitration + finalize gate (all
    # harness-side, no model calls).
    critic_findings = []
    arbitration_results = []
    if ledger is not None:
        # P2-D1: the IndependentVerifier + UnifiedCritic replace
        # critic_legacy in the live path. The early finalizer metadata
        # run (_deliverable_metadata) fed only the old critic, so it no
        # longer runs here; the verifier reads the real files instead.
        verification_report = await _run_independent_verification(
            session, task_plan, ledger, requirement_mapper, replay_details
        )
        if verification_report is not None:
            critic_findings = _verification_findings_as_critic(
                verification_report
            )
            for directive in verification_report.repair_directives:
                limitations.append(f"verification: {directive}")
            await session.log(
                "verification: "
                f"{verification_report.pass_count} passed, "
                f"{verification_report.fail_count} failed, "
                f"{verification_report.not_verifiable_count} not verifiable, "
                f"{verification_report.worker_self_claims_ignored} worker "
                "self-claim(s) ignored"
            )
        await session.log(
            f"critic: {len(critic_findings)} finding(s)")
        calcs = [c for c in ledger_mod.normalize_ledger_sections(
            ledger).get("calculations") or [] if isinstance(c, dict)]
        # P3-D6: log multipath decision before pairwise arbitration.
        # Decision is recorded only; skipping arbitration when required=False
        # is a P4 behavior change and is intentionally not applied here.
        from ple.quality.multipath import decide_multipath
        mp_decision = decide_multipath(
            risk_level="medium",
            calculation_impact="medium" if calcs else "none",
            is_key_numeric=bool(calcs),
        )
        mp_reason = (mp_decision.get("reasons") or [""])[0]
        await session.log(
            f"multipath: required={mp_decision['required']} ({mp_reason})"
        )
        for first in range(len(calcs)):
            for second in range(first + 1, len(calcs)):
                # P2-D2: arbitration compares two independent paths for
                # the SAME quantity. A deterministic solver calculation
                # (calc_id "solver-...") has no second path in the
                # ledger, and pairing it against an unrelated quantity
                # always "disagrees" (arbitrate fails every unshared
                # name), which would block the finalize gate on every
                # run that used a solver. Solver calcs are therefore
                # excluded from pairwise arbitration; they are still
                # reviewed by verifier.py + UnifiedCritic above.
                if str(calcs[first].get("calc_id") or "").startswith(
                    "solver-"
                ) or str(calcs[second].get("calc_id") or "").startswith(
                    "solver-"
                ):
                    continue
                result = arbitration_mod.arbitrate_calculations(
                    calcs[first], calcs[second], ledger)
                arbitration_results.append(result)
        await session.log(
            f"arbitration: {len(arbitration_results)} pair(s)")
        gate = arbitration_mod.finalize_gate(
            ledger, critic_findings, arbitration_results)
        await session.log(
            f"finalize gate: allow={gate['allow']}, "
            f"{len(gate['blockers'])} blocker(s)")
        lines.append(
            f"Critic: {len(critic_findings)} finding(s); "
            f"arbitration: {len(arbitration_results)} pair(s); "
            f"finalize gate: "
            f"{'allow' if gate['allow'] else 'BLOCKED'}."
        )
        limitations.extend(gate["limitations"])
        for blocker in gate["blockers"]:
            limitations.append(f"finalize gate: {blocker}")
        for finding in critic_findings:
            limitations.append(
                f"critic {finding['severity']}: {finding['message']}")
    else:
        lines.append("Critic: skipped (no ledger).")
        limitations.append("no ledger: critic could not run")
        graded = risk_mod.grade_failure(
            "ledger_missing",
            "no engineering ledger was produced; nothing could be "
            "verified",
        )
        limitations.append(
            f"failure grade {graded['grade']}: {graded['action']}")
        await session.log(
            f"staged failure grade: {graded['grade']}")

    # Fresh-context auditor (PE-style), before the verifier loop.
    if ledger is not None and time_for(until(CHECK_SHARE / 2)):
        audit_context = (
            f"## Task\n{task}\n\n## Plan\n{plan_rendered}\n\n"
            f"## Ledger summary\n{ledger_mod.ledger_summary(ledger)}\n\n"
            f"## Critic findings\n{json.dumps(critic_findings, ensure_ascii=False)[:4000]}\n\n"
            f"## Arbitration\n{json.dumps(arbitration_results, ensure_ascii=False)[:2000]}"
        )
        verdict = await agent(
            session,
            conversation(AUDITOR, session, audit_context),
            READ_ONLY,
            until(CHECK_SHARE / 2),
        )
        await session.log(f"auditor: {(verdict or '')[:1000]}")
        verdict_norm = (verdict or "").strip()
        if verdict_norm.strip("*_. \r\n\t").upper() in ("", "PASS"):
            lines.append("Auditor: PASS.")
        else:
            lines.append(f"Auditor findings:\n{verdict_norm[:2000]}")
            limitations.append(
                f"auditor: {verdict_norm[:500]}")

    if limitations:
        lines.append("\nLimitations (must be disclosed in the final "
                     "message):")
        for entry in limitations:
            lines.append(f"- {entry}")
    lines.append("")
    lines.append("Stage summaries:")
    for summary in stage_summaries:
        lines.append(summary or "(no summary)")
    return "\n".join(lines)


# P4 fix 2 (T19/T27 pilots): deliverable path anchoring + stub detection.
# T27 produced submission.zip under /filesystem/output/ instead of the
# task directory and deleted the correctly-placed copy; T19 never
# generated model.ifc and left solution.py a stub. Both scored 0 with
# empty artifacts. The checks below judge the real filesystem, never
# the model's own claims.
_STUB_MARKERS = (
    "NotImplementedError", "TODO", "FIXME", "raise NotImplemented",
    "pass  # stub", "stub implementation", "placeholder implementation",
)

# P4 fix 3 (T19/T27 reruns): the worker overclaimed -- T19's
# solution.py placed only 3 trunk runs (no branches/terminals/
# supports, 8 clashes, coverage 0.33/0.22/0) yet final_message said
# "clash-free, model.ifc ~148 KB, reconciliation PASS"; T27 claimed
# every check passed while the verifier found feasible=false. Judge
# executable deliverables by running them and checking the declared
# outputs really appear, flag scripts that are far too thin for the
# sections they must cover, and never let unverified claims stand.
_SCRIPT_RUN_TIMEOUT_S = 180
_MIN_LINES_PER_SECTION = 15


def _section_present(text: str, section: str) -> bool:
  """Loose section match: alphanumerics only, case-insensitive."""
  norm = lambda s: re.sub(r"[^a-z0-9]+", "", s.lower())  # noqa: E731
  needle = norm(section)
  return bool(needle) and needle in norm(text)


async def _run_script_deliverable(session, path, others) -> list[str]:
  """Execute a .py deliverable once per file version; list gaps.

  A script that crashes, times out, or fails to (re)produce the other
  declared deliverables is a deterministic gap, whatever the worker
  claimed. Re-runs of an unchanged file are skipped via a signature
  cache on the session.
  """
  quoted = shlex.quote(path)
  sig_res = await session.exec(
      f"stat -c '%s-%Y' {quoted} 2>/dev/null || echo nosig")
  signature = (sig_res.get("output") or "").strip()
  cache = getattr(session, "_script_run_cache", None)
  if cache is None:
    cache = {}
    try:
      session._script_run_cache = cache
    except Exception:  # noqa: BLE001 - cache is best-effort
      pass
  if cache.get(path) == signature and signature != "nosig":
    return []
  cache[path] = signature
  parent = str(Path(path).parent) or "."
  res = await session.exec(
      f"cd {shlex.quote(parent)} && timeout {_SCRIPT_RUN_TIMEOUT_S} "
      f"python3 {shlex.quote(Path(path).name)}; echo EXIT:$?")
  output = res.get("output") or ""
  match = re.search(r"EXIT:(\d+)", output)
  code = int(match.group(1)) if match else res.get("exit_code")
  if code != 0:
    tail = output.strip()[-500:]
    return [
        f"deliverable {path} does not run cleanly (exit {code}); "
        f"fix it so `python3 {path}` succeeds. Output tail: {tail}"
    ]
  gaps = []
  for other in others:
    chk = await session.exec(
        f"test -s {shlex.quote(other)} && echo OK || echo MISSING")
    if "OK" not in (chk.get("output") or ""):
      gaps.append(
          f"running {path} did not produce declared output {other} "
          f"(missing or empty after execution); make the script "
          f"actually generate it at exactly that path")
  return gaps


# P4 fix 4 (T09): register recall / numeric self-check / declared
# structure / cost consistency. Content is extracted from the real
# files in the container (stdlib only; openpyxl used when present,
# zip-XML text otherwise) and judged by ple.quality.register_gate.
_EXTRACT_CODE = r"""
import csv, html, io, json, re, sys, zipfile
out = {}
for path in sys.argv[1:]:
    entry = {"text": "", "sheets": [], "header": [], "rows": [],
             "sheet_rows": {}}
    low = path.lower()
    try:
        if low.endswith(".csv"):
            raw = open(path, encoding="utf-8", errors="replace").read()
            entry["text"] = raw[:262144]
            rows = list(csv.reader(io.StringIO(raw)))[:300]
            entry["rows"] = rows
            entry["header"] = rows[0] if rows else []
        elif low.endswith((".xlsx", ".docx", ".pptx")):
            try:
                import openpyxl
                wb = openpyxl.load_workbook(path, data_only=True)
                entry["sheets"] = list(wb.sheetnames)
                texts = list(wb.sheetnames)
                for name in wb.sheetnames:
                    rows = []
                    for row in wb[name].iter_rows(values_only=True):
                        vals = [c for c in row if c is not None]
                        if vals:
                            rows.append([c for c in row][:30])
                            texts.extend(str(c) for c in vals)
                        if len(rows) >= 300:
                            break
                    entry["sheet_rows"][name] = rows
                entry["text"] = "\n".join(texts)[:262144]
                wb.close()
            except Exception:
                z = zipfile.ZipFile(path)
                texts = []
                for name in z.namelist():
                    if name.endswith("workbook.xml"):
                        xml = z.read(name).decode("utf-8", "replace")
                        entry["sheets"] = re.findall(
                            r'<sheet[^>]*name="([^"]+)"', xml)
                    if name.endswith(".xml"):
                        texts.append(re.sub(
                            "<[^>]+>", " ",
                            z.read(name).decode("utf-8", "replace")))
                entry["text"] = html.unescape("\n".join(texts))[:262144]
        elif low.endswith((".md", ".txt", ".json", ".yaml", ".yml",
                           ".dxf", ".ifc", ".py")):
            entry["text"] = open(
                path, encoding="utf-8", errors="replace").read()[:262144]
    except Exception as exc:
        entry["error"] = str(exc)
    out[path] = entry
sys.stdout.write(json.dumps(out))
"""


async def _extract_deliverables(session, paths) -> dict:
  """Extract text/sheets/headers/rows for deliverable files."""
  if not paths:
    return {}
  cmd = "python3 -c " + shlex.quote(_EXTRACT_CODE) + " -- " + " ".join(
      shlex.quote(p) for p in paths)
  res = await session.exec(cmd)
  try:
    data = json.loads(res.get("output") or "{}")
  except (ValueError, TypeError):
    return {}
  return data if isinstance(data, dict) else {}


def _fix4_gaps(task_plan, extracted, constraints) -> list[str]:
  """Register/self-check/structure/cost gaps over extracted content."""
  gaps: list[str] = []
  texts = []
  register_text = ""
  register_rows = 0
  register_name = "constraint register"
  register_present = False
  for item in task_plan.deliverables:
    entry = extracted.get(item.path) or {}
    text = str(entry.get("text") or "")
    if text:
      texts.append(text)
    fmt = getattr(item, "format", "") or Path(item.path).suffix
    gaps.extend(register_gate_mod.structure_gaps(
        item.path, fmt, getattr(item, "required_sections", None) or [],
        entry, verification=getattr(item, "verification", "") or ""))
    if "register" in Path(item.path).name.lower():
      register_present = True
      register_text = text
      register_name = item.path
      rows = entry.get("rows") or []
      sheet_rows = entry.get("sheet_rows") or {}
      register_rows = max(
          [len(rows)] + [len(r) for r in sheet_rows.values()] + [0])
      if register_rows:
        register_rows -= 1  # header row
      elif text:
        register_rows = sum(
            1 for line in text.splitlines() if line.strip())
  # 2026-12-19 merge: a planned register that is missing/empty must
  # report a gap, not silently pass (old: `if constraints and
  # register_text`). No register in plan -> no register gate.
  if constraints and register_present:
    gaps.extend(register_gate_mod.register_coverage_gaps(
        register_text, register_rows, constraints,
        register_name=register_name))
    # Numeric self-check evidence lives in the register/ledger;
    # only gate on it when such a deliverable exists, otherwise
    # every task would burn repair rounds on a table nobody asked
    # for as a file.
    gaps.extend(register_gate_mod.self_check_gaps(texts, constraints))
  gaps.extend(register_gate_mod.cost_consistency_gaps(extracted))
  return gaps


async def _deliverable_gaps(session, task_plan, constraints=None) -> list[str]:
  """Rescue misplaced deliverables, then list deterministic gaps.

  For each plan deliverable missing (or empty) at its required path,
  search the filesystem for a same-named non-empty file and copy it to
  the required path. Remaining missing/empty deliverables and stub
  ``.py`` deliverables are returned as gap strings for the VERIFY
  repair loop.
  """
  gaps: list[str] = []
  if task_plan is None:
    return gaps
  try:
    return await _deliverable_gaps_inner(session, task_plan, constraints)
  except (SessionCancelledError, SessionWrapupError):
    raise
  except Exception as exc:  # noqa: BLE001 - never crash the run
    await session.log(f"deliverable check failed: {exc}")
    return gaps


async def _deliverable_gaps_inner(session, task_plan, constraints=None) -> list[str]:
  gaps: list[str] = []
  for item in task_plan.deliverables:
    path = item.path
    quoted = shlex.quote(path)
    res = await session.exec(f"test -s {quoted} && echo OK || echo MISSING")
    if "OK" not in (res.get("output") or ""):
      base = shlex.quote(Path(path).name)
      found = await session.exec(
          f"find /filesystem . -maxdepth 8 -type f -name {base} "
          f"-size +0c 2>/dev/null | head -20"
      )
      candidates = [
          line.strip() for line in (found.get("output") or "").splitlines()
          if line.strip() and line.strip() != path
      ]
      rescued = False
      for cand in candidates:
        parent = str(Path(path).parent)
        cp = await session.exec(
            f"mkdir -p {shlex.quote(parent)} && "
            f"cp -f {shlex.quote(cand)} {quoted} && test -s {quoted} "
            f"&& echo RESCUED"
        )
        if "RESCUED" in (cp.get("output") or ""):
          await session.log(
              f"deliverable rescue: {cand} -> {path} (was misplaced)")
          rescued = True
          break
      if not rescued:
        gaps.append(
            f"deliverable missing or empty at required path: {path} "
            f"(create it at exactly this path, not a relative variant)")
        continue
    if path.endswith(".py"):
      head = await session.exec(f"head -c 262144 {quoted}")
      text = head.get("output") or ""
      if any(marker in text for marker in _STUB_MARKERS) or len(
          text.strip()) < 40:
        gaps.append(
            f"deliverable {path} is still a stub/placeholder; "
            f"implement it fully")
        continue
      # Completeness heuristics (fix 3): declared sections must be
      # present in the script, and a script covering many sections
      # cannot be a handful of lines (T19: 3 trunk placements, all
      # sections missing, claimed complete).
      sections = [
          s for s in (getattr(item, "required_sections", None) or [])
          if s and s.strip()
      ]
      missing = [s for s in sections if not _section_present(text, s)]
      if missing and len(missing) * 2 >= len(sections):
        gaps.append(
            f"deliverable {path} is missing declared sections: "
            + ", ".join(missing)
            + "; implement every section fully (branches, terminals "
            "and supports included, not only main trunks)")
      code_lines = sum(
          1 for line in text.splitlines()
          if line.strip() and not line.strip().startswith("#"))
      if sections and code_lines < _MIN_LINES_PER_SECTION * len(sections):
        gaps.append(
            f"deliverable {path} looks too thin for its scope: "
            f"{code_lines} code lines for {len(sections)} required "
            f"sections; implement the full scope, not a skeleton")
      # Execute it and verify declared outputs appear (fix 3). Only
      # when the plan declares other deliverables the script is
      # expected to produce; a lone script is compile-checked by
      # the run itself, so run it too when it is the only output
      # only if it claims sections -- otherwise skip to avoid
      # surprising side effects from helper scripts.
      others = [
          d.path for d in task_plan.deliverables if d.path != path]
      if others:
        gaps.extend(await _run_script_deliverable(session, path, others))
  # P4 fix 4: register recall, numeric self-check, declared
  # structure (headers/sheets/sections/JSON), cost consistency.
  extracted = await _extract_deliverables(
      session, [item.path for item in task_plan.deliverables])
  gaps.extend(_fix4_gaps(task_plan, extracted, constraints or []))
  return gaps


async def solve(session):
  """Executes the planner, worker, and verifier loop for `session`.

  Args:
    session: Active `taskbridge.Session` for the task.

  Returns:
    The final summary message from the worker (or, when a structured
    plan exists, the honest final message built from the contract
    check).
  """
  total = session.time_left()
  # P2-D5 (D4 gap G-6): wrap session in GuardedSessionWrapper on the live
  # path so P-04 / P-05 / P-06 run inside the agent loop, not only serve.py.
  session = _wrap_live_session(session, total)

  # P3-D6: BudgetManager (FINALIZE capped at 300 s) is now the single timing
  # source for both stage entry and until()/time_for(). A session without a
  # deadline defaults to the official 6 h per-task limit while preserving
  # no-deadline semantics (until -> 0, time_for -> True).
  budget = build_capped_budget_manager(
      total if total and total > 0 else 6 * 3600.0
  )

  def until(share):
    """Computes the remaining seconds when `share` of total task time is left.

    Args:
      share: Fraction of total task time remaining (`0.0` to `1.0`).

    Returns:
      Remaining seconds threshold, or `0` if the task has no time limit.
    """
    return 0 if total is None else budget.total_timeout_s * share

  def time_for(wrap_up):
    """Checks whether at least `MIN_STEP_SEC` remains before `wrap_up`.

    Args:
      wrap_up: Remaining seconds threshold at which the next step wraps up.

    Returns:
      `True` if there is no deadline or at least `MIN_STEP_SEC` before
      `wrap_up`.
    """
    return total is None or budget.remaining_s() - wrap_up >= MIN_STEP_SEC
  fsm = AgentFSM()
  try:
    return await _solve_body(session, total, until, time_for, budget, fsm)
  except SessionCancelledError as exc:
    await session.log(f"guard P-06: task cancelled: {exc}")
    if hasattr(RunState, "CANCELLED"):
      try:
        fsm.transition(RunState.CANCELLED, reason="session_cancelled")
        await session.log("fsm: -> CANCELLED")
      except Exception as fsm_exc:  # noqa: BLE001 - already terminal or mock FSM
        await session.log(f"fsm: CANCELLED transition skipped: {fsm_exc}")
    cancel_summary = (
        f"Task cancelled ({session.context.cancel_reason or 'cancelled'}): "
        "stopped new requests and closed cleanly."
    )
    try:
      await session.emit_done(cancel_summary, status="cancelled")
    except SessionCancelledError as done_exc:
      await session.log(f"guard P-06: emit_done window expired: {done_exc}")
    session.final_message = cancel_summary
    return cancel_summary
  except SessionWrapupError as exc:
    await session.log(f"guard P-06: wrap-up/expired reached: {exc}")
    wrapup_summary = (
        f"Task stopped at wrap-up/deadline "
        f"({session.context.wrapup_reason or 'expired'})."
    )
    try:
      await session.emit_done(wrapup_summary, status="completed")
    except SessionCancelledError as done_exc:
      await session.log(f"guard P-06: wrap-up emit_done skipped: {done_exc}")
    session.final_message = wrapup_summary
    return wrapup_summary
  except FSMError:
    raise
  except Exception as exc:
    # P2-D5 (D1 leftover): record FAILED transition on unhandled crash in solve(),
    # mirroring drive_fsm(), then re-raise so callers still report the error.
    await session.log(f"fsm: unhandled exception ({type(exc).__name__}): {exc}")
    await session.log("fsm traceback:\n" + "".join(
        traceback.format_exception(type(exc), exc, exc.__traceback__))[-4000:])
    if hasattr(RunState, "FAILED") and not getattr(fsm, "is_terminal", False):
      try:
        fsm.transition(
            RunState.FAILED,
            reason=f"unhandled_exception:{type(exc).__name__}",
        )
        await session.log(f"fsm: -> FAILED ({type(exc).__name__})")
      except Exception as fsm_exc:  # noqa: BLE001 - mock FSM or already terminal
        await session.log(f"fsm: FAILED transition skipped: {fsm_exc}")
    raise


async def _solve_body(session, total, until, time_for, budget, fsm):
  await session.log(
      f"budget: total={budget.total_timeout_s:.0f}s, "
      f"finalize reserve={budget.finalize_reserve_s:.0f}s"
  )

  session.context.ensure_can_start_request()
  task = session.instruction

  fsm.transition(RunState.DISCOVER, reason="run_started")
  await session.log("fsm: RECEIVED -> DISCOVER")

  # WP2-3: snapshot the workspace first, so the original inputs are
  # protected from here on. A failure here only loses the protection,
  # never the task.
  inspector = None
  manifest = ""
  try:
    inspector = WorkspaceInspector(session)
    await inspector.snapshot()
    manifest = await inspector.manifest()
  except (SessionCancelledError, SessionWrapupError):
    raise
  except Exception as exc:  # noqa: BLE001 - degraded mode, keep going
    await session.log(f"workspace inspect failed: {exc}")
    inspector = None

  # WP2-2: discover the task's MCP servers, if any. A failure here only
  # loses the MCP tools, never the task.
  dispatcher = None
  mcp_defs, mcp_ro_defs, mcp_catalog = [], [], ""
  left = session.time_left()
  if session.mcp_servers and (left is None or left >= MCP_MIN_TIME_SEC):
    try:
      dispatcher, mcp_defs, mcp_ro_defs, mcp_catalog = await _discover_mcp(
          session
      )
      await session.log(
          f"mcp: {len(mcp_defs)} tools from"
          f" {len(session.mcp_servers)} server(s)"
      )
    except (SessionCancelledError, SessionWrapupError):
      raise
    except Exception as exc:  # noqa: BLE001 - degraded mode, keep going
      await session.log(f"mcp discovery failed: {exc}")
      dispatcher = None
      mcp_defs, mcp_ro_defs, mcp_catalog = [], [], ""

  book_id, book_text = (None, None)
  if _TASK_BOOKS is not None:
    book_id, book_text = _TASK_BOOKS.match_book(task)
  planner_task = task
  if book_text:
    await session.log(f"task book matched: {book_id}")
    planner_task = (
        f"{task}\n\n## Task execution manual ({book_id})\n"
        f"{_TASK_BOOKS.GUARD}\n\n{book_text}"
    )
  if manifest:
    planner_task += f"\n\n## Workspace manifest\n{manifest}"
  if mcp_catalog:
    planner_task += (
        "\n\n## MCP tools available\n"
        f"{mcp_catalog}\n"
        "Use the mcp_* tools to work with the task's applications;"
        " prefer them over recreating files by hand."
    )
  # P2-D1: PLAN runs parse_instruction BEFORE the model plans, so
  # unresolved questions reach the planner prompt instead of being
  # silently invented by the model (Rev 4.0 §8.2).
  pre_report = compile_requirements_and_coverage(task, None)
  if pre_report.unresolved_questions:
    planner_task += (
        "\n\n## Unresolved questions (do not silently invent answers;"
        " record them as unresolved)\n"
        + "\n".join(
            f"- [{q.code}] {q.question}"
            for q in pre_report.unresolved_questions
        )
    )
  # P4 fix: the §8.2 gate maps auto-extracted mandatory requirements
  # onto the plan, but the planner never saw that list (T24 pilot:
  # 7 of 8 unmapped, whole task finalized empty). Show it up front so
  # the first plan can cover each item by name.
  _mandatory = [r for r in getattr(pre_report, 'requirements', ()) if r.mandatory]
  if _mandatory:
    planner_task += (
        "\n\n## Mandatory requirements (coverage gate)\n"
        "Your plan is checked against these extracted requirements. "
        "Cover every one explicitly: name its file, format, standard, "
        "or limit in a deliverable (path / required_sections / "
        "verification) or a work item (title / description), reusing "
        "the requirement's own wording where possible.\n"
        + "\n".join(f"- [{r.req_id}] {r.text}" for r in _mandatory)
    )
  # WP2-1: the planner inspects the files first (as instructed above),
  # then answers with a structured JSON plan.
  planner_task += (
      "\n\nInspect the task's files with your tools first. Then:\n\n"
      f"{PLAN_JSON_INSTRUCTION}"
  )
  session.context.ensure_can_start_request()
  fsm.transition(RunState.PLAN, reason="planner_start")
  await session.log("fsm: DISCOVER -> PLAN")
  planner_messages = conversation(PLANNER, session, planner_task)
  plan_text = await agent(
      session,
      planner_messages,
      READ_ONLY + mcp_ro_defs,
      until(1 - PLAN_SHARE),
      mcp=dispatcher,
  )
  task_plan, errors = parse_plan(plan_text)
  if task_plan is None and errors and time_for(until(1 - PLAN_SHARE)):
    planner_messages.append(
        {"role": "user", "content": repair_prompt(errors)}
    )
    plan_text = await agent(
        session,
        planner_messages,
        READ_ONLY + mcp_ro_defs,
        until(1 - PLAN_SHARE),
        mcp=dispatcher,
    )
    task_plan, errors = parse_plan(plan_text)
  if task_plan is None:
    await session.log(
        "plan unstructured, using free text"
        f" ({'; '.join(errors)[:300]})"
    )
    plan_rendered = plan_text
    plan_paths = set()
  else:
    plan_rendered = render_plan(task_plan)
    plan_paths = {item.path for item in task_plan.deliverables}
  # P2-D1: map every parsed requirement to the plan's deliverables and
  # checks; Rev 4.0 §8.2 blocks the plan when a mandatory requirement
  # is unmapped. With no structured plan there is nothing to block, so
  # the legacy free-text path runs and the gap is logged, not hidden.
  coverage_mapper = None
  plan_blocked_reason = ""
  unmapped_mandatory: list = []
  if task_plan is not None:
    coverage_report = compile_requirements_and_coverage(task, task_plan)
    coverage_mapper = coverage_report.mapper
    # P4 fix: bounded repair loop instead of one-strike finalize.
    # Feed the exact unmapped requirements back and ask for a revised
    # plan that maps each one; keep the best (fewest unmapped) plan.
    for _round in range(MAX_PLAN_GATE_REPAIRS):
      if not coverage_report.gate.blocked:
        break
      if not time_for(until(1 - PLAN_SHARE)):
        break
      missing = [
          r for r in getattr(coverage_report, 'requirements', ())
          if r.req_id in coverage_report.gate.missing_mandatory_ids
      ]
      await session.log(
          f"plan gate repair {_round + 1}/{MAX_PLAN_GATE_REPAIRS}: "
          f"{coverage_report.gate.reason}"
      )
      planner_messages.append({
          "role": "user",
          "content": (
              "Your plan failed the mandatory-requirement coverage "
              "gate. These requirements are not mapped to any "
              "deliverable or work item:\n"
              + "\n".join(f"- [{r.req_id}] {r.text}" for r in missing)
              + "\nReply with the full revised JSON plan only (single "
              "```json fenced block). For each requirement above, "
              "explicitly name its file, format, standard, or limit "
              "in a deliverable's path/required_sections/verification "
              "or a work item's title/description, reusing the "
              "requirement's own wording. Keep everything else that "
              "was already correct."
          ),
      })
      plan_text = await agent(
          session,
          planner_messages,
          READ_ONLY + mcp_ro_defs,
          until(1 - PLAN_SHARE),
          mcp=dispatcher,
      )
      revised_plan, revised_errors = parse_plan(plan_text)
      if revised_plan is None:
        await session.log(
            "plan gate repair: revised plan unparseable"
            f" ({'; '.join(revised_errors)[:300]}), keeping prior plan"
        )
        break
      revised_report = compile_requirements_and_coverage(
          task, revised_plan
      )
      if (
          revised_report.gate.missing_mandatory_requirement_count
          >= coverage_report.gate.missing_mandatory_requirement_count
      ):
        await session.log(
            "plan gate repair: no improvement "
            f"({revised_report.gate.missing_mandatory_requirement_count}"
            " unmapped), keeping prior plan"
        )
        break
      task_plan = revised_plan
      plan_rendered = render_plan(task_plan)
      plan_paths = {item.path for item in task_plan.deliverables}
      coverage_report = revised_report
      coverage_mapper = coverage_report.mapper
    if coverage_report.gate.blocked:
      plan_blocked_reason = coverage_report.gate.reason
      unmapped_mandatory = [
          r for r in getattr(coverage_report, 'requirements', ())
          if r.req_id in coverage_report.gate.missing_mandatory_ids
      ]
      await session.log(
          f"plan gate still blocked after repair: {plan_blocked_reason}"
          " -- degrading to execute with limitation"
      )
  else:
    _unstructured = compile_requirements_and_coverage(task, None)
    await session.log(
        "plan unstructured: "
        f"{_unstructured.gate.missing_mandatory_requirement_count} "
        "mandatory requirement(s) unmapped, proceeding free-text"
    )
  await session.log(f"plan: {plan_rendered[:1000]}")

  worker_note = (
      "\n\n(The plan was built from this task type's execution manual; its "
      "formulas, pitfalls, and acceptance gates are in the plan above. Its "
      "example numbers are not task inputs.)"
      if book_text
      else ""
  )
  if inspector is not None:
    worker_note += (
        "\n\nDo not overwrite the task's original input files (see the "
        "workspace manifest) unless the plan lists a file as a deliverable "
        "to modify."
    )
  if dispatcher is not None:
    worker_note += (
        "\n\nMCP tools (mcp_*) call the task's applications (documents, "
        "spreadsheets, email, CAD). Use them for application work and "
        "read their results before writing anything."
    )
  _base_guard = (
      (lambda path: inspector.guard_write(path, plan_paths))
      if inspector is not None
      else None
  )
  guard = lambda path: harness_write_guard(path, _base_guard)  # noqa: E731
  worker_tools = TOOLS + mcp_defs
  if task_plan is not None and task_plan.deliverables:
    # P4 fix 2: anchor deliverable paths exactly (T27 wrote to
    # /filesystem/output/ instead of the task directory).
    worker_note += (
        "\n\nDeliverables must exist at exactly these paths when you "
        "finish (absolute paths stay absolute; do not resolve them "
        "relative to another directory, and do not delete a correctly "
        "placed copy):\n"
        + "\n".join(f"- {item.path}" for item in task_plan.deliverables)
    )
  # P4 fix 3: hard-constraint self-check with numeric evidence.
  # T19/T27 final messages claimed every check passed while the
  # verifier found clashes / infeasibility; claims without measured
  # evidence are how that happens.
  worker_note += (
      "\n\nBefore you claim completion, self-check EVERY hard "
      "constraint in the task one by one (limits, caps, coverage, "
      "connectivity, clash/clearance rules, required entity types "
      "and sections) and record the measured numeric evidence for "
      "each in the engineering ledger and your summary (value vs "
      "limit, pass/fail). Actually run any script deliverable "
      "(e.g. `python3 solution.py`) and confirm every declared "
      "output file exists non-empty at its exact path afterwards. "
      "Never claim a check passed without that evidence; anything "
      "you did not verify, or that failed, must be listed honestly "
      "under Limitations in your summary."
  )
  # P4 fix 4: constraint/check-family list for register recall and
  # numeric self-check gates (T09 register recall was 0.36).
  _constraints = [
      r.text for r in getattr(pre_report, 'requirements', ())
      if getattr(r, 'category', '') in ('constraint', 'standard')]
  for _family in register_gate_mod.extract_check_families(task):
    if _family not in _constraints:
      _constraints.append(_family)
  if _constraints:
    worker_note += (
        "\n\nConstraint register and self-check (checked "
        "deterministically): cover EVERY constraint/check family "
        "below with its own register row carrying numeric evidence "
        "(measured value vs limit, pass/fail) -- omitted rows score "
        "as failed checks. Declared headers, sheet names, sections "
        "and JSON blocks must appear exactly as declared, and any "
        "declared total cost must equal the sum of its ledger line "
        "items:\n"
        + "\n".join(f"- {c}" for c in _constraints[:60])
    )
  if unmapped_mandatory:
    # P4 fix: gate semantics retained as a recorded limitation, but
    # execution proceeds -- an unmapped plan must never finalize an
    # empty task (T24 pilot). The worker is told to satisfy the
    # unmapped requirements anyway.
    worker_note += (
        "\n\nMandatory requirements the plan did not map (satisfy "
        "them anyway and say how in your summary):\n"
        + "\n".join(f"- [{r.req_id}] {r.text}" for r in unmapped_mandatory)
    )
  session.context.ensure_can_start_request()
  fsm.transition(RunState.EXECUTE, reason="plan_ready")
  await session.log("fsm: PLAN -> EXECUTE")
  # P4 fix 2: the staged path never assigned `work`, so the VERIFY fix
  # loop crashed with UnboundLocalError (T19/T27). It is created lazily
  # below when a fix round actually needs a worker conversation.
  work = None
  if task_plan is not None and task_plan.work_items:
    # Phase 3 staged flow (Appendix B): fresh conversation per work
    # item, ledger checkpoints, replay, generation, critic,
    # arbitration, finalize gate, and auditor. The verifier loop and
    # finalizer below run on its summary exactly as in the legacy path.
    summary = await _run_staged(
        session, task, task_plan, plan_rendered, worker_tools, guard,
        dispatcher, mcp_defs, worker_note, until, time_for,
        budget=budget, requirement_mapper=coverage_mapper,
    )
  else:
    work = conversation(
        WORKER, session, f"{task}\n\n## Plan\n{plan_rendered}{worker_note}"
    )
    try:
      summary = await agent(
          session,
          work,
          worker_tools,
          until(CHECK_SHARE),
          final=True,
          mcp=dispatcher,
          guard=guard,
      )
    except ExecReplanRequired as exc:
      await session.log(
          f"guard P-04: worker exec timeout after {exc.attempts} "
          f"attempt(s): {exc.command!r}; starting bounded replan"
      )
      if MAX_EXEC_REPLANS > 0 and time_for(until(CHECK_SHARE)):
        work.append({
            "role": "user",
            "content": (
                f"Command timed out after {exc.attempts} bounded "
                f"attempt(s): {exc.command!r}. Do not repeat the same "
                "command; replan with a smaller/faster command or "
                "alternative approach, then reply with your updated "
                "summary."
            ),
        })
        try:
          summary = await agent(
              session,
              work,
              worker_tools,
              until(CHECK_SHARE),
              final=True,
              mcp=dispatcher,
              guard=guard,
          )
        except ExecReplanRequired as exc2:
          await session.log(
              "guard P-04: worker bounded replan also timed out "
              f"({exc2.command!r}); stopping retries"
          )
          summary = (
              "P-04 bounded replan exhausted after exec timeout: "
              f"{exc2.command!r}"
          )
      else:
        summary = (
            f"P-04 exec timeout (no time left for replan): {exc.command!r}"
        )
    # P3-D6: run IndependentVerifier on the legacy single-conversation path
    # before entering the model VERIFIER loop (ledger is None on legacy path).
    if task_plan is not None:
      legacy_report = await _run_independent_verification(
          session, task_plan, None, coverage_mapper, []
      )
      if legacy_report is not None:
        await session.log(
            "verification (legacy): "
            f"{legacy_report.pass_count} passed, "
            f"{legacy_report.fail_count} failed, "
            f"{legacy_report.not_verifiable_count} not verifiable"
        )
        legacy_findings = _verification_findings_as_critic(legacy_report)
        if legacy_findings:
          lim_lines = [
              f"- verifier {f['severity']}: {f['message']}"
              for f in legacy_findings
          ]
          summary = (
              (summary or "")
              + "\n\nLimitations (independent verification):\n"
              + "\n".join(lim_lines)
          )

  # P4 fix5 pre-delivery gate: deterministic checks over plan + ledger
  # after the worker finishes (both staged and legacy paths) and before
  # the verifier loop. Branch-endpoint coverage, collision/clearance
  # self-check, and constraint-scaled ledger completeness. Errors trigger
  # adaptive repair rounds (2026-12-18 fix 4: continue while errors
  # fall, cap MAX_DELIVERY_GATE_ROUNDS, time-share guard unchanged);
  # unresolved errors degrade gracefully with disclosed limitations.
  gate_landing_errors = []
  gate_errors = []
  gate_rounds_done = 0
  gate_failure_report = ""
  if task_plan is not None:
    ledger, ledger_err = await _read_ledger(session)
    if ledger is None:
      await session.log(f"delivery gate: {ledger_err}")
    deliverable_states = await _delivery_gate_states(session, task_plan)
    mcp_write_log = (
        list(getattr(dispatcher, "write_log", None) or [])
        if dispatcher is not None else None
    )
    gate_issues, gate_report_lines = delivery_gate_mod.run_delivery_gate(
        task_plan, ledger,
        deliverable_states=deliverable_states,
        mcp_write_log=mcp_write_log,
    )
    gate_errors = [i for i in gate_issues if i.get("severity") == "error"]
    await session.log(
        f"delivery gate: {len(gate_errors)} error(s), "
        f"{len(gate_issues) - len(gate_errors)} warning(s)"
    )
    await _log_gate_issues(session, gate_issues)
    for gate_round in range(MAX_DELIVERY_GATE_ROUNDS):
      if not gate_errors or not time_for(until(CHECK_SHARE / 2)):
        break
      prev_gate_error_count = len(gate_errors)
      if work is None:
        work = conversation(
            WORKER,
            session,
            f"{task}\n\n## Plan\n{plan_rendered}{worker_note}\n\n"
            f"## Current summary\n{summary or '(no summary)'}",
        )
      work.append({
          "role": "user",
          "content": (
              delivery_gate_mod.repair_prompt(gate_issues, task_plan, ledger)
              + "\n\nFix these issues, update the ledger and affected "
              "files, then reply with your updated summary."
          ),
      })
      summary = (
          await agent(
              session,
              work,
              worker_tools,
              until(CHECK_SHARE / 2),
              final=True,
              mcp=dispatcher,
              guard=guard,
          )
          or summary
      )
      ledger, ledger_err = await _read_ledger(session)
      if ledger is None:
        await session.log(
            f"delivery gate (round {gate_round + 1}): {ledger_err}"
        )
      deliverable_states = await _delivery_gate_states(
          session, task_plan,
          label=f"delivery gate (round {gate_round + 1})")
      mcp_write_log = (
          list(getattr(dispatcher, "write_log", None) or [])
          if dispatcher is not None else None
      )
      gate_issues, gate_report_lines = delivery_gate_mod.run_delivery_gate(
          task_plan, ledger,
          deliverable_states=deliverable_states,
          mcp_write_log=mcp_write_log,
      )
      gate_errors = [i for i in gate_issues if i.get("severity") == "error"]
      gate_rounds_done = gate_round + 1
      await session.log(
          f"delivery gate after repair round {gate_round + 1}: "
          f"{len(gate_errors)} error(s), "
          f"{len(gate_issues) - len(gate_errors)} warning(s)"
      )
      await _log_gate_issues(
          session, gate_issues,
          label=f"delivery gate after repair round {gate_round + 1}")
      if not delivery_gate_should_continue(
          prev_gate_error_count, len(gate_errors), gate_rounds_done
      ):
        if gate_errors:
          await session.log(
              "delivery gate: stopping repair rounds "
              f"({prev_gate_error_count} -> {len(gate_errors)} error(s) "
              f"after round {gate_rounds_done}; not converging or "
              "round cap reached)"
          )
        break
    if gate_errors:
      # 2026-12-19 merge: unresolved gate errors must ship with an
      # explicit failure report; can_finish is the code predicate
      # (errors==0, or round cap reached + report present). Adaptive
      # early stop (not converging / time guard) also lands here:
      # report is generated either way, never silent degradation.
      gate_failure_report = build_failure_report(
          gate_errors=gate_errors,
          repair_round=gate_rounds_done,
          max_repair_rounds=MAX_DELIVERY_GATE_ROUNDS,
      )
      await session.log(
          "delivery gate: "
          f"{len(gate_errors)} unresolved error(s) after "
          f"{gate_rounds_done} repair round(s); failure report "
          f"{'generated' if gate_failure_report else 'EMPTY'}; "
          "can_finish="
          f"{can_finish(gate_errors, gate_rounds_done, MAX_DELIVERY_GATE_ROUNDS, gate_failure_report)}"
      )
    gate_landing_errors = [
        i for i in gate_errors
        if i.get("code") in (
            "DG_DELIVERABLE_NOT_LANDED", "DG_RUBRIC_SECTION_MISSING")
    ]
    gate_block_lines = list(gate_report_lines)
    if gate_errors:
      gate_block_lines.append(
          "Delivery gate degraded (unresolved errors after "
          f"{gate_rounds_done} repair round(s) or time limit; "
          "continuing with disclosed limitations):"
      )
      for item in gate_errors:
        gate_block_lines.append(
            f"- {item.get('code', 'DG_UNKNOWN')}: {item.get('message', '')}"
        )
    if gate_block_lines:
      gate_text = "\n".join(gate_block_lines)
      summary = f"{summary}\n\n{gate_text}" if summary else gate_text
  else:
    # 2026-12-25: every task log must carry a delivery-gate line.
    # T15 (1224) had none because the plan was unstructured, which
    # read as "gate cleared" in the batch ledger. Skipped is logged
    # as skipped -- never as a pass.
    await session.log(
        "delivery gate: skipped (plan unstructured, no structured "
        "deliverables to check); gate NOT passed"
    )
  fsm.transition(RunState.VERIFY, reason="work_done")
  await session.log("fsm: EXECUTE -> VERIFY")
  # P4 fix 2: deterministic deliverable check (real filesystem) before
  # the model verifier; misplaced files are rescued, missing/stub
  # deliverables force repair rounds even if the verifier says PASS.
  det_gaps = await _deliverable_gaps(session, task_plan, _constraints)
  if det_gaps:
    await session.log(
        "deliverable gaps (deterministic): " + "; ".join(det_gaps))
  prev_verdict = None
  for _ in range(MAX_FIX_ROUNDS):
    if not time_for(until(CHECK_SHARE / 2)):
      break
    review = (
        f"## Task\n{task}\n\n## Plan\n{plan_rendered}\n\n## The engineer's"
        f" summary\n{summary}"
    )
    verdict = await agent(
        session,
        conversation(VERIFIER, session, review),
        READ_ONLY + mcp_ro_defs,
        until(CHECK_SHARE / 2),
        mcp=dispatcher,
    )
    await session.log(f"verifier: {verdict[:1000]}")
    verdict_norm = re.sub(r"\s+", " ", verdict.strip().upper())
    if (prev_verdict is not None and verdict_norm == prev_verdict
        and not det_gaps):
      # No progress: the same gaps twice means another round will not help.
      await session.log("verifier: same gaps twice, stopping early")
      break
    prev_verdict = verdict_norm
    # PASS alone in any letter case (Markdown emphasis and a full stop aside),
    # or an empty reply, names no gaps -- unless the deterministic
    # deliverable check found missing/stub files (P4 fix 2).
    if verdict.strip("*_. \r\n\t").upper() in ("", "PASS"):
      if not det_gaps:
        break
      verdict = (
          "Deterministic deliverable check failed:\n"
          + "\n".join(f"- {gap}" for gap in det_gaps)
      )
    if not time_for(WRAP_UP_SEC):
      break
    if work is None:
      work = conversation(
          WORKER, session,
          f"{task}\n\n## Plan\n{plan_rendered}{worker_note}\n\n"
          f"## Previous summary\n{summary}",
      )
    work.append({
        "role": "user",
        "content": (
            "A reviewer checked your files and found these"
            f" gaps:\n{verdict}\n\nFix them, then reply with your updated"
            " summary."
        ),
    })
    try:
      summary = (
          await agent(
              session,
              work,
              worker_tools,
              WRAP_UP_SEC,
              final=True,
              mcp=dispatcher,
              guard=guard,
          )
          or summary
      )
    except ExecReplanRequired as exc:
      await session.log(
          f"guard P-04: verify fix timed out ({exc.command!r}); "
          "stopping fix loop"
      )
      break
    det_gaps = await _deliverable_gaps(session, task_plan, _constraints)
  fsm.transition(RunState.FINALIZE, reason="verified")
  # Final rescue pass: a fix round may have written to a wrong path.
  # Fix 3: keep the remaining gaps -- they become honest limitations
  # in the final message instead of unverified pass claims.
  final_gaps = await _deliverable_gaps(session, task_plan, _constraints)
  await session.log("fsm: VERIFY -> FINALIZE")
  if plan_blocked_reason:
    summary = (summary or "") + (
        "\n\nLimitation (plan coverage gate, Rev 4.0 §8.2): "
        f"{plan_blocked_reason} Execution proceeded after bounded "
        "plan repair; the unmapped requirements were handed to the "
        "worker explicitly."
    )

  # WP2-5: check the deliverables against the plan contract and build
  # the final message honestly from the results.
  final = summary or session.final_message
  if task_plan is not None:
    try:
      finalizer = ArtifactFinalizer(session, task_plan)
      results = await finalizer.check_all()
      final = finalizer.build_final_message(
          summary or "", results,
          gate_errors=gate_errors or None,
          failure_report=gate_failure_report or None,
      )
      session.final_message = final
      passed_count = sum(1 for r in results if r.passed)
      await session.log(
          "final check:"
          f" {passed_count}/{len(results)}"
          " deliverables passed"
      )
      # Fix6 verdict unification: gate landing errors vs final check.
      # Files may legitimately change in verifier fix rounds, so a
      # mismatch is logged and the final (fresh) check is authoritative.
      if bool(gate_landing_errors) == (passed_count == len(results)) \
          and results:
        await session.log(
            "final check vs delivery gate conflict: gate landing "
            f"errors={len(gate_landing_errors)}, final "
            f"{passed_count}/{len(results)} passed; final check "
            "authoritative")
    except (SessionCancelledError, SessionWrapupError):
      raise
    except Exception as exc:  # noqa: BLE001 - keep the worker summary
      await session.log(f"final check failed: {exc}")
  else:
    # 2026-12-25: every task log must carry a final-check line
    # (T15 1224 had none). Skipped is logged as skipped, not a pass.
    await session.log(
        "final check: skipped (plan unstructured, no structured "
        "deliverables to check); 0/0 deliverables passed, NOT a pass"
    )
  if final_gaps:
    final = (
        (final or "")
        + "\n\nLimitations (deterministic deliverable check, "
        "unresolved):\n"
        + "\n".join(f"- {gap}" for gap in final_gaps)
        + "\nAny claim above that these items pass is unverified."
    )
    session.final_message = final
  fsm.transition(RunState.DONE, reason="done")
  return final
