# ple-neon-plan-verify — PLE harness (Gemini 4 Neon)

## What this is

An entry for Google's Physical-Engineering's Last Exam (PLE) on Kaggle:
a harness that drives a model through real engineering tasks and writes
project deliverables (calculation packages, design reviews, drawings,
technical memos). Submission target model: **`google-cloud/gemini-4-neon`**.

## Why this base (plan-verify, not agy-gemini or pi-opus)

Upstream `plan-verify` was chosen over the other Gemini-capable samples:

- **Transparent Python loop** (`serve.py` entrypoint; the loop lives in
  the `ple/` package: `config`, `prompts`, `tools`, `agent`, `solve`,
  plus `plan_schema`, `mcp_client`, `workspace`, `artifact_check`,
  `task_books`). Every decision the model makes is visible in the tool
  trace, which is what the Writeup's failure analysis and ablations need.
- **Planner → worker → verifier, three separate roles.** The verifier gets
  a fresh conversation (task + plan + worker summary only) and replies PASS
  or a numbered gap list; the worker gets up to 2 fix rounds. This is the
  mechanism that catches misread drawing callouts, wrong code clauses,
  unit errors, and early stopping.
- **OpenAI-compatible endpoint.** It works with any model in `docs/models.md`,
  so local runs use the free Gemini key (`gemini/gemini-3.5-flash-lite`)
  and the submitted entry uses the sponsored `google-cloud/gemini-4-neon`
  without code changes.
- **Not agy-gemini:** a closed-source CLI binary (Antigravity). It cannot
  take extra tools, cannot record ablations, and only supports Gemini's
  built-in model list.
- **Not pi-opus:** Claude-first, needs Node/TypeScript, and its extension
  would have to be rewritten for Gemini tool semantics.

## Changes from upstream plan-verify

1. `submission.yaml`: `model_api: google-cloud/gemini-4-neon`, `name:
   ple-neon-plan-verify`.
2. Four named tools in `ple/tools.py`, on top of `bash` / `read_file` /
   `write_file`:
   - `calculate` — runs Python code in the task container; every number
     must go through it (never hand arithmetic).
   - `read_drawing` — extracts text/facts from PDF, DXF, IFC, image files.
   - `read_spreadsheet` — dumps xlsx/csv/ods as plain text, sheet by sheet.
   - `lookup_code` — greps all task files for a code clause, table, or term.
   Planner and verifier get the read-only subset (`bash`, `read_file`,
   `read_drawing`, `lookup_code`).
3. Worker prompt: convert every quantity to **SI units first** (original
   value kept beside it); recompute every key number a second time with
   independent code; confirm every deliverable exists, is non-empty, and
   is in the requested format before finishing.
4. Verifier prompt: also checks SI units, recomputation, deliverable
   completeness, and misread callouts/clauses.
5. Early stopping: if the verifier returns the **same gaps twice**, fix
   rounds stop (no progress). A verifier PASS on the first round also
   stops immediately. Token usage is reported per call via
   `session.usage` and lands in the eval `results.json` for the
   score-vs-cost plot.
6. Phase 2 (2026-12-08, see `../ple-phase0/phase2-report.md`): the
   planner answers with a structured JSON `TaskPlan` (validated, one
   repair round, free-text fallback); the task's MCP servers are
   discovered (`initialize` → `tools/list` → `tools/call` over the
   serve protocol's `http`) and offered as `mcp_*` tools; the workspace
   is snapshotted before planning and the worker cannot overwrite the
   task's original inputs unless the plan lists them; after the
   verifier loop an `ArtifactFinalizer` checks every deliverable
   against the plan contract and builds the final message honestly.
   `taskbridge.py` stays byte-identical to the official sample.

## Local dev runs (free Gemini, no billing)

The submitted `submission.yaml` names `google-cloud/gemini-4-neon`, which
can only run behind Google's sponsored proxy in Stage 2 (the free API key
has no Neon quota: 429). Local runs use a staging copy with the model
swapped to a free model. `run-local.sh` does this:

```bash
bash run-local.sh [flash-lite|flash-lite-31] [task-id,...]
# model 1 (default): gemini/gemini-3.5-flash-lite
# model 2 (cross-model check): gemini/gemini-3.1-flash-lite
```

It copies this directory to a staging dir, swaps `model_api`, writes a
throwaway `--env-file` from `~/.gemini_api_key` (never committed), and
runs `eval/run.py --tasks ...`. The judge defaults to the submission's own
model for local runs, so rubric/`checks-judge` grading also uses free
Gemini — no Claude key needed.

## Official checks

```bash
uv run python -m kit check <harness dir>        # full: spec, keys, build, smoke, MCP, cancel, artifacts
uv run python -m kit check --no-smoke <dir>      # skip the smoke task
uv run python -m kit artifacts <harness dir>     # validate artifacts/
```

## Status / blockers (2026-12-07)

- Docker daemon runs (`--iptables=false --bridge=none` workaround; the VM
  blocks bridge creation), but running a test container hit an approval
  gate that timed out — container execution still needs approval.
- The 29 dev tasks live in the gated Hugging Face dataset
  `google/physical-engineerings-last-exam`: file downloads return 401
  without an HF token from an account that accepted the dataset terms.
  T must accept the terms on the dataset page and supply a token before
  the official dev set can run.
- Task books wired in (2026-12-07): the 29 detailed task books T uploaded
  live in `harness/task_books/`; `task_books.py` matches the task's
  instruction text to one book (the protocol carries no task id) and the
  planner alone gets the book, with a guard that its numbers are
  examples, not task inputs. Hidden tasks fall back to the plain planner.
  See `../TASKBOOKS.md`. Tested 29/29 title matches, both languages.
- Until then, the harness is validated with `mock_eval.py` (in `/tmp`),
  a local evaluator speaking the serve protocol, on a synthetic
  lv-cable-sizing task with a known answer. See `../BUILD-REPORT.md`.


## Merged harness (P1 v3, 2026-12-11)

This copy is the merged dev harness: the plan-verify skeleton above plus
the 29 P1 v3 fixed segments (565 segment tests) merged into one `ple/`
tree — one byte-identical copy each of the canonical planner modules
(`ple/planner/`), protocol guards (`ple/protocol/`), requirement mapper
and shared Critic (`ple/quality/`), plus all 29 per-task solvers and
verifiers. `taskbridge.py` is unchanged (official sample);
`serve.py` additionally cross-checks the 16 MiB frame cap between the
protocol guards and the transport at import time. See
`P1-merge-report.md` for the full merge log, test results and `uv lock`
outcome.
