# PLE Rev 4.0 P2-D5 执行报告（集成 + Dry-Run + 收口）

- **阶段**：P2-D5（P2 最后一站：集成收口、缺口修复、3 题 dry-run 模拟与 P2 总报告）
- **基线**：`ple-harness-P2-D4-verified`（1025 通过 / 1 跳过，ruff 自有配置 0，mypy 两套口径 0；`taskbridge.py` 字节未动 SHA-256 `2f157660…b31b12a6`；`submission.yaml` 未动 `model_api: google-cloud/gemini-4-neon`）
- **约束遵守**：未复用 D1–D4 对话、未开 P3、未动 `taskbridge.py` 与 `submission.yaml`、未跑真实 eval / 容器 / 模型、未编造未见文件内容、未把 mock 或模拟数当成真实通过或得分。

---

## 一、D5 逐项完成状态与证据路径

| 编号 | D5 任务项 | 状态 | 改动/新增文件（完整增量包路径） | 说明与遗留 |
|---|---|---|---|---|
| 1 | `GuardedSessionWrapper` 接入 `ple/solve.py` live 路径（D4 缺口 G-6） | **DONE** | `ple/solve.py`、`tests/test_d5_live_guards.py` | 入口幂等套壳 `_LiveGuardedSession`（复用已有 `GuardedSessionWrapper` 或外部 `TaskSessionContext`）；P-04（`ExecReplanRequired` 有界 1 轮重规划 `MAX_EXEC_REPLANS=1`，耗尽则标 `dag.mark_failed` / 中止重试）、P-05（`read_file` 全走 `read_file_guarded` 分段重读与 10MB `dd\|base64` 回退，停滞抛 `TruncatedReadError` 不被吞）、P-06（`SessionCancelledError`/`SessionWrapupError` 立即停新请求、FSM 转 `CANCELLED`、取消窗口内 `emit_done`）；`ple/protocol/session.py` 字节未动。11 条 live 测试全过。 |
| 2 | per-item `_discover_mcp` 重发现（D3/D2 缺口 G-1 延续） | **DONE（跨学科受限如实留待 P3）** | `ple/solve.py`、`tests/test_d5_per_item_mcp.py` | `_run_staged` 在每个模型 worker item 执行前，若存在 `session.mcp_servers` 且时间充足，调用 `_discover_mcp(session, work_item=item, plan_discipline=resolved_discipline)`；严格按 `item["discipline"]` → `task_plan.discipline` → `""` 解析，绝不硬猜学科；失败自动降级回任务级 MCP；cancel 异常不吞。6 条测试全过。跨学科 work item 缺少独立学科字段时仍回退计划级学科，已写入 P2 总报告留待 P3。 |
| 3 | 求解器 dataclass 适配器（D2 缺口 G-5） | **DONE（本地核验补完 T24/T29，见核验报告 F-5）** | `ple/solvers/registry.py`、`tests/test_d5_adapters_and_cleanups.py` | **T27**（`calc_qz_kpa` + `SiteSpec` 全字段已核验）：补齐 `_coerce_t27_inputs` 并升级为 `REGISTERED`。**T24**：对话内只补了 `AlternativeConfig.from_dict`，核验按磁盘真实定义补完 `FinancialConfig.from_dict` + `UtilityResult` 适配并真实调用通过，升级为 `REGISTERED`。**T29**：对话内只补了 `DeckSectionProps`，核验按磁盘真实定义补完 `FastenerCandidate`（gauge 键 int 归一化）+ `RoofZoneInput` 适配并真实调用通过，升级为 `REGISTERED`。**T19**（实例方法 `OrthogonalStratifiedMepSolver.solve` 且 `MepProblemSpec` 依赖 5 个未提供子类型）不硬猜，保持 `PARTIAL`。 |
| 4a | D4 缺口 G-3：`empty_ledger` 清理 `register_rows` 重复别名 | **DONE** | `ple/engineering/ledger.py`、`tests/test_p2_d4_model_session_evidence.py`、`tests/test_d5_adapters_and_cleanups.py` | `empty_ledger()` 删除 `"register_rows": register` 别名，JSON 序列化仅保留单一 `"register"`；保留 `_register_rows_union` 以兼容读取历史字典；同步将 `tests/test_p2_d4_model_session_evidence.py` 第 273 行改走 `led["register"]`（保留 `ParameterMap.append` 不动）。 |
| 4b | D4 缺口 G-4：`_RoutedSession.http` 本地校验 | **DONE** | `serve.py`、`tests/test_d5_adapters_and_cleanups.py` | 在发帧前本地校验 `method` 属于 `ALLOWED_HTTP_METHODS`（并规范为大写）且 `body` 字节数不超过 `MAX_HTTP_BYTES`（优先读 `taskbridge.MAX_HTTP_BYTES`，缺省 8 MiB），违规直接抛 `taskbridge.TaskError` 且不发出 WebSocket 帧。 |
| 4c | D1 遗留：FSM crash 路径补 `FAILED` 转移 | **DONE** | `ple/solve.py`、`tests/test_d5_adapters_and_cleanups.py` | 在 `solve()` 顶层捕获未处理的非 `FSMError` 异常，若 `not fsm.is_terminal` 则调用 `fsm.transition(RunState.FAILED, reason=f"unhandled_exception:{type(exc).__name__}")` 并写日志，随后原样重抛；`ple/fsm.py` 字节未动。注：`_on_repair` 不在 `ple/solve.py` 中，未触碰未见文件，留待 P3。 |
| 5 | 3 道不同类型任务端到端 dry-run 模拟 | **DONE（纯模拟，非真分）** | 本文第四节、`docs/P2-report.md` | 完成 T03（电气）、T14（土建）、T19（暖通消防/MEP）全链路 10 步推演。 |
| 6 | P2 总报告 + D5 报告 + `P2-D5` 源码增量 zip | **DONE** | `docs/P2-report.md`、`docs/P2-D5-report.md`、`ple-harness-P2-D5.zip` | 含全部改动文件全量、3 个 D5 新测试文件、更新后的 D4 测试文件及两份报告。 |

---

## 二、完成证明与实测数据

### 1. 测试统计

| 阶段 | 新增测试数 | 说明 |
|---|---:|---|
| P2-D1 | 24 | FSM、PLAN 门、WorkDAG、BudgetManager、IndependentVerifier（已由 D4 基线核验） |
| P2-D2 | 30 | M5 求解器注册表、3 轴分发、T14/T28 接线（已由 D4 基线核验） |
| P2-D3 | 35 | `ple.mcp` catalog / two-stage selector / safety 合同测试（已由 D4 基线核验） |
| P2-D4 | 54 | 模型配置加固、会话生命周期、证据等级、工作区拆分与备份、serve 接线（已由 D4 基线核验） |
| **P2-D5（本段）** | **27** | `test_d5_live_guards.py` (11) + `test_d5_per_item_mcp.py` (6) + `test_d5_adapters_and_cleanups.py` (10) |
| **P2 累计新增** | **170** | 目标 ≥80 项，实际 170 项（无凑数） |

- **沙箱实测结果**：
  - D5 新增 27 项：**27/27 PASSED**。
  - 更新后的 `tests/test_p2_d4_model_session_evidence.py` 台账/会话子集（含改走 `register` 的 `test_register_coverage_and_backup_evidence`）：**13/13 PASSED**（其余 7 项依赖未上传的 `ple/config.py` 与 `docs/local-model.md`，在沙箱中按 `-k` 跳过，主机合入后全量回归）。
  - **D4 基线 1025 通过 / 1 跳过全量回归**：**NOT RUN**（沙箱无完整 357 文件仓库，合入后预期 **1052 通过 / 1 跳过**，须由 Edison 在主机复跑确认 0 回归）。

### 2. 静态检查与依赖

- `ruff check`（本段新增 3 个测试文件 + 改动后的 `ple/solve.py`、`ple/solvers/registry.py`）：**0 错误**；`ple/engineering/ledger.py`、`serve.py`、`tests/test_p2_d4_model_session_evidence.py` 新增/改动行 **0 错误**（完整仓库自有配置 `pyproject.toml` 复跑记 **NOT RUN**，留待主机）。
- `mypy`（`--cache-dir=/dev/null`）：`ple/solvers/registry.py`、`ple/engineering/ledger.py`、`serve.py` 及 3 个 D5 新测试文件 **0 错误**；`ple/solve.py` 全部新增/改动行 **0 错误**（完整 280+ 文件两套口径复跑记 **NOT RUN**，留待主机）。
- `pyproject.toml` / `uv.lock`：本段未增减任何第三方依赖，无需修改 `pyproject.toml` 或重跑 `uv lock`。

### 3. 主机专属验证项（对话沙箱不可执行，如实记 NOT RUN）

| 验证项 | 状态 | 原因 |
|---|---|---|
| 完整仓库回归（预期 ≥1052 通过 / 1 跳过） | **NOT RUN** | 沙箱无完整 D4 仓库，须主机合入 `P2-D5` 增量包后执行 |
| `ruff`（自有配置）+ `mypy`（两套口径）全仓检查 | **NOT RUN** | 同上 |
| `kit check`（`model` / `listen` / `mcp` 阶段） | **NOT RUN** | 需主机 kit、本地模型代理与 MCP 网关 |
| 真实 Docker 容器 / 真实 eval / 真实 MCP 写操作并回读（Rev 4.0 §22 Gate） | **NOT RUN** | 红线禁止在对话内启动容器、调模型或伪造真实 MCP 通过 |

---

## 三、改动文件清单（完整增量包内容）

增量包 `ple-harness-P2-D5.zip` 内全部为**完整全量文件**（非 diff 片段）：

1. `ple/solve.py`（全量：Item 1 live `GuardedSessionWrapper` 接线 + Item 2 per-item `_discover_mcp` + Item 4 D1 FSM crash `FAILED` 转移）
2. `ple/solvers/registry.py`（全量：Item 3 T27 `SiteSpec` 完整适配并升级 `REGISTERED`，T24 `AlternativeConfig.from_dict` 与 T29 `DeckSectionProps` 部分适配；本地核验按磁盘真实定义补完 T24/T29 剩余子类型适配并真实调用通过，两者升级为 `REGISTERED`，见核验报告 F-5；T19 保持 `PARTIAL`）
3. `ple/engineering/ledger.py`（全量：Item 4 G-3 移除 `empty_ledger` 重复 `register_rows` 别名）
4. `serve.py`（全量：Item 4 G-4 `_RoutedSession.http` 本地校验 `ALLOWED_HTTP_METHODS` 与 `MAX_HTTP_BYTES`）
5. `tests/test_p2_d4_model_session_evidence.py`（全量：Item 4 G-3 第 273 行改走 `led["register"]`）
6. `tests/test_d5_live_guards.py`（新增：11 条 P-04/P-05/P-06 live 路径测试）
7. `tests/test_d5_per_item_mcp.py`（新增：6 条 per-item `_discover_mcp` 测试）
8. `tests/test_d5_adapters_and_cleanups.py`（新增：10 条 G-5 适配器 + G-3 + G-4 + D1 FSM crash 测试）
9. `docs/P2-D5-report.md`（本报告）
10. `docs/P2-report.md`（P2 总报告）

> **未改动确认**：`taskbridge.py`、`submission.yaml`、`ple/protocol/session.py`、`ple/fsm.py` 均未改动且不包含在覆盖列表内。

---

## 四、3 道不同类型任务端到端 Dry-Run 模拟（纯模拟，非真实得分）

> **声明**：以下 3 道任务为基于当前 D5 实际代码逻辑的端到端静态/结构化推演，**不启动容器、不调用模型、不跑真实 eval，不产生也不代表任何评测分数**。

### 模拟 1：T03 电气潮流（`electrical` — 电力输送研究）

1. **任务输入**：数据中心中压配电母线与变压器阻抗表（`.xlsx`/`.pdf`），要求完成 IEEE 399 / IEEE 141 潮流计算、母线电压降核查并输出计算书与汇总表。
2. **parser（`parse_instruction`）**：提取动词（compute/verify/export）、对象（power flow, bus voltage, Y-bus）、标准（IEEE 399, IEEE 141）、输入文件清单、期望交付物格式及学科提示 `discipline_hint="electrical"`。
3. **requirements（`compile_requirements_and_coverage`）**：构建 `RequirementMapper`，在 PLAN 前把缺失的标准版次或基准电压注入 `unresolved_questions`；模型返回结构化 `TaskPlan` 后运行 Rev 4.0 §8.2 门禁，确认 `missing_mandatory_requirement_count == 0` 放行进入 `EXECUTE`。
4. **DAG（`WorkDAG` + §8.3 优先级公式）**：建图 `W1(提取电气参数建台账) -> W2(Newton-Raphson 潮流计算) -> W3(电压降/热稳核查与交付物生成)`；无环检测通过；`prioritize_ready_queue` 按 `(0.40*C + 0.25*U + 0.20*R + 0.15*P) / max(T, 0.25)` 排序，`W1` 先出队。
5. **budget（`BudgetManager`）**：按 `0.10 / 0.65 / 0.17 / 0.08` 切分，FINALIZE 封顶 `300 s`；同时 `_wrap_live_session` 挂接 `GuardedSessionWrapper` + `TaskSessionContext`（保护 P-04/P-05/P-06）。
6. **registry 求解器分发**：`W2` 命中 `electrical.power_flow.t03`（`status="PARTIAL"`，score ≥ 3.5，信号 `discipline:electrical` + `task_type:power_flow` + `action:newton-raphson` + `standard:IEEE 399`）。因 T03 仍为 `PARTIAL` 且精确参数签名未在注册表适配，若 `work_item` 无匹配结构化 `solver_inputs` 或调用报参错，按显式回退策略记录日志并回退至模型 worker，由 worker 编写独立计算脚本写入 `engineering_ledger.json`（带 E1/E2 证据 ID）。
7. **MCP 工具使用**：任务级 `_discover_mcp(session)` 初始化目录；`W1`/`W2` 进入模型 worker 前触发 D5 per-item `_discover_mcp(session, work_item=item, plan_discipline="electrical")`，经两阶段检索（Stage 1 粗筛 + Stage 2 BM25 top N=8）选出只读表/文档工具（R0，如 `mcp_excel_read_sheet`、`mcp_doc_search`）及写表工具（R1，写后强制回读校验）；若读取大表触发截断则走 P-05 分段重读。
8. **verifier / UnifiedCritic 判定**：`EXECUTE -> VERIFY`，运行 `_replay_calculations` 独立重放潮流脚本，随后 `_run_independent_verification` 调 `IndependentVerifier` + `UnifiedCritic`（含 `RequirementMapper.verify_all`、台账 E1–E4/EX 证据核验、`finalize_gate`），逐条输出 `PASS/FAIL/NOT_VERIFIABLE` 与证据定位；若有 `FAIL` 最多进 2 轮有界修复。
9. **交付物**：`ArtifactFinalizer.check_all()` 核验计算书与汇总表存在性、格式与必选章节，诚实构造终稿（未通过项绝不谎报完成）。
10. **done**：`AgentFSM` 经 `VERIFY -> FINALIZE -> DONE` 正常收尾，返回终稿摘要。*（模拟结果：链路闭环，真实得分 NOT RUN）*

---

### 模拟 2：T14 土建沉降（`civil_geotech` — 黏土浅基础固结沉降）

1. **任务输入**：岩土勘察土层参数与独立基础尺寸表（`FootingSpec` + 多层 `SoilLayer`），要求按 ASTM D2435 / Eurocode 7 计算分层固结沉降并输出核查报告。
2. **parser（`parse_instruction`）**：提取对象（footing, clay settlement, consolidation）、标准（ASTM D2435, Eurocode 7）、学科提示 `discipline_hint="civil_geotech"`。
3. **requirements（`compile_requirements_and_coverage`）**：生成必选需求列表（土层参数溯源、分层沉降值、总沉降与容许值对比）；结构化 `TaskPlan` 映射覆盖率 100%，§8.2 门禁放行。
4. **DAG（`WorkDAG` + §8.3 优先级公式）**：`W1(提取地质参数与 E1 证据) -> W2(调用 T14 沉降求解器) -> W3(生成沉降核查报告)`；拓扑有序、无环。
5. **budget（`BudgetManager`）**：标准 4 段切分 + FINALIZE ≤ 300 s；`GuardedSessionWrapper` 全程守护 `read_file`/`exec`/`write_file`。
6. **registry 求解器分发**：`W2` 命中 `civil_geotech.settlement.t14`（**`status="REGISTERED"`**，匹配信号 `discipline:civil_geotech` + `task_type:footing_settlement` + `action:settlement`）。`registry.invoke` 自动执行 `_coerce_t14_inputs` 将 JSON `cfg` 转为 `SettlementConfig(footing=FootingSpec(...), layers=(SoilLayer(...), ...))`，确定性调用 `solve_footing_settlement(cfg, dz_m=0.25) -> SettlementResult`；结果通过 `_solver_ledger_records` 以 `status="draft"` 与 `ev_solver_t14_w2_<digest12>` 写入容器台账并保留 harness 侧副本（**不免检**，仍须过 VERIFY）。
7. **MCP 工具使用**：若任务无 MCP 服务器（典型纯文件土建计算题），`session.mcp_servers` 为空，任务级与 per-item `_discover_mcp` 均干净跳过（0 开销）；若有表格/文档 MCP，则按 `plan_discipline="civil_geotech"` 精筛 top N=8 只读/写入工具并做 R1 写后回读。
8. **verifier / UnifiedCritic 判定**：从容器读取台账并执行 `_merge_solver_records_into_local_ledger` 兜底；`solver-t14-*` 跳过成对仲裁（避免与无关量误报冲突），但完整接受 `IndependentVerifier` + `UnifiedCritic` + `finalize_gate` 审查，确认沉降值有限（无 `E_NAN`）、有 E1/E2 证据链、无未披露假设。
9. **交付物**：`_generate_deliverables` 或 `W3` 生成核查报告，`ArtifactFinalizer` 回读文件并按合同生成诚实终稿。
10. **done**：`AgentFSM` 经 `RECEIVED -> DISCOVER -> PLAN -> EXECUTE -> VERIFY -> FINALIZE -> DONE` 收尾。*（模拟结果：确定性求解器闭环，真实得分 NOT RUN）*

---

### 模拟 3：T19 暖通消防 / MEP（`mep` — 数据中心机房正交分层管线路由）

1. **任务输入**：数据中心机房建筑净高、主梁底标高、CRAH 冷冻水接口、机柜排位、障碍物与喷淋头清单，要求按 ASHRAE / TIA-942 / NFPA 75 生成零碰撞正交分层 MEP 路由方案（`solution.py` 及核查清单）。
2. **parser（`parse_instruction`）**：提取对象（data hall, CRAH, rack rows, sprinklers, MEP routing）、标准（ASHRAE, TIA-942, NFPA 75）、约束（300 mm 强弱电最小间距、净高与零碰撞）、学科提示 `discipline_hint="mep"`。
3. **requirements（`compile_requirements_and_coverage`）**：拆解必选需求（6 排机柜覆盖、21 台 CRAH 连通、零碰撞、标高净空、强弱电间距）；缺少明确约束时写入 `unresolved_questions`，§8.2 门禁核对计划覆盖率后放行。
4. **DAG（`WorkDAG` + §8.3 优先级公式）**：`W1(解析机房几何与约束入台账) -> W2(正交分层路由求解) -> W3(碰撞/覆盖率核查与 solution.py 生成)`；若某步执行中遇到长命令超时（exit_code=124），P-04 触发有界 1 轮重规划，重规划仍失败则 `dag.mark_failed` 阻断下游 `W3` 避免在坏输入上继续计算。
5. **budget（`BudgetManager`）**：长任务按 6 h（或会话 `time_left`）切分，FINALIZE 封顶 300 s；若中途收到 cancel，P-06 立即中止后续 work item、FSM 转 `CANCELLED` 并在取消窗口内发简明 `done`。
6. **registry 求解器分发**：`W2` 命中 `mep.routing.t19`（`status="PARTIAL"`，`OrthogonalStratifiedMepSolver.solve`）。因入口为实例方法且 `MepProblemSpec` 的 5 个嵌套子类型尚未适配，注册表不硬猜，记录 `PARTIAL` 回退原因并显式转交模型 worker，由 worker 结合既有 `ple.engineering.mep.mep_routing` 模块生成脚本与台账记录。
7. **MCP 工具使用**：若任务暴露 CAD/文档/表格 MCP 服务器，`W2` 触发 D5 per-item `_discover_mcp(session, work_item=W2, plan_discipline="mep")`（优先 `W2["discipline"]`，无则回退 `task_plan.discipline="mep"`），精筛 top N=8 工具；R0 只读工具查图元/表格，R1 写工具执行前记录 `_harness/backup/` 备份（E2 证据）且写后强制回读验证。
8. **verifier / UnifiedCritic 判定**：重放路由校验脚本，运行 `IndependentVerifier` + `UnifiedCritic`，独立核查机柜覆盖率、CRAH 连通性、碰撞数与台账证据（绝不轻信 worker 自评“已完成”）；发现 `ERR_CLASH` 或漏接则触发 `VERIFY -> REPAIR`（最多 `MAX_FIX_ROUNDS=2` 轮）。
9. **交付物**：`ArtifactFinalizer` 核验 `solution.py` 及报告文件存在性与语法/结构，诚实披露任何未解碰撞或覆盖缺口。
10. **done**：`AgentFSM` 转入 `FINALIZE -> DONE` 输出终稿。*（模拟结果：含 P-04/P-06 门禁与 PARTIAL 显式回退闭环；T19 路由长度优化不在 P2 范围，真实得分 NOT RUN）*
