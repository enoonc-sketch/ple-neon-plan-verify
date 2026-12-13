# PLE Rev 4.0 P2 阶段总报告（D1–D5 收口）

- **项目**：Kaggle Physical-Engineering's Last Exam（PLE），提交模型 `google-cloud/gemini-4-neon`（`submission.yaml` 未动）
- **阶段范围**：P2（在 P1 合后 883 测试基线上，将 7 件细分核心大脑接通求解器注册表 M5、MCP 两阶段检索与安全分级、模型客户端加固、会话/证据/serve 协议门禁及工作区拆分备份）
- **红线核验**：
  - `taskbridge.py` 字节未动（D4 核验基线 SHA-256 `2f157660…b31b12a6`）
  - `submission.yaml` 未动（`model_api: google-cloud/gemini-4-neon`）
  - 未跑真实 eval、未启动容器、未调真实模型、未建 GCP 项目/开通计费/启用 Vertex AI、未碰官方基线与数据集
  - 未把 mock 测试或对话 dry-run 模拟数报作真实 MCP 通过或真实得分

---

## 一、P2 两档 Gate 状态（如实记录）

| Gate 档位 | 定义 | 当前状态 | 证据与说明 |
|---|---|---|---|
| **实现级 Gate** | 7 件大脑接入 `solve.py` live 路径 + M5 求解器注册表 + MCP 三件与 per-item 重发现 + live 协议门禁（P-04/P-05/P-06）+ 新增测试 ≥80 + 3 类任务 dry-run | **PASS（待主机合入 D5 后复跑全量回归确认）** | P2 累计新增测试 **170 项**（D1 24 + D2 30 + D3 35 + D4 54 + D5 27，D5 27 项沙箱实测全过）；D1–D4 已由主机核验 1025 通过 / 1 跳过；3 类任务（T03/T14/T19）端到端 dry-run 已完成。 |
| **Rev 4.0 §22 Gate** | 至少 3 种不同任务类型在真实环境端到端运行，包含**真实 MCP 写操作并回读**，且 `kit check` MCP 阶段变 `[PASS] mcp` | **NOT RUN** | 对话沙箱无真机、无主机 Docker 容器、无真实 MCP 网关与真实模型；严禁以 mock 结果冒充真实通过，留待主机跟进。 |

---

## 二、D1–D5 逐段完成状态与证据路径总表

| 阶段 | 任务模块（Rev 4.0 / M0–M8） | 状态 | 证据路径 | 关键事实与遗留 |
|---|---|---|---|---|
| **D1** | 显式状态机 `AgentFSM`（§8.1） | **DONE** | `ple/fsm.py`、`ple/solve.py`、`tests/test_d5_adapters_and_cleanups.py` | 写死转移表 + `MAX_FIX_ROUNDS=2` + JSONL 阶段日志；D5 已补齐 `solve.py` 主流程 crash 路径的 `RunState.FAILED` 转移。 |
| **D1** | 需求解析与强制覆盖门禁（§8.2） | **DONE** | `ple/planner/parser.py`、`ple/planner/requirements.py`、`ple/quality/requirement_mapper.py`、`ple/solve.py` | PLAN 前先跑 `parse_instruction`，强制要求未映射时阻断计划进入 EXECUTE，缺失项入 `unresolved_questions`。 |
| **D1** | `WorkDAG` + §8.3 优先级公式 + `BudgetManager` | **DONE** | `ple/planner/dag.py`、`ple/planner/budget.py`、`ple/solve_wiring.py`、`ple/solve.py` | 环检测、失败阻断传播、§8.3 优先级排序、FINALIZE 封顶 300 s。遗留：`_on_repair` 沿用 `add_node` 而非 `inject_repair`，D5 未触碰未见文件，留待 P3。 |
| **D1** | 独立验证与共享 Critic（§21.5） | **DONE** | `ple/quality/verifier.py`、`ple/quality/critic.py`、`ple/solve.py` | live VERIFY 走 `IndependentVerifier` + `UnifiedCritic`（52 样本）+ 计算重放；`critic_legacy` 已退出运行流（仅保留供旧单测）。 |
| **D2** | M5 求解器注册表与 `solve.py` 接线 | **PARTIAL** | `ple/solvers/registry.py`、`ple/solve.py`、`tests/test_d5_adapters_and_cleanups.py` | 14 项配对表见第三节：5 项 `REGISTERED`（T14/T24/T27/T28/T29）、6 项 `PARTIAL`（T03/T19/T21/T22/T23/T25）、3 项 `NOT_STARTED`（T02/T12/T13）。（本地核验补完 T24/T29 适配器并真实调用通过，见 P2-D5 核验报告 F-5。）`solve.py` 优先调注册表并写带 `evidence_ids` 的台账记录，且仍过 VERIFY。 |
| **D3** | `ple/mcp/` 三件（catalog / selector / safety）+ 接入（§10） | **DONE（真实 MCP 实测 NOT RUN）** | `ple/mcp/client.py`、`ple/mcp/catalog.py`、`ple/mcp/selector.py`、`ple/mcp/safety.py`、`ple/mcp_client.py`（shim）、`ple/solve.py`、`tests/test_d5_per_item_mcp.py` | SHA-256 增量目录 + 两阶段检索（Stage 2 top N=8）+ R0/R1/R2 分级与写后回读；D5 已补齐 `_run_staged` per-item `_discover_mcp(work_item, plan_discipline)` 重发现（优先 `work_item["discipline"]`，无则回退 `task_plan.discipline`，绝不硬猜）。 |
| **D4** | 模型客户端加固 + 本地免费路文档 | **DONE（真实模型连通 NOT RUN）** | `ple/config.py`、`docs/local-model.md`、`tests/test_p2_d4_model_session_evidence.py` | 缺失 `MODEL_NAME` 报 `ModelConfigError`（不再裸 `KeyError`），集中校验重试/超时/截断；本地复用 `local.env` 免费路，NEON 仅作提交目标。 |
| **D4** | 会话生命周期 + 证据等级 E1–E4/EX + `serve.py` 接线（M1/M4） | **DONE** | `ple/protocol/session.py`、`ple/engineering/ledger.py`、`serve.py`、`ple/solve.py`、`tests/test_d5_live_guards.py`、`tests/test_d5_adapters_and_cleanups.py` | `serve.py` 走 `guarded_session.handle_ws_session`（`use_guarded_ws=False` 仍委派 `taskbridge.run`）；D5 完成 G-6（`GuardedSessionWrapper` 进 `solve.py` live 循环：P-04/P-05/P-06 全程实测）、G-3（清理 `empty_ledger` 重复 `register_rows` 别名）、G-4（`_RoutedSession.http` 本地校验 method 与 `MAX_HTTP_BYTES`）。 |
| **D4** | 工作区拆分与修改前备份（§9） | **DONE** | `ple/workspace/inspector.py`、`ple/workspace/path_policy.py`、`ple/workspace.py`（shim） | 路径穿越拒绝、原件保护、改前 `_harness/backup/` 备份并记 E2 证据、大目录与特殊文件边界测试。 |
| **D5** | 集成收口 + 3 题 dry-run + P2 总报告 | **DONE** | `docs/P2-D5-report.md`、`docs/P2-report.md`、`ple-harness-P2-D5.zip` | 补齐 27 项集成/适配器/清理测试，输出 T03/T14/T19 端到端 dry-run 与本总报告。 |

---

## 三、M5 求解器注册表 14 项配对表（D5 终态）

| # | 专业与任务 | `solver_id` | 模块路径 | D5 状态 | 适配与回退说明 |
|---|---|---|---|---|---|
| 1 | 电气 T03 潮流 | `electrical.power_flow.t03` | `ple.engineering.t03_power_delivery_study` | **PARTIAL** | 入口已验，入参签名未齐；无匹配结构化输入时显式回退模型 worker |
| 2 | 土建 T14 沉降 | `civil_geotech.settlement.t14` | `ple.solvers.t14_clay_settlement_verifier` | **REGISTERED** | `SettlementConfig`/`FootingSpec`/`SoilLayer` 适配器已接线（D2） |
| 3 | MEP T19 路由 | `mep.routing.t19` | `ple.engineering.mep.mep_routing` | **PARTIAL** | 实例方法 `solve(self, spec: MepProblemSpec, ...)` + 5 个嵌套子类型未提供，不硬猜 |
| 4 | MEP T21 路由 | `mep.routing.t21` | `ple.engineering.t21_staggered_mep_optimizer` | **PARTIAL** | 入口已验，精确参数列表未齐 |
| 5 | 结构 T27 风荷载/隔板 | `structural.wind_diaphragm.t27` | `ple.engineering.wind_diaphragm` | **REGISTERED** | **D5 升级**：`calc_qz_kpa` + `SiteSpec` 适配器 `_coerce_t27_inputs` 已接线并实测 |
| 6 | 结构 T28 抗震 | `structural.seismic.t28` | `ple.engineering.seismic_t28` | **REGISTERED** | `solve_t28_seismic(data: dict) -> dict` 全签名已验（D2） |
| 7 | 结构 T29 屋面板 | `structural.roof_deck.t29` | `ple.engineering.roof_deck_t29` | **REGISTERED** | **本地核验升级**：D5 只补了 `DeckSectionProps`；核验按磁盘真实定义补完 `FastenerCandidate`（gauge 键 int 归一化）+ `RoofZoneInput` 适配并真实调用通过 |
| 8 | 消防 T22 FDS 收敛 | `fire_safety.fds_convergence.t22` | `ple.solvers.fire_convergence_planner` | **PARTIAL** | 入口已验，精确参数列表未齐 |
| 9 | 消防 T23 LES 网格 | `fire_safety.les_mesh.t23` | `ple.engineering.les_mesh_solver` | **PARTIAL** | 入口已验，精确参数列表未齐 |
| 10 | T24 冷凝水 LCC | `hvac_economics.lcca.t24` | `ple.engineering.t24_condensate_lcca` | **REGISTERED** | **本地核验升级**：D5 只补了 `AlternativeConfig.from_dict`；核验按磁盘真实定义补完 `FinancialConfig.from_dict` + `UtilityResult` 适配并真实调用通过 |
| 11 | T25 PCW 冲洗 | `commissioning_hydronics.flushing.t25` | `ple.engineering.t25_pcw_flushing_calculator` | **PARTIAL** | 入口已验，精确参数列表未齐 |
| 12 | T13 估算 | `cost_estimation.forensic.t13` | `ple.engineering.t13_forensic_estimate_auditor` | **NOT_STARTED** | 未提供可调用入口，不硬配，显式回退模型 worker |
| 13 | T02 见证排期 | `commissioning_schedule.witness.t02` | `ple.engineering.t02_witness_solver` | **NOT_STARTED** | 未提供可调用入口，不硬配，显式回退模型 worker |
| 14 | T12 IFC | `bim_ifc.datacenter_site.t12` | `ple.engineering.t12_datacenter_site_ifc` | **NOT_STARTED** | 未提供可调用入口，不硬配，显式回退模型 worker |

---

## 四、测试总数与质量门禁汇总

- **P1 合后基线**：883 通过
- **D4 主机核验基线**：**1025 通过 / 1 跳过**（22 subtests 通过；125 个 `test_*.py`；ruff 自有配置 0；mypy 两套口径 0）
- **P2 新增测试累计**：D1 (24) + D2 (30) + D3 (35) + D4 (54) + D5 (27) = **170 项**（远超任务书 ≥80 目标）
- **D5 沙箱实测**：D5 新增 27/27 通过 + 更新后的 D4 台账/会话子集 13/13 通过；新增及改动代码 `ruff` 0、`mypy` 0
- **合入 D5 后全仓回归预期**：≥1052 通过 / 1 跳过（128 个 `test_*.py`）——**主机全仓复跑状态：NOT RUN（待 Edison 合入后执行）**

---

## 五、3 类任务 Dry-Run 摘要（纯模拟，非真分）

详细 10 步链路见 `docs/P2-D5-report.md` 第四节：
- **T03（电气潮流）**：完整走通 `parser -> requirements (§8.2) -> WorkDAG (§8.3) -> BudgetManager -> registry (T03 PARTIAL 显式回退) -> per-item MCP (plan_discipline="electrical") -> IndependentVerifier + UnifiedCritic -> ArtifactFinalizer -> DONE`。
- **T14（土建沉降）**：完整走通 `civil_geotech.settlement.t14`（`REGISTERED`）`_coerce_t14_inputs` 确定性求解 → 台账 `ev_solver_t14_*` 写入与 harness 侧兜底回并 → `IndependentVerifier` + `UnifiedCritic` 独立核验（不免检）→ `DONE`。
- **T19（暖通消防/MEP）**：完整走通 `mep.routing.t19`（`PARTIAL` 显式回退）+ per-item MCP（`mep`）+ P-04 超时有界重规划与 DAG 阻断 + P-06 cancel 窗口内 `emit_done` + `VERIFY -> REPAIR` 有界修复。

---

## 六、仍缺什么（主机 / 真机 / 后续阶段待办，均记 NOT RUN，不填估计值）

1. **主机合入与全仓回归**（**NOT RUN**）：合入 `ple-harness-P2-D5.zip` 后在主机执行 `pytest`（目标 1052 通过 / 1 跳过、0 回归）、`ruff check`（自有配置 0）与 `mypy`（两套口径 0）。
2. **`kit check` 真实阶段验证**（**NOT RUN**）：主机实跑 `kit check` 的 `model`（本地免费路 `local.env`）、`listen`（`serve.py` / `taskbridge.py`）与 `mcp`（目标由 `WARN` 变 `[PASS] mcp`）。
3. **Rev 4.0 §22 真实 MCP 端到端 Gate**（**NOT RUN**）：在主机 Docker + 真实 MCP 网关（8 服务器环境，含约 500KB 大目录实测）上跑通至少 3 种不同任务类型，实测真实 MCP 写操作并回读。
4. **跨学科 WorkItem 学科标注与分发**（留待 P3）：当前 `TaskPlan.work_items` 未强制携带每项独立 `discipline`，跨学科子任务在缺少字段时回退到计划级 `task_plan.discipline`（不硬猜），需要在 P3 扩展 planner schema 后彻底打通。
5. **剩余求解器适配器与入口补齐**（留待 P3）：6 项 `PARTIAL`（T03/T19/T21/T22/T23/T25，补齐未见子类型 dataclass 适配器；其中 T19 实例方法 + 5 个嵌套子类型仍是硬骨头）与 3 项 `NOT_STARTED`（T02/T12/T13 入口确认）。
6. **D1 遗留 `_on_repair` 迁移至 `inject_repair`**（留待 P3）：未在 `ple/solve.py` 中，D5 未触碰未见文件。

---

## 七、P3 入口条件（Checklist）

在进入 P3 前，主机侧须全部满足以下条件：

- [ ] 合入 `ple-harness-P2-D5.zip` 后，主机全仓 `pytest` 通过数 ≥1052（1025 基线 0 回归 + D5 27 项全过），`ruff` 自有配置 0、`mypy` 两套口径 0。
- [ ] `taskbridge.py` 保持 SHA-256 `2f157660…b31b12a6` 字节未动，`submission.yaml` 保持 `google-cloud/gemini-4-neon` 未动。
- [ ] 主机 `kit check` 的 `listen`、`model`（本地免费路）、`mcp`（`[PASS] mcp`）三阶段实测通过。
- [ ] 主机完成至少 3 种不同任务类型的真实容器 + 真实 MCP 写操作并回读验证，正式关闭 Rev 4.0 §22 Gate。
- [ ] 明确 P3 优先级：跨学科 `work_item.discipline` schema 扩展、剩余 `PARTIAL`/`NOT_STARTED` 求解器适配器补齐、以及按需开启检索/视觉模块。
