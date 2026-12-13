"""P2-D4 unit tests for model config, session lifecycle, and evidence grading.

Covers:
- Model client config hardening (no bare KeyError on missing MODEL_NAME,
  centralized validation, startup logging, retry classification, context
  truncation, local-model.md documentation & zero hardcoded secrets).
- TaskSessionContext lifecycle (deadline, cancel flag, usage accounting, wrap-up).
- Evidence ledger grading (E1-E4/EX), E_SOURCE_NO_EVIDENCE audit, and blocking
  unbacked solver/model parameters into unresolved_questions.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ple import config
from ple.engineering import ledger as ledger_mod
from ple.protocol.session import (
    SessionCancelledError,
    SessionWrapupError,
    TaskSessionContext,
)


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# --- Model Config & Local Model Doc Tests ---


def test_missing_model_name_raises_model_config_error_not_keyerror(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with (
        caplog.at_level(logging.ERROR),
        pytest.raises(config.ModelConfigError) as exc_info,
    ):
        config.validate_model_config(env={}, require_model=True)
    assert not isinstance(exc_info.value, KeyError)
    assert "MODEL_NAME" in str(exc_info.value)
    assert "MODEL_NAME" in caplog.text


def test_non_strict_validation_allows_import_without_model_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        cfg = config.validate_model_config(env={}, require_model=False)
    assert cfg.model_name == ""
    assert cfg.max_output_tokens == config.DEFAULT_MAX_OUTPUT_TOKENS
    assert "MODEL_NAME" in caplog.text


def test_valid_local_model_env_parses_all_fields() -> None:
    env = {
        "MODEL_NAME": "gemini/gemini-3.5-flash-lite",
        "OPENAI_BASE_URL": "http://127.0.0.1:4000/v1",
        "OPENAI_API_KEY": "test-only-dummy-value",
        "MAX_OUTPUT_TOKENS": "16384",
        "MODEL_TIMEOUT_S": "90.5",
        "MODEL_MAX_RETRIES": "3",
        "RETRY_WAITS": "0.5,1.5,3.0",
        "REASONING_EFFORT": "high",
    }
    cfg = config.validate_model_config(env=env, require_model=True, require_api_key=True)
    assert cfg.model_name == "gemini/gemini-3.5-flash-lite"
    assert cfg.max_output_tokens == 16384
    assert cfg.timeout_s == 90.5
    assert cfg.max_retries == 3
    assert cfg.retry_waits == (0.5, 1.5, 3.0)
    assert cfg.reasoning_effort == "high"
    # Redacted summary must never leak API key value.
    summary = cfg.redacted_summary()
    assert "test-only-dummy-value" not in str(summary)
    assert summary["openai_api_key_set"] is True


def test_invalid_numeric_and_reasoning_params_rejected() -> None:
    bad_env = {
        "MODEL_NAME": "gemini/gemini-3.5-flash-lite",
        "MAX_OUTPUT_TOKENS": "-5",
        "MODEL_TIMEOUT_S": "0",
        "MODEL_MAX_RETRIES": "abc",
        "REASONING_EFFORT": "ultra",
    }
    with pytest.raises(config.ModelConfigError) as exc_info:
        config.validate_model_config(env=bad_env, require_model=True)
    msg = str(exc_info.value)
    assert "MAX_OUTPUT_TOKENS" in msg
    assert "MODEL_TIMEOUT_S" in msg
    assert "MODEL_MAX_RETRIES" in msg
    assert "REASONING_EFFORT" in msg


def test_retryable_error_classification_and_backoff() -> None:
    assert config.is_retryable_error(429) is True
    assert config.is_retryable_error(503) is True
    assert config.is_retryable_error(400) is False
    assert config.is_retryable_error(401) is False
    assert config.is_retryable_error(TimeoutError("read timed out")) is True
    assert config.compute_retry_delay(0, (1.0, 2.0, 4.0)) == 1.0
    assert config.compute_retry_delay(10, (1.0, 2.0, 4.0)) == 4.0


def test_context_full_truncation_preserves_system_and_latest() -> None:
    msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "old-turn-1 " * 20},
        {"role": "assistant", "content": "old-turn-2 " * 20},
        {"role": "user", "content": "latest-question"},
    ]
    trimmed = config.truncate_messages_for_context(msgs, max_context_chars=40)
    assert trimmed[0]["role"] == "system"
    assert trimmed[-1]["content"] == "latest-question"
    assert len(trimmed) == 2


def test_local_model_doc_exists_and_forbids_neon_locally() -> None:
    doc = Path(__file__).resolve().parents[1] / "docs" / "local-model.md"
    assert doc.exists()
    text = doc.read_text(encoding="utf-8")
    assert "gemini/gemini-3.5-flash-lite" in text
    assert "local.env" in text
    assert "google-cloud/gemini-4-neon" in text
    assert "Vertex AI" in text


# --- Session Lifecycle Tests ---


def test_task_session_context_deadline_and_wrapup() -> None:
    clk = _FakeClock(100.0)
    ctx = TaskSessionContext(task_id="T03", timeout_s=60.0, wrapup_window_s=15.0, clock=clk)
    assert ctx.remaining_s() == 60.0
    assert ctx.can_start_new_request() is True
    assert ctx.in_wrapup_window() is False

    clk.advance(50.0)
    assert ctx.remaining_s() == 10.0
    assert ctx.in_wrapup_window() is True

    ctx.enter_wrapup("near_deadline")
    assert ctx.can_start_new_request() is False
    with pytest.raises(SessionWrapupError):
        ctx.ensure_can_start_request()


def test_task_session_context_cancel_and_usage_accounting() -> None:
    clk = _FakeClock(500.0)
    ctx = TaskSessionContext(task_id="T14", timeout_s=120.0, cancel_window_s=10.0, clock=clk)
    ctx.usage.add_llm_usage(prompt_tokens=1200, completion_tokens=300)
    ctx.usage.record_tool_call("exec")
    ctx.usage.record_tool_call("read")
    assert ctx.usage.total_tokens == 1500
    assert ctx.usage.llm_calls == 1
    assert ctx.usage.tool_calls == 2

    ctx.request_cancel("user_abort")
    assert ctx.cancelled is True
    with pytest.raises(SessionCancelledError):
        ctx.ensure_can_start_request()

    payload = ctx.build_done_payload("Stopped cleanly after cancel.")
    assert payload["type"] == "done"
    assert payload["status"] == "cancelled"
    assert payload["usage"]["total_tokens"] == 1500


# --- Evidence Grade & Ledger Gate Tests ---


@pytest.mark.parametrize("grade", ["E1", "E2", "E3", "E4", "EX"])
def test_new_evidence_accepts_all_valid_grades(grade: str) -> None:
    ev = ledger_mod.new_evidence("EV-1", "specs/load.pdf", "p.4", grade=grade)
    assert ev["grade"] == grade


def test_new_evidence_rejects_invalid_grade() -> None:
    with pytest.raises(ValueError, match="Invalid evidence grade"):
        ledger_mod.new_evidence("EV-BAD", "specs/load.pdf", "p.1", grade="E9")


def test_validate_ledger_retains_e_source_no_evidence() -> None:
    led = ledger_mod.empty_ledger()
    led["parameters"].append(
        ledger_mod.new_parameter("bus_voltage", 480.0, "V", provenance="source", evidence_ids=[])
    )
    issues = ledger_mod.validate_ledger(led)
    codes = {i["code"] for i in issues}
    assert "E_SOURCE_NO_EVIDENCE" in codes


def test_validate_ledger_flags_invalid_grade_and_unsupported_calc() -> None:
    led = ledger_mod.empty_ledger()
    led["evidence"].append({"evidence_id": "EV-1", "source_path": "a.pdf", "grade": "BAD"})
    led["parameters"].append(
        ledger_mod.new_parameter("k_factor", 1.25, "-", provenance="model", evidence_ids=[])
    )
    led["calculations"].append(
        ledger_mod.new_calculation("C-1", "k_factor * 10", {"k_factor": 1.25}, 12.5)
    )
    issues = ledger_mod.validate_ledger(led)
    codes = {i["code"] for i in issues}
    assert "E_INVALID_EVIDENCE_GRADE" in codes
    assert "E_SOURCE_NO_EVIDENCE" in codes
    assert "E_CALC_UNSUPPORTED_PARAM" in codes


def test_solver_or_model_output_without_evidence_blocked_into_unresolved() -> None:
    led = ledger_mod.empty_ledger()
    admitted, entry = ledger_mod.record_solver_or_model_output(
        led,
        name="settlement_mm",
        value=18.4,
        unit="mm",
        evidence_ids=[],
        is_solver=False,
    )
    assert admitted is False
    assert entry["code"] == "E_SOURCE_NO_EVIDENCE"
    assert len(led["parameters"]) == 0
    assert len(led["unresolved_questions"]) == 1
    assert ledger_mod.filter_admissible_parameters(led) == {}


def test_solver_output_with_valid_evidence_admitted_and_serializable() -> None:
    led = ledger_mod.empty_ledger()
    led["evidence"].append(
        ledger_mod.new_evidence("EV-SOLVER-1", "solvers/t03.py", "run_1", grade="E2")
    )
    admitted, param = ledger_mod.record_solver_or_model_output(
        led,
        name="voltage_drop_pct",
        value=2.14,
        unit="%",
        evidence_ids=["EV-SOLVER-1"],
        is_solver=True,
    )
    assert admitted is True
    assert param["evidence_ids"] == ["EV-SOLVER-1"]
    assert "voltage_drop_pct" in ledger_mod.filter_admissible_parameters(led)
    assert ledger_mod.validate_ledger(led) == []

    roundtrip = ledger_mod.loads(ledger_mod.dumps(led))
    # Canonical ledger_summary still returns the string brief; the dict
    # form is ledger_summary_dict (P2-D4 local-verification adaptation).
    summary = ledger_mod.ledger_summary_dict(roundtrip)
    assert summary["valid"] is True
    assert summary["evidence_by_grade"]["E2"] == 1


def test_register_coverage_and_backup_evidence() -> None:
    led = ledger_mod.empty_ledger()
    ev = ledger_mod.record_backup_evidence(
        led,
        source_path="inputs/panel.xlsx",
        backup_path="_harness/backup/v01__inputs__panel.xlsx",
        sha256="a" * 64,
        size_bytes=4096,
    )
    assert ev["grade"] == "E2"
    led["register"].append(
        ledger_mod.new_register_row("R-1", "Backup verified", status="pass", evidence_ids=[ev["evidence_id"]])
    )
    cov = ledger_mod.register_coverage(led)
    assert cov["total_rows"] == 1
    assert cov["evidence_coverage"] == 1.0
    assert cov["pass_rate"] == 1.0
