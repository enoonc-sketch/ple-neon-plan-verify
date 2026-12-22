"""Model, client, and tuning constants for the PLE harness.

Importing this module reads ``MODEL_NAME`` (required) and
``REASONING_EFFORT`` / ``MAX_OUTPUT_TOKENS`` (optional) from the
environment and builds the shared OpenAI-compatible client. The
evaluator sets ``OPENAI_BASE_URL`` and ``OPENAI_API_KEY`` for every model.

P2-D4 hardening (kept additive over the P1/D1-D3 constants below):
- Missing ``MODEL_NAME`` no longer raises a bare ``KeyError`` at import
  time; it is validated centrally through :func:`validate_model_config`,
  which raises the clear ``ModelConfigError`` instead.
- ``REASONING_EFFORT`` accepts ``"max"`` (the old ``EFFORT`` logic still
  selects it for Claude / GLM / GPT-6 / DeepSeek-V4 models).
- The module-level ``RETRY_WAITS`` default is the historical schedule
  ``(5, 15, 30, 60, 120, 240, 480)`` (about 16 min of backoff), not the
  short D4-draft schedule; the agent loop depends on the long schedule.
- ``client`` construction is tolerated at import time when credentials
  are absent (``client`` becomes ``None``); callers that actually need
  a client must use :func:`build_async_openai_client`, which raises
  ``ModelConfigError`` with a clear message.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import openai

logger = logging.getLogger(__name__)

# Allowed reasoning effort values (empty string means unset / provider default).
# "max" is included: the canonical EFFORT selection below still chooses it
# for Claude / GLM / GPT-6 / DeepSeek-V4 models.
VALID_REASONING_EFFORTS: frozenset[str] = frozenset(
    {"", "none", "low", "medium", "high", "max"}
)

# Default numeric limits and retry schedule.
DEFAULT_MAX_OUTPUT_TOKENS: int = 32000
MAX_ALLOWED_OUTPUT_TOKENS: int = 1_000_000
DEFAULT_MODEL_TIMEOUT_S: float = 120.0
DEFAULT_COMMAND_TIMEOUT_S: float = 1800.0
DEFAULT_MAX_RETRIES: int = 4
# Historical retry schedule (P1): seven waits totalling ~16 min; the free
# model went down for longer than the old 5-wait total during the wind
# re-run, so the agent loop depends on this long schedule.
DEFAULT_RETRY_WAITS: tuple[float, ...] = (5.0, 10.0, 20.0, 40.0, 60.0, 90.0, 120.0, 180.0, 240.0, 300.0, 300.0, 300.0)

# Budget split constants (consistent with canonical BudgetSplit: 0.10/0.65/0.17/0.08).
BUDGET_SPLIT_PLAN: float = 0.10
BUDGET_SPLIT_WORK: float = 0.65
BUDGET_SPLIT_VERIFY: float = 0.17
BUDGET_SPLIT_FINALIZE: float = 0.08
FINALIZE_CAP_S: float = 300.0

# Retryable HTTP status codes for model API calls.
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})


class ModelConfigError(RuntimeError):
    """Raised when required model configuration is missing or invalid."""


@dataclass(frozen=True)
class ModelConfig:
    """Validated model client configuration."""

    model_name: str
    openai_base_url: str | None
    openai_api_key: str | None
    max_output_tokens: int
    timeout_s: float
    max_retries: int
    retry_waits: tuple[float, ...]
    reasoning_effort: str

    def redacted_summary(self) -> dict[str, Any]:
        """Return a log-safe summary without exposing API keys."""
        return {
            "model_name": self.model_name or "<unset>",
            "openai_base_url": self.openai_base_url or "<default>",
            "openai_api_key_set": bool(self.openai_api_key),
            "max_output_tokens": self.max_output_tokens,
            "timeout_s": self.timeout_s,
            "max_retries": self.max_retries,
            "retry_waits": list(self.retry_waits),
            "reasoning_effort": self.reasoning_effort or "<default>",
        }


def _parse_int_env(
    env: Mapping[str, str],
    name: str,
    default: int,
    *,
    min_value: int,
    max_value: int | None = None,
    errors: list[str],
) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        errors.append(f"{name} must be an integer (got {raw!r})")
        return default
    if value < min_value:
        errors.append(f"{name} must be >= {min_value} (got {value})")
    if max_value is not None and value > max_value:
        errors.append(f"{name} must be <= {max_value} (got {value})")
    return value


def _parse_float_env(
    env: Mapping[str, str],
    name: str,
    default: float,
    *,
    min_value: float,
    errors: list[str],
) -> float:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        errors.append(f"{name} must be a number (got {raw!r})")
        return default
    if value <= min_value:
        errors.append(f"{name} must be > {min_value} (got {value})")
    return value


def _parse_retry_waits(
    env: Mapping[str, str],
    errors: list[str],
) -> tuple[float, ...]:
    raw = env.get("RETRY_WAITS")
    if raw is None or raw.strip() == "":
        return DEFAULT_RETRY_WAITS
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        errors.append("RETRY_WAITS must contain at least one non-negative number")
        return DEFAULT_RETRY_WAITS
    waits: list[float] = []
    for part in parts:
        try:
            w = float(part)
        except ValueError:
            errors.append(f"RETRY_WAITS contains non-numeric entry {part!r}")
            return DEFAULT_RETRY_WAITS
        if w < 0:
            errors.append(f"RETRY_WAITS entries must be >= 0 (got {w})")
            return DEFAULT_RETRY_WAITS
        waits.append(w)
    return tuple(waits)


def validate_model_config(
    env: Mapping[str, str] | None = None,
    *,
    require_model: bool = True,
    require_api_key: bool = False,
    log: logging.Logger | None = None,
) -> ModelConfig:
    """Validate model environment variables centrally.

    Logs clear startup diagnostics for any missing or invalid variables.
    Raises ``ModelConfigError`` (never bare ``KeyError``) when validation fails.
    """
    source_env = os.environ if env is None else env
    active_log = logger if log is None else log
    errors: list[str] = []
    warnings: list[str] = []

    model_name = source_env.get("MODEL_NAME", "").strip()
    if not model_name:
        msg = (
            "Missing required environment variable MODEL_NAME. "
            "For local runs, set MODEL_NAME=gemini/gemini-3.5-flash-lite via local.env "
            "(see docs/local-model.md)."
        )
        if require_model:
            errors.append(msg)
        else:
            warnings.append(msg)

    openai_base_url = source_env.get("OPENAI_BASE_URL", "").strip() or None
    openai_api_key = source_env.get("OPENAI_API_KEY", "").strip() or None
    if require_api_key and not openai_api_key:
        errors.append(
            "Missing required environment variable OPENAI_API_KEY. "
            "Provide it via environment or local.env (never hardcode keys in source)."
        )

    max_output_tokens = _parse_int_env(
        source_env,
        "MAX_OUTPUT_TOKENS",
        DEFAULT_MAX_OUTPUT_TOKENS,
        min_value=1,
        max_value=MAX_ALLOWED_OUTPUT_TOKENS,
        errors=errors,
    )
    timeout_s = _parse_float_env(
        source_env,
        "MODEL_TIMEOUT_S",
        DEFAULT_MODEL_TIMEOUT_S,
        min_value=0.0,
        errors=errors,
    )
    max_retries = _parse_int_env(
        source_env,
        "MODEL_MAX_RETRIES",
        DEFAULT_MAX_RETRIES,
        min_value=0,
        max_value=20,
        errors=errors,
    )
    retry_waits = _parse_retry_waits(source_env, errors)

    reasoning_effort = source_env.get("REASONING_EFFORT", "").strip().lower()
    if reasoning_effort not in VALID_REASONING_EFFORTS:
        errors.append(
            f"REASONING_EFFORT must be one of {sorted(VALID_REASONING_EFFORTS)} "
            f"(got {reasoning_effort!r})"
        )

    for warn in warnings:
        active_log.warning("Startup config notice: %s", warn)

    if errors:
        detail = "; ".join(errors)
        active_log.error("Model configuration validation failed: %s", detail)
        raise ModelConfigError(f"Model configuration invalid: {detail}")

    cfg = ModelConfig(
        model_name=model_name,
        openai_base_url=openai_base_url,
        openai_api_key=openai_api_key,
        max_output_tokens=max_output_tokens,
        timeout_s=timeout_s,
        max_retries=max_retries,
        retry_waits=retry_waits,
        reasoning_effort=reasoning_effort,
    )
    active_log.info("Loaded model config: %s", cfg.redacted_summary())
    return cfg


def require_model_name(env: Mapping[str, str] | None = None) -> str:
    """Return validated ``MODEL_NAME`` or raise ``ModelConfigError``."""
    return validate_model_config(env=env, require_model=True).model_name


def is_retryable_error(error: BaseException | int) -> bool:
    """Determine whether a model request error or HTTP status code is retryable."""
    if isinstance(error, int):
        return error in RETRYABLE_STATUS_CODES

    status_code = getattr(error, "status_code", None)
    if isinstance(status_code, int):
        return status_code in RETRYABLE_STATUS_CODES

    if isinstance(error, (TimeoutError, ConnectionError)):
        return True

    name = type(error).__name__.lower()
    return any(
        tok in name
        for tok in ("ratelimit", "timeout", "connection", "internalserver", "serviceunavailable")
    )


def compute_retry_delay(
    attempt: int,
    retry_waits: Sequence[float] = DEFAULT_RETRY_WAITS,
) -> float:
    """Return bounded backoff delay in seconds for 0-based ``attempt``."""
    if attempt < 0:
        raise ValueError("attempt must be >= 0")
    if not retry_waits:
        return 0.0
    idx = min(attempt, len(retry_waits) - 1)
    return float(retry_waits[idx])


def truncate_messages_for_context(
    messages: Sequence[dict[str, Any]],
    max_context_chars: int,
    *,
    preserve_system: bool = True,
) -> list[dict[str, Any]]:
    """Trim oldest non-system messages when total character length exceeds budget.

    Always preserves the leading system message (if ``preserve_system=True``)
    and the most recent user/assistant message so the model loop can continue
    cleanly without overflowing the context window.
    """
    if max_context_chars <= 0:
        raise ValueError("max_context_chars must be > 0")
    if not messages:
        return []

    def _msg_len(msg: Mapping[str, Any]) -> int:
        content = msg.get("content", "")
        if isinstance(content, str):
            return len(content)
        return len(str(content))

    system_msgs: list[dict[str, Any]] = []
    body_msgs: list[dict[str, Any]] = []
    for idx, m in enumerate(messages):
        copied = dict(m)
        if preserve_system and idx == 0 and copied.get("role") == "system":
            system_msgs.append(copied)
        else:
            body_msgs.append(copied)

    sys_chars = sum(_msg_len(m) for m in system_msgs)
    remaining = max(0, max_context_chars - sys_chars)

    kept_reversed: list[dict[str, Any]] = []
    used = 0
    for msg in reversed(body_msgs):
        mlen = _msg_len(msg)
        if kept_reversed and used + mlen > remaining:
            break
        if not kept_reversed and mlen > remaining and remaining > 0:
            # Truncate the single most recent message to fit remaining budget.
            content = str(msg.get("content", ""))
            marker = "\n...[truncated for context limit]"
            keep_len = max(0, remaining - len(marker))
            msg = {**msg, "content": content[:keep_len] + marker}
            kept_reversed.append(msg)
            used = remaining
            break
        kept_reversed.append(msg)
        used += mlen

    kept = list(reversed(kept_reversed))
    return system_msgs + kept


def build_async_openai_client(
    config: ModelConfig | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Any:
    """Create an ``openai.AsyncOpenAI`` client from validated config.

    Does not make any network calls. Raises ``ModelConfigError`` if required
    configuration is missing or the ``openai`` package is unavailable.
    """
    cfg = config if config is not None else validate_model_config(env=env, require_model=True)
    try:
        import openai
    except ImportError as exc:
        raise ModelConfigError("openai package is not installed") from exc

    kwargs: dict[str, Any] = {
        "timeout": cfg.timeout_s,
        "max_retries": 0,  # Retries are controlled explicitly by the agent loop.
    }
    if cfg.openai_base_url:
        kwargs["base_url"] = cfg.openai_base_url
    if cfg.openai_api_key:
        kwargs["api_key"] = cfg.openai_api_key
    return openai.AsyncOpenAI(**kwargs)


# Module-level boot config: validated leniently so importing this module
# never raises on a missing MODEL_NAME (P2-D4). Strict checks happen in
# validate_model_config(require_model=True) / build_async_openai_client.
_BOOT_CONFIG = validate_model_config(require_model=False)

MODEL: str = _BOOT_CONFIG.model_name
# The model's highest reasoning level: max for Claude, GLM, GPT-6 and
# DeepSeek-V4, high for the others (Gemini refuses max). REASONING_EFFORT
# overrides it.
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
EFFORT = os.environ.get("REASONING_EFFORT") or (
    "max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high"
)
# a fix round wraps up this long before the time limit, and a wrap-up call may
# take as long
WRAP_UP_SEC = 240
MIN_WRAP_UP_SEC = 240
# Rev 3.0 section 7.3: the wrap-up reserve is the larger of the minimum and
# 6% of the time the task started with.
WRAP_UP_FRACTION = 0.06


def wrap_up_sec(total_seconds):
    """Wrap-up reserve for a task that started with `total_seconds`.

    Rev 3.0 section 7.3: ``max(config.min_wrap_up_sec, 0.06 * remaining_initial)``.
    With no time limit the minimum applies.
    """
    if total_seconds is None:
        return MIN_WRAP_UP_SEC
    return max(MIN_WRAP_UP_SEC, int(WRAP_UP_FRACTION * total_seconds))
WRAP_UP = {
    "role": "user",
    "content": "Time is up for this step. Stop and reply with your answer.",
}
RESULT_CHARS = 20_000  # a longer tool result loses its middle
# Seconds between retries once the SDK's own quick retries are exhausted.
# Extended 2026-12-08: the free model went down for longer than the old
# 5-wait total (~4 min) during the wind re-run, so the agent gave up mid-task.
# Seven waits total ~16 min; still capped by the step's wrap-up deadline.
RETRY_WAITS = _BOOT_CONFIG.retry_waits
# How endpoints word a 400 saying the conversation no longer fits the context
# window: Claude, OpenAI and vLLM, Gemini, xAI.
CONTEXT_FULL = re.compile(
    r"context.?(length|window)|prompt is too long|maximum prompt length"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
CUT_KEEP = 1000  # characters a tool result keeps once the context is full
# times in a row an empty or cut-off reply gets a "continue" before the run
# stops
MAX_NUDGES = 3
# lower it for a small context window
MAX_OUTPUT_TOKENS = _BOOT_CONFIG.max_output_tokens
# Claude caches a prompt prefix only when marked with cache_control. Each call
# marks the system prompt and the latest message (using 2 of Claude's 4 cache
# breakpoints) so each turn reads the prior conversation from cache. Other
# providers cache automatically without markers.
CACHE_MARK = "claude" in MODEL.lower()
# the planner wraps up once it has used this share of the task's time
PLAN_SHARE = 0.1
# Rev 3.0 section 7.3 budget split: parse 8-12% / work 55-65% /
# verify+fix 15-22% / finalize 8-12%. The shares below add up to 1.0
# with PLAN_SHARE; CHECK_SHARE (work's end) is VERIFY_SHARE +
# FINALIZE_SHARE, unchanged from Phase 2.
WORK_SHARE = 0.65
VERIFY_SHARE = 0.17
FINALIZE_SHARE = 0.08
# the worker wraps up when this share is left, to keep time for checking and
# fixing
CHECK_SHARE = VERIFY_SHARE + FINALIZE_SHARE
# the engineering ledger file the worker maintains in the task container
# (Rev 3.0 sections 5.1, 6.3)
LEDGER_FILENAME = "engineering_ledger.json"
# a check or a fix round starts only with this long to work before its own
# wrap-up
MIN_STEP_SEC = 120
MAX_FIX_ROUNDS = 2

# D4 compat names for the validated boot config.
REASONING_EFFORT: str = _BOOT_CONFIG.reasoning_effort
MODEL_TIMEOUT_S: float = _BOOT_CONFIG.timeout_s
MODEL_MAX_RETRIES: int = _BOOT_CONFIG.max_retries

# The evaluator sets OPENAI_BASE_URL and OPENAI_API_KEY for every model.
# The SDK handles quick retries; recover() handles longer backoffs. Because
# calls are non-streaming, a max-effort response can take over 15 minutes
# before any bytes arrive, so the timeout matches the egress proxy's 30-minute
# idle limit.
try:
    client: openai.AsyncOpenAI | None = openai.AsyncOpenAI(max_retries=5, timeout=1800)
except Exception as exc:  # noqa: BLE001 - import must not fail without credentials
    # No OPENAI_API_KEY / OPENAI_BASE_URL at import time: the shared client
    # is unavailable until the evaluator injects credentials. Callers that
    # actually need a client must use build_async_openai_client(), which
    # raises a clear ModelConfigError instead of failing at import.
    logger.warning("Shared OpenAI client unavailable at import: %s", exc)
    client = None
