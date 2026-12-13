"""P2-D5 Item 3 (D2 gap G-5) and Item 4 (G-3, G-4, D1 FSM crash path) tests."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
from typing import Any
from unittest.mock import patch

import pytest

from ple import fsm as fsm_mod
from ple import solve as solve_mod
from ple.engineering import ledger as ledger_mod
from ple.solvers import registry as registry_mod

# --- Item 3 (D2 gap G-5): Solver Dataclass Adapters ---


def test_t27_live_registered_json_invoke_matches_direct_call() -> None:
    """Verification fix F-5: T27 REGISTERED must rest on a REAL invocation.

    The D5 dialogue's test only proved coercion against a fake module
    (fake SiteSpec + stub calc returning 1.234). This test dispatches a real
    work item and invokes the REAL calc_qz_kpa with pure JSON dict inputs,
    then compares against a direct real call with identical values.
    """
    from ple.engineering.wind_diaphragm import SiteSpec, calc_qz_kpa

    reg = registry_mod.get_default_registry()
    spec = reg.get("structural.wind_diaphragm.t27")
    assert spec is not None
    assert spec.status == "REGISTERED"

    decision = reg.dispatch(
        {
            "id": "W-T27",
            "title": "Compute wind velocity pressure qz",
            "description": "ASCE 7 wind diaphragm velocity pressure",
            "discipline": "structural",
            "task_type": "wind_diaphragm",
        }
    )
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == "structural.wind_diaphragm.t27"

    res = reg.invoke(
        decision,
        {
            "z_m": 12.0,
            "site": {"risk_cat": "III", "v_mph": 115.0, "exposure": "C"},
            "edition": "7-16",
        },
    )
    assert res.ok is True
    assert res.error is None
    direct = calc_qz_kpa(12.0, SiteSpec(risk_cat="III", v_mph=115.0, exposure="C"), "7-16")
    assert res.outputs == direct


def test_t24_live_registered_json_invoke_matches_direct_call() -> None:
    """Verification fix F-5: T24 REGISTERED via completed adapters + real call.

    Builds real JSON dicts from the T24 segment fixture payload
    (AlternativeConfig / UtilityResult / FinancialConfig via dataclasses.asdict)
    and invokes the REAL run_lcca_yearly through the registry; the result must
    equal a direct real call. The D5 dialogue only coerced ``alt`` against a
    fake module and left T24 PARTIAL; F-5 also coerces ``fin`` (from_dict)
    and ``util`` (**dict) from their real on-disk definitions.
    """
    from t24.test_t24_and_protocol_p1 import _sample_t24_payload

    from ple.engineering.t24_condensate_lcca import (
        AlternativeConfig,
        FinancialConfig,
        ThermalConfig,
        calc_thermal_utilities,
        run_lcca_yearly,
    )

    reg = registry_mod.get_default_registry()
    spec = reg.get("hvac_economics.lcca.t24")
    assert spec is not None
    assert spec.status == "REGISTERED"

    raw = _sample_t24_payload(include_overtemp=False)
    fin = FinancialConfig.from_dict(raw["financial"])
    thermal = ThermalConfig.from_dict(raw["thermal"])
    alt = AlternativeConfig.from_dict(raw["alternatives"][1])
    util = calc_thermal_utilities(alt, thermal, fin)

    decision = reg.dispatch(
        {
            "id": "W-T24",
            "title": "Condensate life cycle cost analysis LCCA",
            "description": "NIST Handbook 135 condensate LCCA yearly cashflows",
            "discipline": "hvac_economics",
            "task_type": "lcca",
        }
    )
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == "hvac_economics.lcca.t24"

    res = reg.invoke(
        decision,
        {
            "alt": dataclasses.asdict(alt),
            "util": dataclasses.asdict(util),
            "fin": dataclasses.asdict(fin),
        },
    )
    assert res.ok is True
    assert res.error is None
    direct = run_lcca_yearly(alt, util, fin)
    # LccaResult carries a pandas DataFrame (cashflow_df); dict == on it is
    # ambiguous, so compare scalar fields plainly and the frame with .equals().
    out_d = dataclasses.asdict(res.outputs)
    dir_d = dataclasses.asdict(direct)
    out_df = out_d.pop("cashflow_df")
    dir_df = dir_d.pop("cashflow_df")
    assert out_d == dir_d
    assert out_df.equals(dir_df)


def test_t29_live_registered_json_invoke_matches_direct_call() -> None:
    """Verification fix F-5: T29 REGISTERED via completed adapters + real call.

    Builds real JSON dicts from the T29 segment fixture
    (dataclasses.asdict; fastener gauge keys stringified to simulate JSON,
    which the adapter must normalize back to int) and invokes the REAL
    optimize_roof_deck_design through the registry; the result must equal a
    direct real call. The D5 dialogue only coerced ``deck_catalog`` against a
    fake module and left T29 PARTIAL; F-5 also coerces fasteners (with int
    gauge keys) and zones from their real on-disk definitions.
    """
    from t29.test_roof_deck_t29 import _build_t29_scenario

    from ple.engineering.roof_deck_t29 import optimize_roof_deck_design

    reg = registry_mod.get_default_registry()
    spec = reg.get("structural.roof_deck.t29")
    assert spec is not None
    assert spec.status == "REGISTERED"

    decks, fast_by_ga, zones, diaph_geom, _raw_input = _build_t29_scenario()
    deck_dicts = [dataclasses.asdict(d) for d in decks]
    fast_dicts = {str(g): [dataclasses.asdict(c) for c in cs] for g, cs in fast_by_ga.items()}
    zone_dicts = [dataclasses.asdict(z) for z in zones]

    decision = reg.dispatch(
        {
            "id": "W-T29",
            "title": "Optimize roof deck design limit states",
            "description": "SDI roof deck zone six limit state optimization",
            "discipline": "structural",
            "task_type": "roof_deck_design",
        }
    )
    assert decision.route == "SOLVER"
    assert decision.solver is not None
    assert decision.solver.solver_id == "structural.roof_deck.t29"

    res = reg.invoke(
        decision,
        {
            "deck_catalog": deck_dicts,
            "fastener_catalog_by_gauge": fast_dicts,
            "zones": zone_dicts,
            "diaph_geom": dict(diaph_geom),
            "basis": "LRFD",
        },
    )
    assert res.ok is True
    assert res.error is None
    direct = optimize_roof_deck_design(decks, fast_by_ga, zones, diaph_geom, basis="LRFD")
    assert res.outputs == direct


def test_t19_registered_with_adapter() -> None:
    reg = registry_mod.get_default_registry()
    spec = reg.get("mep.routing.t19")
    assert spec is not None
    assert spec.status == "REGISTERED"
    assert spec.entrypoint == "solve_mep_routing"
    assert "mep.routing.t19" in registry_mod._SOLVER_INPUT_ADAPTERS


# --- Item 4 (D4 gap G-3): empty_ledger register_rows cleanup ---


def test_g3_empty_ledger_serializes_register_once_without_register_rows() -> None:
    led = ledger_mod.empty_ledger("t-g3")
    assert "register" in led
    assert "register_rows" not in led

    ev = ledger_mod.record_backup_evidence(
        led,
        source_path="inputs/spec.xlsx",
        backup_path="_harness/backup/v01__spec.xlsx",
        sha256="b" * 64,
        size_bytes=512,
    )
    led["register"].append(
        ledger_mod.new_register_row(
            "R-1", "Check", status="pass", evidence_ids=[ev["evidence_id"]]
        )
    )
    parsed = json.loads(ledger_mod.dumps(led))
    assert "register" in parsed
    assert "register_rows" not in parsed
    assert len(parsed["register"]) == 1
    assert ledger_mod.register_coverage(parsed)["total_rows"] == 1
    assert ledger_mod.ledger_summary_dict(parsed)["register_row_count"] == 1


def test_g3_legacy_dict_with_register_rows_still_readable() -> None:
    legacy = {
        "register": [],
        "register_rows": [
            {"row_id": "R-LEGACY", "status": "pass", "evidence_ids": ["EV-1"]}
        ],
    }
    cov = ledger_mod.register_coverage(legacy)
    assert cov["total_rows"] == 1
    assert cov["passed_rows"] == 1


# --- Item 4 (D4 gap G-4): _RoutedSession.http local validation ---


def _make_routed_session_for_http(serve_mod: Any) -> tuple[Any, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []

    class _Ctx:
        instruction = "test"
        session_id = "s-g4"
        timeout_s = 60.0
        workspace_dir = "/work"
        def __init__(self) -> None:
            self.metadata = {"mcp_servers": [{"name": "srv", "url": "http://mcp.local"}]}

    class _Router:
        cancelled = False

        def register(self, rid: str) -> asyncio.Future[dict[str, Any]]:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            fut.set_result(
                {
                    "ok": True,
                    "status": 200,
                    "headers": {},
                    "body_b64": base64.b64encode(b"pong").decode(),
                    "truncated": False,
                }
            )
            return fut

    session = serve_mod._RoutedSession(ws=object(), ctx=_Ctx(), router=_Router(), budget=None)

    async def _fake_send(msg: dict[str, Any]) -> None:
        sent.append(msg)

    session.send = _fake_send  # P2-D5 verification fix F-4: dropped the
    # now-unused mypy suppression comment on this line.
    return session, sent


def test_g4_routed_session_http_rejects_disallowed_method_locally() -> None:
    import serve
    import taskbridge

    async def _run() -> None:
        session, sent = _make_routed_session_for_http(serve)
        with pytest.raises(taskbridge.TaskError, match="method"):
            await session.http("http://mcp.local/rpc", method="TRACE", body=b"{}")
        assert sent == []

    asyncio.run(_run())


def test_g4_routed_session_http_rejects_oversize_body_locally() -> None:
    import serve
    import taskbridge

    async def _run() -> None:
        session, sent = _make_routed_session_for_http(serve)
        oversize = b"a" * (serve.MAX_HTTP_BYTES + 1)
        with pytest.raises(taskbridge.TaskError, match="MAX_HTTP_BYTES"):
            await session.http("http://mcp.local/rpc", method="POST", body=oversize)
        assert sent == []

    asyncio.run(_run())


def test_g4_routed_session_http_normalizes_valid_method_and_sends() -> None:
    import serve

    async def _run() -> None:
        session, sent = _make_routed_session_for_http(serve)
        resp = await session.http("http://mcp.local/rpc", method="post", body=b"ping")
        assert resp["status"] == 200
        assert resp["body"] == b"pong"
        assert len(sent) == 1
        assert sent[0]["method"] == "POST"

    asyncio.run(_run())


# --- Item 4 (D1 leftover): solve.py crash path FSM FAILED transition ---


def test_d1_solve_unhandled_crash_transitions_fsm_to_failed_and_reraises() -> None:
    class _CrashSession:
        task_id = "t-crash"
        instruction = "Crash test"
        workdir = "."  # P2-D5 verification fix F-1: see test_d5_live_guards.py.
        mcp_servers: tuple[Any, ...] = ()
        final_message = ""

        def __init__(self) -> None:
            self.logs: list[str] = []

        def time_left(self) -> float:
            return 300.0

        async def log(self, msg: str) -> None:
            self.logs.append(msg)

    created_fsms: list[fsm_mod.AgentFSM] = []
    real_fsm_cls = fsm_mod.AgentFSM

    def _capture_fsm(*args: Any, **kwargs: Any) -> fsm_mod.AgentFSM:
        inst = real_fsm_cls(*args, **kwargs)
        created_fsms.append(inst)
        return inst

    class _OpenReport:
        unresolved_questions: tuple[Any, ...] = ()

    async def _boom(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("boom_in_planner")

    async def _run() -> None:
        raw = _CrashSession()
        with (
            patch.object(solve_mod, "AgentFSM", side_effect=_capture_fsm),
            patch.object(solve_mod, "WorkspaceInspector", side_effect=RuntimeError("skip")),
            patch.object(solve_mod, "compile_requirements_and_coverage", return_value=_OpenReport()),
            patch.object(solve_mod, "agent", side_effect=_boom),
            pytest.raises(RuntimeError, match="boom_in_planner"),
        ):
            await solve_mod.solve(raw)

        assert len(created_fsms) == 1
        fsm = created_fsms[0]
        assert fsm.state is fsm_mod.RunState.FAILED
        assert fsm.history[-1].to_state is fsm_mod.RunState.FAILED
        assert fsm.history[-1].reason == "unhandled_exception:RuntimeError"
        assert any("fsm: -> FAILED (RuntimeError)" in line for line in raw.logs)

    asyncio.run(_run())
