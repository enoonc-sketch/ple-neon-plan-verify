"""The tool-calling agent loop with retry and context management.

Unchanged from the flat ``serve.py`` (Phase 1), except ``agent`` takes
an optional ``mcp`` dispatcher that is passed through to ``run_tool``
(WP2-2); without it the loop behaves exactly as before.
"""

import asyncio
import os

import openai

from . import tools as _tools
from .config import (
    CACHE_MARK,
    CONTEXT_FULL,
    CUT_KEEP,
    EFFORT,
    MAX_NUDGES,
    MAX_OUTPUT_TOKENS,
    MODEL,
    RETRY_WAITS,
    WRAP_UP,
    WRAP_UP_SEC,
    client,
)


def marked(messages):
  """Returns the messages a model call sends.

  For Claude, this is a copy whose system prompt and newest message carry
  `cache_control`. The stored conversation stays as it is, so each turn marks
  its own newest message.

  Args:
    messages: The conversation so far, in OpenAI chat format.

  Returns:
    `messages` itself for other models, or the marked copy for Claude.
  """
  if not CACHE_MARK:
    return messages
  out = list(messages)
  for i in {0, len(out) - 1}:
    m, content = out[i], out[i].get("content")
    if isinstance(content, str) and content:
      out[i] = {
          **m,
          "content": [{
              "type": "text",
              "text": content,
              "cache_control": {"type": "ephemeral"},
          }],
      }
    else:
      out[i] = {**m, "cache_control": {"type": "ephemeral"}}
  return out


class QuotaExhausted(RuntimeError):
  """Both keys rate/quota-limited: stop batch, defer to quota reset."""


_429_STREAK = [0]
_429_WAIT_TOTAL = [0.0]
# Fast-stop budget for 429s: per-minute limits clear in <~60s and key
# rotation usually clears sooner; daily-quota exhaustion never clears
# within a run, so cap total 429 sleep instead of the 1665s ladder
# (T12/T15/T03 burned ~39/52/29 min each on 2026-12-17).
_429_MAX_STREAK = 4        # consecutive 429s across both keys
_429_MAX_WAIT_S = 120.0    # cumulative 429 sleep per streak
_DAILY_QUOTA_MARKERS = ("perday", "per day", "daily", "GenerateRequestsPerDay")


def _is_daily_quota(exc):
  text = str(exc)
  return any(m.lower() in text.lower() for m in _DAILY_QUOTA_MARKERS)


_KEY_IDX = [0]
def _rotate_key(session=None):
  """Rotate OPENAI_API_KEY <-> GEMINI_API_KEY_2 on 429/5xx (2026-12-17).

  Two free keys are attached as Kaggle secrets; the runner exports both.
  A 429 on one key (quota) or a 503 spike often clears on the other.
  Never prints key values."""
  keys = [os.environ.get("OPENAI_API_KEY"), os.environ.get("GEMINI_API_KEY_2")]
  keys = [k for k in keys if k]
  if len(keys) < 2 or client is None:
    return False
  _KEY_IDX[0] = (_KEY_IDX[0] + 1) % len(keys)
  try:
    client.api_key = keys[_KEY_IDX[0]]
  except Exception:
    return False
  print(f"[harness] rotated api key -> slot {_KEY_IDX[0]}", flush=True)
  return True


async def recover(session, messages, exc, waits, until):
  """Handles a failed model call and returns whether to retry.

  On a 400 context-overflow error, shortens the oldest tool results. On a rate
  limit, server error, or connection drop, sleeps for the next interval in
  `RETRY_WAITS` (capped at the step's wrap-up deadline). Errors are logged
  rather than added to the conversation.

  Args:
    session: Active `taskbridge.Session` for the task.
    messages: The conversation, shortened in place when the context is full.
    exc: The `openai.APIError` the call raised.
    waits: Iterator over the remaining intervals in `RETRY_WAITS`.
    until: Seconds before the time limit at which the step wraps up.

  Returns:
    `True` to retry the call, `False` to re-raise.
  """
  status = getattr(exc, "status_code", None)  # None: no HTTP answer
  if status == 429:
    _429_STREAK[0] += 1
    if _is_daily_quota(exc):
      raise QuotaExhausted(
          f"daily quota exhausted (429): {str(exc)[:200]}") from exc
    if _429_STREAK[0] >= _429_MAX_STREAK:
      raise QuotaExhausted(
          f"429 on both keys x{_429_STREAK[0]}; quota likely exhausted, "
          f"deferring to reset: {str(exc)[:200]}") from exc
  if status in (429, 500, 502, 503, 504):
    _rotate_key(session)  # fire-and-forget sync helper; logs via print
  if status == 400 and CONTEXT_FULL.search(str(exc)):
    return await shorten(session, messages)
  wait = next(waits, None)
  if wait is None or not (
      status is None or status in (408, 409, 429) or status >= 500
  ):
    return False
  if status == 429:
    wait = min(wait, 30.0)  # short probe; long ladder only wastes hours
    if _429_WAIT_TOTAL[0] + wait > _429_MAX_WAIT_S:
      raise QuotaExhausted(
          f"429 wait budget {_429_MAX_WAIT_S:.0f}s exhausted; deferring "
          f"to quota reset: {str(exc)[:200]}") from exc
    _429_WAIT_TOTAL[0] += wait
  left = session.time_left()
  if left is not None and left > until:
    wait = min(wait, left - until)
  await session.log(
      f"model call failed ({str(exc)[:200]}); again in {wait:.0f} s"
  )
  await asyncio.sleep(wait)
  return True


async def shorten(session, messages):
  """Truncates the older half of long tool results to `CUT_KEEP` characters.

  Repeated calls truncate progressively newer results. Claude's thinking blocks
  are kept intact because each block's signature is self-contained and Claude
  rejects tool loops if the latest assistant turn loses its thinking block.

  Args:
    session: Active `taskbridge.Session` for the task.
    messages: The conversation, modified in place.

  Returns:
    Whether any tool result was truncated.
  """
  # P3-D6: only truncate str tool results; skip multimodal list content.
  long = [
      n
      for n, m in enumerate(messages)
      if m["role"] == "tool"
      and isinstance(m.get("content"), str)
      and len(m["content"]) > 2 * CUT_KEEP
  ]
  if not long:
    return False
  cut = long[: max(1, len(long) // 2)]
  for n in cut:
    messages[n]["content"] = (
        messages[n]["content"][:CUT_KEEP]
        + "\n[... cut to save context; run the tool again if needed]"
    )
  await session.log(f"context full: cut {len(cut)} old tool results")
  return True


def conversation(system, session, prompt):
  """Creates the initial `[system, user]` message list for a role.

  Args:
    system: System prompt template containing `{workdir}`.
    session: Active `taskbridge.Session` providing `workdir`.
    prompt: Initial user message content.

  Returns:
    A two-element list of OpenAI chat message dictionaries.
  """
  return [
      {"role": "system", "content": system.format(workdir=session.workdir)},
      {"role": "user", "content": prompt},
  ]


async def agent(session, messages, tools, until, final=False, mcp=None,
                guard=None):
  """Runs the tool-calling loop on `messages` until the model answers.

  Prompts the model to wrap up immediately once fewer than `until` seconds
  remain on the task clock. When `final` is `True`, updates
  `session.final_message` with each non-empty response.

  Args:
    session: Active `taskbridge.Session` for the task.
    messages: Mutable conversation history list.
    tools: List of OpenAI tool definitions available to this role.
    until: Remaining task time threshold (in seconds) at which this step wraps
      up.
    final: Whether to record responses in `session.final_message`.
    mcp: Optional MCP dispatcher passed through to `run_tool`.
    guard: Optional write guard passed through to `run_tool`.

  Returns:
    The final text response produced by this agent step.
  """
  # head: the start of an answer cut off at the output limit
  nudges, head, waits = 0, "", iter(RETRY_WAITS)
  while True:
    left = session.time_left()  # None when the task has no time limit
    wrap_up = left is not None and left < until
    if wrap_up and messages[-1:] != [WRAP_UP]:  # asked once, also on a retry
      messages.append(dict(WRAP_UP))
    # A call still running when the wrap-up starts is stopped. The wrap-up call
    # itself gets at most WRAP_UP_SEC and stops at the time limit; if it takes
    # longer, the step returns head, its answer so far.
    if left is None:
      timeout = None
    elif wrap_up:
      timeout = min(WRAP_UP_SEC, left)
    else:
      timeout = left - until
    try:
      reply = await asyncio.wait_for(
          client.chat.completions.create(
              model=MODEL,
              messages=marked(messages),
              tools=tools,
              tool_choice="none" if wrap_up else "auto",
              reasoning_effort=EFFORT,
              max_completion_tokens=MAX_OUTPUT_TOKENS,
          ),
          timeout,
      )
    except TimeoutError:
      if wrap_up:
        return head
      continue
    except openai.APIError as exc:
      if await recover(session, messages, exc, waits, until):
        continue
      raise
    waits = iter(RETRY_WAITS)
    _429_STREAK[0] = 0
    _429_WAIT_TOTAL[0] = 0.0
    if reply.usage:
      details = getattr(reply.usage, "prompt_tokens_details", None)
      await session.usage(
          MODEL,
          reply.usage.prompt_tokens,
          reply.usage.completion_tokens,
          getattr(details, "cached_tokens", 0) or 0,
      )
    message, cut = (
        reply.choices[0].message,
        reply.choices[0].finish_reason == "length",
    )
    text = head + (message.content or "")
    if final and text:
      session.final_message = text
    # sent back as returned: Gemini refuses a tool call without its thought
    # signature
    turn = message.model_dump(exclude_none=True)
    if wrap_up or not message.tool_calls or cut:
      had_tool_calls = bool(message.tool_calls)
      turn.pop("tool_calls", None)  # calls made at wrap-up or cut off are not run
      if message.content:
        # a fix round, or the request to go on after a cut-off reply, continues
        # from this answer
        messages.append(turn)
      if wrap_up or (message.content and not cut) or nudges == MAX_NUDGES:
        return text
      nudges, head = nudges + 1, text
      if cut and had_tool_calls:
        await session.log(
            "tool call truncated (finish_reason=length); skipped execution"
        )
        nudge = (
            "Your tool call was truncated at the output token limit and was"
            " NOT executed. Do not resend the entire payload in one call;"
            " split large writes into chunks of ~8000 characters or less, one"
            " chunk per tool call."
        )
      elif cut:
        nudge = "Your reply was cut off; continue where it stopped."
      else:
        nudge = "Continue, and finish with your answer."
      messages.append({"role": "user", "content": nudge})
      continue
    nudges, head = 0, ""
    messages.append(turn)
    for call in turn["tool_calls"]:
      await session.log(
          f"{call['function']['name']} {call['function']['arguments'][:200]}"
      )
      content = await _tools.run_tool(
          session, call["function"], mcp=mcp, guard=guard
      )
      # Gemini OpenAI-compat endpoint rejects image_url parts inside a
      # tool-role message (400 Invalid content part type: image_url,
      # T21 2026-12-17). Tool message carries text only; image parts
      # follow in a user message, where image_url data URLs are valid.
      if isinstance(content, list):
        text_parts = [pt.get("text", "") for pt in content
                      if isinstance(pt, dict) and pt.get("type") == "text"]
        img_parts = [pt for pt in content
                     if isinstance(pt, dict) and pt.get("type") != "text"]
        messages.append({
            "role": "tool", "tool_call_id": call["id"],
            "content": "\n".join(text_parts) or "(image attached next)",
        })
        if img_parts:
          messages.append({
              "role": "user",
              "content": [{"type": "text",
                           "text": "Image from the tool result above:"},
                          *img_parts],
          })
      else:
        messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": content}
        )
    if left is not None:
      time_hint = (
          f"\n[{int((session.time_left() - until) // 60)} minutes left for this"
          " step]"
      )
      # P3-D6: append a text part when tool content is a multimodal list.
      if isinstance(messages[-1]["content"], list):
        messages[-1]["content"].append({"type": "text", "text": time_hint})
      else:
        messages[-1]["content"] += time_hint
