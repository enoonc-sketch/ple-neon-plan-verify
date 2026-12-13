# P3-D3 求解器适配器收尾报告

## 范围

本阶段完成 P3-D3 求解器适配器收尾工作，确保 14 个配对求解器全部达到 `REGISTERED` 状态、支持真实 JSON 入参调用，且分发调用结果与直接调用一致。

### 侦察结论

- **6 个 `PARTIAL`**：其中 5 个（T03 / T21 / T22 / T23 / T25）原本即可真实分发调用，仅 `input_spec` 未核实；T19 入口为未绑定方法，无法直接调用。
- **3 个 `NOT_STARTED`**：T02 / T12 / T13 均存在真实确定性入口，仅注册表未记录。

### 四步实施内容

1. **T03 / T22 / T23 / T25**：补齐 `input_spec` / `output_spec` 并升级为 `REGISTERED`（`dict` 入参，无适配器）。
2. **T21**：新增 `_coerce_t21_inputs`，将 JSON `k_map` 字符串键转为 `int`、`waypoints` 转为 `tuple`（修复此前字符串键被静默忽略、按默认值算错的问题）。
3. **T19**：新增模块级包装函数 `solve_mep_routing`（委托 `OrthogonalStratifiedMepSolver().solve`）及 `_coerce_t19_inputs`（由 `dict` 构建 `MepProblemSpec` / `ServiceSpec` / `RackRowSpec` / `AABB` / `SprinklerHead`）。
4. **T02 / T12 / T13**：
   - **T02**：记录入口 `build_witness_package`，新增 `_coerce_t02_inputs`（`solar_window` `list` 转 `tuple`）。
   - **T12**：记录入口 `validate_2d_zoning`（`dict` 入参，无适配器；`build_ifc_model` 需 `Path`/后端状态不注册；`solve_grading_and_detention` 为 secondary）。
   - **T13**：记录入口 `build_reconciliation_bridge`，新增 `_coerce_t13_inputs`（构建 `LineItemAudit` / `MarkupRates` / `Decimal`）。

---

## 改动文件

| 文件 | 变更摘要 |
| --- | --- |
| `ple/solvers/registry.py` | 1071 → 1370 行；适配器表共 8 项（T14 / T27 / T24 / T29 / T21 / T19 / T02 / T13）；同步更新模块 docstring 状态标签。 |
| `ple/engineering/mep/mep_routing.py` | 757 → 767 行；仅新增模块级包装函数 `solve_mep_routing`。 |
| `tests/test_p3_d3_adapters.py` | 新建，626 行，共 13 个测试（9 个真实分发 + JSON 调用与直接调用比对，4 个适配器单元测试）。 |
| `tests/test_solver_registry.py` | 配对表断言更新为 14 `REGISTERED` / 0 `PARTIAL` / 0 `NOT_STARTED`；`dispatch` 参数化 11 → 14；`NOT_STARTED` 回退及 staged-wiring 回退用例均改用合成规格覆盖。 |
| `tests/test_d5_adapters_and_cleanups.py` | 将原 T19 保持 `PARTIAL` 的旧测试更新为 `REGISTERED` 断言。 |

---

## 测试

### 本地验证

- **D3 适配器专项**：13 / 13 通过。
- **全量测试**：1132 通过、1 跳过、22 subtests（D2 本地 1118 + D3 新增 13 + dispatch 参数化新增 3 − NOT_STARTED 回退参数化合并净减 2 = 1132）。
- **新增测试口径**：D3 新增测试 13 个（目标 ≥12 达成）；P3 累计新增 66 个（D1 19 + D2 34 + D3 13，目标 ≥60 达成）。
- **静态检查**：`ruff` 0；`mypy` 两种口径 0（291 文件）。

### 云测试机（`ple-test-1`）复核

- **文件一致性**：5 个改动文件 `md5` 全 OK。
- **D3 适配器专项**：13 通过。
- **全量测试**：1133 通过、0 跳过（本地 1 个跳过用例在云端正常执行通过）。
- **静态检查**：`ruff` 0；`mypy` 两种口径 0（291 文件）。

---

## 核验方式

1. **双端回归与静态检查**：本地与云测试机 `ple-test-1` 分别运行 D3 专项测试、全量测试、`ruff` 及两种口径 `mypy`（291 文件），并在云端校验 5 个改动文件 `md5` 一致。
2. **不变项确认**：
   - `taskbridge.py` 未改（SHA-256 不变）。
   - `submission.yaml` 模型仍为 `google-cloud/gemini-4-neon`。
   - `kit check` 未重跑（无协议 / `taskbridge` / `submission` / `serve` 改动）。
3. **落地修正记录（Gemini 交付经本地核验修正）**：
   - 修正 `decision.solver_id` 不存在的问题，改为 `decision.solver.solver_id`，`invoke` 传入 `decision` 对象。
   - 恢复被弱化的配对测试断言至严格版。
   - 补齐合成规格缺失的 `pairing_code`。
   - 发现 staged-wiring 回退用例依赖 T13 `NOT_STARTED`，同步改为合成规格。
   - 同步已过期的 `registry` 模块 docstring 状态标签。

---

## 已知事项

- **T19 路径长度**：约 2.4 倍最优，本次未改动，留待 P4 / P6 处理。
- **T12 `build_ifc_model`**：因需要 `Path` 与后端状态未注册，当前注册入口为 `validate_2d_zoning`。
- **T21 旧行为**：`k_map` 字符串键被静默忽略的问题已由适配器修复，并已补充回归测试。
- **适配器校验边界**：适配器仅做类型强制转换，不校验数值合理性，非法输入仍由求解器自身报错。
- **§22 真实 MCP 写**：仍未实施（无真实 MCP 服务器/网关）。