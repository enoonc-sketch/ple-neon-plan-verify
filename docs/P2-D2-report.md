# PLE Rev 4.0 P2-D2 交付报告：求解器注册表 M5

- **阶段与范围**：P2-D2（仅任务书 §三.2 求解器注册表 M5）；未改动 D1/D3/D4/D5、`taskbridge.py`、官方基线与数据集。
- **交付形式说明**：因 `ple-harness-P2-D1-verified.zip` 上传失败，本次交付为 **D2 增量覆盖包（overlay）+ `ple/solve.py` 接线补丁 + 独立可跑 D2 测试集 + 本报告**。凡未在对话中提供的 D1 文件细节均按“未提供”处理，未做猜测。

## 一、交付物清单

| 文件路径 | 作用 | 状态 |
| :--- | :--- | :--- |
| `ple/solvers/registry.py` | M5 求解器注册表核心：`SolverSpec` / `DispatchDecision` / `SolverExecutionResult` / `SolverRegistry`、14 项配对表注释与 `PAIRING_TABLE`、三轴打分 `dispatch()`、`list_solvers()`、惰性 `invoke()` 与明确回退语义 | DONE |
| `ple/solvers/registry_wiring.py` | `ple/solve.py::_run_staged` 接线适配层：`execute_work_item_with_registry()` 与一行对接 `record_solver_evidence()`（避免与 D1 `ple/solve_wiring.py` 冲突） | DONE（`record_solver_evidence` 待与本地 `ledger.py` 签名核对） |
| `ple/solvers/__init__.py` | 导出注册表公开 API（合入本地时若已有内容，请追加导出而非整文件覆盖） | DONE |
| `patches/solve_py_staged_wiring.md` | `ple/solve.py::_run_staged` 精确插入位置、接线代码片段与本地合入核对清单 | DONE（待合入本地 `ple/solve.py`） |
| `tests/test_solver_registry.py` | 27 项注册表、配对表、三轴打分、回退语义、接线与 T03/T14/T19 模拟走查测试 | DONE（27/27 PASS） |
| `docs/P2-D2-report.md` | 本 D2 报告 | DONE |

## 二、M5 求解器配对表（14 项全列）

| 编号 | 配对项 | 学科 | 模块与已验证入口点 | 状态 | 证据 / 说明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | 电气 T03 潮流 | `electrical` | `ple/engineering/t03_power_delivery_study.py`: `solve_nr_power_flow(...)`, `build_ybus(...)` | PARTIAL | `ple/solvers/registry.py` (`electrical.power_flow.t03`)；入口已验证可分发，精确形参未提供 |
| 2 | 土建 T14 沉降 | `civil_geotech` | `ple/solvers/t14_clay_settlement_verifier.py`: `solve_footing_settlement(cfg: SettlementConfig, dz_m=0.25) -> SettlementResult` | DONE (`REGISTERED`) | `ple/solvers/registry.py` (`civil_geotech.settlement.t14`)；完整签名已验证 |
| 3 | MEP T19 路由 | `mep` | `ple/engineering/mep/mep_routing.py`: `OrthogonalStratifiedMepSolver.solve(...)`; `mep_workflow.py`: `run_mep_pipeline(...)`, `build_mep_work_dag()`, `build_mep_requirement_mapper()` | PARTIAL | `ple/solvers/registry.py` (`mep.routing.t19`)；入口已验证可分发，精确形参未提供 |
| 4 | MEP T21 路由 | `mep` | `ple/engineering/t21_staggered_mep_optimizer.py`: `StaggeredHallModel`, `calc_hydraulics_dw(...)`, `verify_fabrication_angles(...)` | PARTIAL | `ple/solvers/registry.py` (`mep.routing.t21`)；入口已验证可分发，精确形参未提供 |
| 5 | 结构 T27 荷载 | `structural` | `ple/engineering/wind_diaphragm.py`: `WindTaskInput`, `calc_qz_kpa(...)`, `calc_kz(...)` | PARTIAL | `ple/solvers/registry.py` (`structural.wind_diaphragm.t27`)；入口已验证可分发，精确形参未提供 |
| 6 | 结构 T28 荷载 | `structural` | `ple/engineering/seismic_t28.py`: `solve_t28_seismic(data: dict) -> dict` | DONE (`REGISTERED`) | `ple/solvers/registry.py` (`structural.seismic.t28`)；完整签名已验证 |
| 7 | 结构 T29 荷载 | `structural` | `ple/engineering/roof_deck_t29.py`: `optimize_roof_deck_design(...)`, `check_zone_six_limit_states(...)` | PARTIAL | `ple/solvers/registry.py` (`structural.roof_deck.t29`)；入口已验证可分发，精确形参未提供 |
| 8 | 消防 T22 FDS | `fire_safety` | `ple/solvers/fire_convergence_planner.py`: `run_t22_pipeline_offline(...)`, `build_t22_dag()`, `build_t22_requirement_mapper()` | PARTIAL | `ple/solvers/registry.py` (`fire_safety.fds_convergence.t22`)；入口已验证可分发，精确形参未提供 |
| 9 | 消防 T23 LES | `fire_safety` | `ple/engineering/les_mesh_solver.py`: `solve_t23_les_mesh(...)`, `calc_d_star(...)`, `design_nested_multimesh(...)` | PARTIAL | `ple/solvers/registry.py` (`fire_safety.les_mesh.t23`)；入口已验证可分发，精确形参未提供 |
| 10 | T24 LCC | `hvac_economics` | `ple/engineering/t24_condensate_lcca.py`: `run_lcca_yearly(...)`, `calc_thermal_utilities(...)` | PARTIAL | `ple/solvers/registry.py` (`hvac_economics.lcca.t24`)；入口已验证可分发，精确形参未提供 |
| 11 | T25 冲洗 | `commissioning_hydronics` | `ple/engineering/t25_pcw_flushing_calculator.py`: `bsria_bg29_min_velocity_m_s(...)`, `water_properties(...)` | PARTIAL | `ple/solvers/registry.py` (`commissioning_hydronics.flushing.t25`)；入口已验证可分发，精确形参未提供 |
| 12 | T13 估算 | `cost_estimation` | `ple/engineering/t13_forensic_estimate_auditor.py`, `ple/tasks/t13_solver.py` | NOT STARTED | 入口点未提供，留空不硬配；命中时明确回退 `solver_not_started:cost_estimation.forensic.t13` |
| 13 | T02 见证排期 | `commissioning_schedule` | `ple/engineering/t02_witness_solver.py` | NOT STARTED | 入口点未提供，留空不硬配；命中时明确回退 `solver_not_started:commissioning_schedule.witness.t02` |
| 14 | T12 IFC | `bim_ifc` | `ple/engineering/t12_datacenter_site_ifc.py` | NOT STARTED | 入口点未提供，留空不硬配；命中时明确回退 `solver_not_started:bim_ifc.datacenter_site.t12` |

## 三、测试与静态检查结果

| 检查项 | 范围 | 结果 | 说明 |
| :--- | :--- | :--- | :--- |
| D2 新增注册表测试 | `tests/test_solver_registry.py` | **27 / 27 PASS** | 超额完成 ≥10 目标；覆盖 14 项配对表、三轴打分、学科硬门禁、回退语义、接线与干跑模拟 |
| D2 增量包 `ruff check` | `ple tests`（D2 覆盖包） | **0 errors** | `ruff check --no-cache ple tests` 全过 |
| D2 增量包 `mypy`（默认 + `--strict`） | `ple tests`（D2 覆盖包） | **0 errors** | 默认口径 5 文件 0 错，`--strict` 3 核心文件 0 错 |
| 原有 907 基线测试 + 全量 ≥917 回归 | 本地 D1+D2 合并仓库 | **NOT RUN** | 无 D1 基线源码在沙箱内，须合入本地仓库后实测（预期 907 + 27 = 934） |
| 仓库自有配置 `ruff` 与两套口径 `mypy` | 本地 D1+D2 合并仓库 | **NOT RUN** | 须合入本地仓库后按仓库 `pyproject.toml` 实测 |

## 四、对话内 Dry-Run 模拟（仅模拟，不跑真实 eval/容器/模型；模拟数不是分数）

以下 3 组走查由 `execute_work_item_with_registry()` 在沙箱中实跑（确定性桩函数替代真实求解器模块，零真实 eval/模型调用）：

### 1. 电气 T03 潮流（`wi_t03_pf_01`）
- **work_item**：`discipline="electrical"`, `governing_standard="IEEE 399"`, `title="Run Newton-Raphson power flow and bus voltage study"`, `description="Execute power_flow and build ybus for bus voltage check (潮流计算)."`
- **dispatch 结果**：`route="SOLVER"`, `solver="electrical.power_flow.t03"`, `score=10.5`，命中信号 `('discipline:electrical', 'task_type:power_flow', 'action:power flow', 'action:newton-raphson', 'action:ybus', 'standard:IEEE 399')`
- **模拟输入 → 模拟输出**：`{"buses": 4, "tolerance": 1e-6}` → `{"converged": True, "iterations": 4, "min_bus_pu": 0.968, "max_bus_pu": 1.012, "buses": 4, "tolerance": 1e-6}`
- **ledger `evidence_ids`**：`('ev_solver_t03_wi_t03_pf_01_9ef9a3573cbd',)`（证据等级 `E2`）
- **verifier.py + UnifiedCritic 判定**：`requires_verification=True`（不可免检），模拟校验门禁检查 `ok=True` 且 `evidence_ids` 非空 → 模拟 PASS（实际运行须经 D1 的 `ple/quality/verifier.py` + `UnifiedCritic` 复核）。

### 2. 土建 T14 沉降（`wi_t14_settle_01`）
- **work_item**：`discipline="civil_geotech"`, `governing_standard="ASTM D2435"`, `title="Compute clay footing consolidation settlement"`, `description="Verify footing_settlement across clay sublayers (基础沉降)."`
- **dispatch 结果**：`route="SOLVER"`, `solver="civil_geotech.settlement.t14"`, `score=10.5`，命中信号 `('discipline:civil_geotech', 'task_type:footing_settlement', 'action:settlement', 'action:clay', 'action:footing', 'standard:ASTM D2435')`
- **模拟输入 → 模拟输出**：`{"cfg": {"width_m": 3.0, "q_net_kpa": 150.0}, "dz_m": 0.25}` → `{"total_settlement_mm": 38.4, "sublayer_dz_m": 0.25, "width_m": 3.0}`
- **ledger `evidence_ids`**：`('ev_solver_t14_wi_t14_settle_01_df1973d9f425',)`（证据等级 `E2`）
- **verifier.py + UnifiedCritic 判定**：`requires_verification=True`，模拟校验门禁 PASS。

### 3. MEP T19 路由（`wi_t19_route_01`）
- **work_item**：`discipline="mep"`, `governing_standard="TIA-942"`, `title="Generate orthogonal stratified MEP routing for data hall"`, `description="Connect CRAH units with orthogonal stratified mep_routing (正交路由)."`
- **dispatch 结果**：`route="SOLVER"`, `solver="mep.routing.t19"`, `score=10.5`，命中信号 `('discipline:mep', 'task_type:mep_routing', 'action:orthogonal', 'action:stratified', 'action:crah', 'standard:TIA-942')`
- **模拟输入 → 模拟输出**：`{"crah_count": 21, "layers": 3}` → `{"connected_crah": 21, "layers_used": 3, "clashes": 0}`
- **ledger `evidence_ids`**：`('ev_solver_t19_wi_t19_route_01_f2f80905f1c6',)`（证据等级 `E2`）
- **verifier.py + UnifiedCritic 判定**：`requires_verification=True`，模拟校验门禁 PASS。

## 五、仍缺什么

1. **本地合并与全量回归（NOT RUN）**：须将本 D2 覆盖包合入本地 `ple-harness-P2-D1-verified` 仓库，按 `patches/solve_py_staged_wiring.md` 接入 `ple/solve.py::_run_staged`，并实跑 907 + 27 = 934 全量 pytest、仓库自有配置 `ruff` 与两套口径 `mypy`。
2. **`record_solver_evidence(...)` 与本地 `ple/engineering/ledger.py` 签名核对**：合入后须核对本地 `new_evidence(...)` 参数签名，将 `new_evidence_fn` 对接为实参调用并跑 `validate_ledger`。
3. **9 项 `PARTIAL` 求解器精确形参适配**：T03/T19/T21/T27/T29/T22/T23/T24/T25 的形参列表在本对话未提供，合入后可按真实函数签名补充参数提取器（当前无结构化输入时自动明确回退模型 worker，不会报错中断）。
4. **3 项 `NOT STARTED` 求解器入口确认**：T13（估算）、T02（见证排期）、T12（IFC）在确认磁盘入口点后再行登记。
5. **P2 其余分段**：D3（MCP catalog/selector/safety）、D4（模型客户端/会话证据/serve 接线/工作区拆分）与主机真实 MCP Gate 均不在 D2 范围内。

## 六、P3 入口条件

1. P2 全量分段（D1–D5）合入本地仓库后，全量 pytest（含 883 基线 + P2 新增测试）、自有配置 `ruff` 与两套口径 `mypy` 全为 0 错。
2. M5 求解器注册表在本地至少完成 T03/T14/T19 真实模块惰性导入与 `ledger` 写入联调，且 `verifier.py + UnifiedCritic` 确认不免检。
3. Rev 4.0 §22 P2 Gate 通过：至少 3 种不同任务类型端到端运行，包含主机真实 MCP 写操作并回读（`kit check` MCP 阶段变 `[PASS] mcp`）。
