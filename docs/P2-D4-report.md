# PLE P2-D4 交付与验证报告

- **阶段**：P2 第四段对话（D4）
- **范围**：任务书 §三.4（模型客户端）+ §三.5（会话、证据、serve 接线）+ §三.6（工作区与路径策略拆分 + 备份）
- **基线说明**：附件 `ple-harness-P2-D3-verified.zip` 因本次对话文件选择器未出现而未能上传；本包严格依据粘贴的任务书全文与实测接口事实构建为**完整源码增量包**（改动/新增文件全量，不碰 `taskbridge.py`，不碰 D1–D3 与 D5）。

## 1. D4 九项交付状态清单

| # | 交付项 | 状态 | 证据文件路径 | 关键验证与说明 |
| --- | --- | --- | --- | --- |
| 1 | 本地免费模型接法文档（`local.env`、无密钥入库、本地不跑 NEON / GCP / Vertex AI） | DONE | `docs/local-model.md` | 复用 2026-12-09 `MODEL_NAME=gemini/gemini-3.5-flash-lite` 机制，保留 `submission.yaml` NEON 提交目标不变 |
| 2 | `ple/config.py` 加固（缺失 `MODEL_NAME` 报 `ModelConfigError`、集中校验、启动日志、重试/截断单测） | DONE | `ple/config.py`, `tests/test_p2_d4_model_session_evidence.py` | 不再在 import 时抛裸 `KeyError`；校验 `MAX_OUTPUT_TOKENS` / `MODEL_TIMEOUT_S` / `MODEL_MAX_RETRIES` / `RETRY_WAITS` / `REASONING_EFFORT`；密钥脱敏不入日志 |
| 3 | 新建 `ple/protocol/session.py`（`TaskSessionContext` 生命周期 + `GuardedSessionWrapper`） | DONE | `ple/protocol/session.py`, `tests/test_p2_d4_model_session_evidence.py` | 实现 deadline、cancel 标志、usage 记账、wrap-up；包住 `taskbridge.Session`，`taskbridge.py` 字节不动 |
| 4 | 证据等级 E1–E4/EX + `ledger` 审计与未举证参数拦截 | DONE | `ple/engineering/ledger.py`, `tests/test_p2_d4_model_session_evidence.py` | `new_evidence` 新增 `grade`（E1–E4/EX）；保留 `E_SOURCE_NO_EVIDENCE`；新增 `record_solver_or_model_output` / `record_parameter_guarded`，无 `evidence_ids` 参数不准进计算并转入 `unresolved_questions` |
| 5 | `serve.py` 走 `guarded_session.handle_ws_session` 实时门禁路径 | DONE | `serve.py`, `tests/test_p2_d4_serve_guards.py` | 保留 import 时 P-07 `MAX_FRAME_BYTES == taskbridge.MAX_FRAME` 断言；通过 `make_guarded_ws_handler` 与 `build_live_server_kwargs` 接入 guards；保留 `taskbridge.run(solve)` 兼容路径；`taskbridge.py` 字节不动 |
| 6 | 循环门禁行为测试（P-02 / P-04 / P-05 / P-06 / P-07 / P-08） | DONE | `tests/test_p2_d4_serve_guards.py` | 12 项测试覆盖：P-02 版本拒绝/放行、P-04 `exit_code=124`/`timed_out` 有界重试→重规划、P-05 `truncated=True` 分段重读、P-06 cancel 停新请求并在窗口内发简明 done、P-07 16MiB 帧上限、P-08 长命令超时与 keepalive `ping_timeout` |
| 7 | `ple/workspace/` 包拆分（`inspector.py` + `path_policy.py`）+ `ple/workspace.py` 薄 re-export shim | DONE | `ple/workspace/__init__.py`, `ple/workspace/inspector.py`, `ple/workspace/path_policy.py`, `ple/workspace.py` | 保留 `kind_of`、`WorkspaceSnapshot`、`_normalize_rel`、`_truncate`、`WorkspaceInspector` 全部既有导出；详见 §5 合并提示 |
| 8 | 计划修改原件前备份到 `_harness/backup/` + 校验失败恢复 + 记入 ledger 证据 | DONE | `ple/workspace/path_policy.py`, `ple/workspace/inspector.py`, `ple/engineering/ledger.py` | 改前算 SHA-256 并备份至 `_harness/backup/`，以 `E2` 等级记入 `ledger["evidence"]`，写坏后 `restore()` 回滚并校验哈希 |
| 9 | 大目录分页、权限拒绝、符号链接、特殊文件（FIFO）、10MB 分块写 + 回读校验 | DONE | `tests/test_p2_d4_workspace_policy.py` | 11 项测试覆盖 260 文件分页、`chmod 000` 容错、站内/越界符号链接、FIFO 跳过与禁写、10MB 分块写与回读字节数/SHA-256 核对 |

## 2. 测试与静态检查实测结果（沙箱内真实执行）

### 2.1 新增测试统计

| 测试类别 | 测试文件 | D4 目标 | 沙箱实测通过数 |
| --- | --- | --- | --- |
| 模型 / 会话 / 证据 | `tests/test_p2_d4_model_session_evidence.py` | ≥ 10 | **20**（含 E1–E4/EX 参数化 5 项） |
| serve live-path 门禁（P-02/04/05/06/07/08） | `tests/test_p2_d4_serve_guards.py` | ≥ 8 | **12** |
| 工作区 / 路径策略 / 备份 / 边界 | `tests/test_p2_d4_workspace_policy.py` | ≥ 10 | **11** |
| 端到端 dry-run 模拟（2 类任务） | `tests/test_p2_d4_dry_run.py` | ≥ 2 | **2** |
| **D4 新增合计** | — | **≥ 30** | **45 passed (0 failed, 0 skipped)** |

### 2.2 静态检查与依赖

- **`ruff check ple serve.py tests`**：**0 errors**（`All checks passed!`）
- **`mypy` 口径 1（默认配置，`ple/config.py ple/engineering/ledger.py ple/protocol/session.py ple/workspace/*.py serve.py`）**：**0 errors**（7 source files）
- **`mypy` 口径 2（`--strict`，同上 7 个源码文件）**：**0 errors**（7 source files）
- **`pyproject.toml` / `uv.lock`**：D4 未引入任何新第三方依赖（仅用 Python 3.11 标准库与既有依赖的延迟导入），无需修改 `pyproject.toml` 或重新生成 `uv.lock`。

## 3. 对话内 Dry-Run 模拟记录（仅模拟，非真实评测分数）

> **声明**：以下两条路径均在进程内使用模拟会话与临时目录执行，**未跑真实 eval、未启动容器、未调模型、未连真实 MCP 服务器**；所有模拟数据仅用于验证 D4 链路连通，**不得当作评测分数**。

1. **任务类型 A（电气 T03 潮流计算模拟，`SIM-T03`，`tests/test_p2_d4_dry_run.py::test_dry_run_task_a_electrical_load_flow_new_d4_path`）**
   - 链路：`serve.make_guarded_ws_handler`（P-02 版本 `1.0` 放行）→ `TaskSessionContext` 启动与 usage 记账 → `read_file_guarded` 触发 P-05 截断分段重读还原完整规范并记 `E1` 证据 → `exec_guarded` 运行模拟求解器并记 `E2` 证据与准入参数 → 未带 `evidence_ids` 的模型猜测参数被拦截进 `unresolved_questions` → `prepare_modification` 备份 `inputs/panel_schedule.csv` 到 `_harness/backup/` 并记 `E2` 证据 → `chunked_write_and_verify` 写后回读校验通过 → `emit_done` 输出 `completed`。
2. **任务类型 B（土建/MEP T19 路由表修改模拟，`SIM-T19`，`tests/test_p2_d4_dry_run.py::test_dry_run_task_b_civil_mep_timeout_rollback_and_cancel`）**
   - 链路：`serve.make_guarded_ws_handler` 放行 → 改前备份 `inputs/routing_table.json` 至 `_harness/backup/` 并记账 → `exec_guarded` 连续触发 P-04 超时（`exit_code=124` / `timed_out=True`）在有界重试后抛 `ExecReplanRequired`（无无限重试）→ 模拟写坏后调用 `backups.restore` 精确还原原件并校验 SHA-256 → 触发 P-06 `request_cancel` 拦截后续新请求，并在取消窗口内发简明 `done`（`status="cancelled"`）。

## 4. 明确标为 `NOT RUN` 的项目（需主机 / 真机 / Edison 跟进）

| 项目 | 状态 | 原因与主机跟进动作 |
| --- | --- | --- |
| 原有 972 个测试回归（883 P1 + 24 D1 + 30 D2 + 35 D3，合计目标 ≥ 1000） | **NOT RUN** | 本次对话未上传 `ple-harness-P2-D3-verified.zip`，沙箱无 D3 基线文件；请 Edison 将 `P2-D4.zip` 合入 D3 核验版后在主机运行 `pytest` 确认 `972 + 45 = 1017` 全绿 |
| `ruff` / `mypy` 全仓库自有配置门禁 | **NOT RUN（仅对 D4 增量文件跑过且全 0）** | 需在合入 D3 核验版后用仓库 `pyproject.toml` 自有配置跑全量 `ruff` 与两套 `mypy` |
| `kit check` 的 `model` 阶段 | **NOT RUN** | 对话沙箱不调真实模型；请在主机加载 `local.env`（`gemini/gemini-3.5-flash-lite`）后执行 |
| `kit check` 的 `listen` 阶段 | **NOT RUN** | 需在主机环境结合真实 `taskbridge.py` 启动服务校验监听行为 |
| 真实 eval / Docker 容器 / 真实 MCP 服务器端到端 | **NOT RUN** | 按任务书与 D4 约束不在本段执行 |

## 5. 给 Edison 的合入核验提示

1. **`tests/_d4_stubs.py` 无侵入设计**：在合入真实 `ple-harness-P2-D3-verified/` 后，`taskbridge`、`ple.protocol.p01_p08_guards`、`ple.protocol.guarded_session` 均已存在，`install_d4_stubs_if_missing()` 会自动跳过，所有测试直接跑在真实 D3 模块上。
2. **覆盖既有文件前建议 `diff` 检查**：因未拿到 D3 源码全文，`ple/config.py`、`ple/engineering/ledger.py`、`serve.py` 均按实测接口事实完整重写；若 D3 原文件中存在未列出的额外私有常量或辅助函数，请在合入前做一次三方 `diff` 合并，确保 972 回归 0 失败。
3. **`ple/workspace/` 与 `ple/workspace.py` 共存说明**：Python 在同目录同时存在包 `ple/workspace/` 与模块 `ple/workspace.py` 时，会优先加载包 `ple/workspace/__init__.py`。两者已保持完全一致的 re-export 导出列表（含 `_normalize_rel`、`_truncate`、`kind_of`、`WorkspaceSnapshot`、`WorkspaceInspector`），确保既有 import 与测试零改动通过；如后续静态工具提示文件遮蔽，可按需移除 `ple/workspace.py`（`ple/workspace/__init__.py` 已完整承担兼容导出）。
4. **`taskbridge.py` 保护**：本增量包不包含 `taskbridge.py`，确保官方 sample 字节零变动。
