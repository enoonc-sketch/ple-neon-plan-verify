# `ple/solve.py` Staged-Flow Wiring Patch (P2-D2: Solver Registry M5)

> **未提供说明**：由于 `ple-harness-P2-D1-verified.zip` 未能上传，本补丁基于实测接口事实给出精确插入位置与调用代码（`ple/solve.py::_run_staged(session, task, task_plan, ...)`、`item.get("title")` / `item.get("description")` / `item["id"]`、`ple/engineering/ledger.py`、`ple/quality/verifier.py` + `UnifiedCritic`）。合入本地 D1 仓库时，请仅核对 `ledger` 对象变量名与 `new_evidence` 签名，不改动 `taskbridge.py` 或其他 D1/D3/D4 模块。

## 1. 顶部导入新增（`ple/solve.py`）

```python
from ple.solvers.registry import get_default_registry
from ple.solvers.registry_wiring import execute_work_item_with_registry
```

## 2. `_run_staged(session, task, task_plan, ...)` 内部插入位置

在 `_run_staged(...)` 从 `WorkDAG` 取出就绪 `item`（读取 `item["id"]`、`item.get("title")`、`item.get("description")`）后、调用模型 worker **之前** 插入注册表分发逻辑：

```python
# --- [P2-D2 M5 Solver Registry Hook: START] ---
solver_registry = get_default_registry()

def _run_model_worker_for_item(
    work_item: dict[str, Any],
    decision: Any,
    fallback_reason: str | None,
) -> Any:
    """Delegate to the existing staged model-worker call in _run_staged."""
    # [合入时替换/包裹原 _run_staged 中调用模型 worker 处理该 work_item 的代码块]
    return _existing_staged_model_worker(session, task, task_plan, work_item)

outcome = execute_work_item_with_registry(
    item,
    task_plan=task_plan,
    registry=solver_registry,
    structured_inputs=item.get("solver_inputs"),  # 若无结构化输入，自动明确回退模型 worker
    ledger=ledger,                                # 合入时对接本地 _run_staged 的 ledger 实例
    model_worker=_run_model_worker_for_item,
    new_evidence_fn=None,                         # 合入时可传入本地 ledger.new_evidence 包装函数
    evidence_level="E2",                          # 按总体规划证据等级 E1–E4/EX
    log_fn=session_log,                           # 合入时对接本地 session.log 写入器
)

# 强制不免检：无论由确定性求解器还是模型 worker 完成，结果与 evidence_ids
# 一律保留在 ledger/产出集合中，并在 VERIFY 阶段接受 ple/quality/verifier.py + UnifiedCritic 核查。
assert outcome.requires_verification is True
# --- [P2-D2 M5 Solver Registry Hook: END] ---
```

## 3. 合入本地仓库时的核对清单

1. **禁止覆盖 `ple/__init__.py` / `ple/solvers/__init__.py` 原有导出**：若 D1 仓库已有内容，只追加 `ple/solvers/registry.py` 的导出。
2. **核对 `record_solver_evidence(...)` 与本地 `ple/engineering/ledger.py` 签名**：将本地 `new_evidence(...)` 的精确形参通过 `new_evidence_fn` 传入（或直接在 `record_solver_evidence` 内一行适配）。
3. **验证不免检门禁**：确认 `outcome.executed_by == "SOLVER"` 时不会跳过 `VERIFY` 状态（`ple/quality/verifier.py` + `UnifiedCritic` + `RequirementMapper.verify_all`）。
4. **本地全量回归**：合入后运行 `pytest`（目标 ≥917，907 基线 0 回归）、`ruff check`（自有配置 0）与 `mypy`（两套口径 0）。
