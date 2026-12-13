"""PLE agent harness (plan-verify, three roles per task).

The package is split by responsibility (Rev 3.0 section 5.1):

- ``config``: model, client, and tuning constants.
- ``prompts``: the planner / worker / verifier system prompts.
- ``tools``: the model tool definitions and the local tool dispatcher.
- ``agent``: the tool-calling loop with retry and context management.
- ``solve``: the planner -> worker -> verifier orchestration.
- ``task_books``: per-task execution manuals (method only, never inputs).
- ``plan_schema`` (WP2-1): structured TaskPlan / DeliverableContract.
- ``mcp_client`` (WP2-2): MCP Streamable HTTP client over the serve protocol.
- ``workspace`` (WP2-3): structured workspace inspection.
- ``engineering`` (M-07): the structured engineering ledger and the
  dimensional unit registry (``ledger``, ``units``).
- ``quality`` (M-08): the P1 unified critic (``critic``) plus the Rev 3.0
  five-check critic (``critic_legacy``), multi-path arbitration,
  risk register / failure grading, and the artifact final check
  (``arbitration``, ``risk``, ``artifact_check``).
- ``planner`` (P1 WP-02): canonical instruction parser, work DAG, budget.
- ``protocol`` (P1 WP-01): shared WebSocket guards P-01 to P-08.
- ``artifact_check`` (WP2-5): thin re-export shim for
  ``quality.artifact_check``; import from ``ple.quality`` for new code.

``taskbridge.py`` stays at the harness root, byte-identical to the official
sample: it is the serve-protocol implementation, not harness logic.

Merged 2026-12-11 (P1 v3 PASS): base plan-verify skeleton + 29 P1 v3 fixed
segments. Canonical planner/protocol/quality modules are byte-identical
single copies; per-task solvers/verifiers live under ``ple/solvers/``,
``ple/engineering/``, ``ple/quality/``, ``ple/tasks/`` and ``ple/verifiers/``.
``serve.py`` at the harness root is only the entrypoint.
"""
