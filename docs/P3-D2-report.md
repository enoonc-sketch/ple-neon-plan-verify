# P3-D2 交付报告：确定性计算与量纲安全

## 1. 范围

本阶段覆盖 Rev 4.0 §14 确定性计算与量纲安全，以及 T24 `FinancialConfig.from_dict` 显式 `null` 修复，分五步完成：

1. **第一步**：修复 `ple/engineering/t24_condensate_lcca.py` 中 `FinancialConfig.from_dict` 对水费字段显式 `null` 的处理。
2. **第二步**：新建四要素容差判定模块 `ple/engineering/tolerance.py`。
3. **第三步**：新建受控脚本执行模块 `ple/engineering/controlled_run.py`。
4. **第四步**：新建 `ple/engineering/calculation.py`，落地七件计算产物中的前四件（`validated_inputs`、`calculation_spec`、`result` + `runtime.log`、`unit_check`）。
5. **第五步**：在 `ple/engineering/calculation.py` 中补齐后三件产物（`numeric_check`、`cross_check`、`result_to_deliverable_map`），并补充三个固定基准算例。

**选型决定**：新建 `ple/engineering/calculation.py`，不扩展 `calc_runner.py`。

## 2. 改动的文件与行数

| 文件路径 | 变更类型 | 行数变化 | 关键内容 |
| --- | --- | --- | --- |
| `ple/engineering/t24_condensate_lcca.py` | 修改 | 827 行 → 831 行 | `from_dict` 内新增 `_opt_float`，三个水费字段缺失或显式 `null` 均按 `None` 处理，`__post_init__` 的水费规则不放宽。 |
| `ple/engineering/tolerance.py` | 新建 | 167 行 | `ToleranceSpec`、`ToleranceVerdict`、`check_within_tolerance`；无默认容差，标准容差必须带 `standard_source`，近零禁止只用相对误差。 |
| `ple/engineering/controlled_run.py` | 新建 | 488 行 | AST 预检、临时目录、环境白名单、超时与输出上限、`sitecustomize` 禁网；模块 docstring 明确说明 AST 预检不是沙箱，容器才是隔离边界。 |
| `ple/engineering/calculation.py` | 新建 | 1203 行 | 七件产物共八个文件每次运行全部落盘；`status` 全集为 `ok` / `input_invalid` / `unit_error` / `execution_failed` / `numeric_error` / `cross_check_failed`，优先级为 `execution_failed > unit_error > numeric_error > cross_check_failed > ok`；`results` 仅 `ok` 时有值；JSON 产物确定性，不写时间戳。 |
| `tests/test_p3_d2_calc.py` | 新建 | 855 行 | 共 34 个新增测试用例如下节所列。 |

## 3. 测试

### 3.1 新增用例清单

`tests/test_p3_d2_calc.py` 共新增 **34 个用例**，按步分组如下：

- **第一步（4 个）**
  1. `test_from_dict_combined_null_with_split_rates`
  2. `test_from_dict_split_null_with_combined_rate`
  3. `test_from_dict_all_water_rates_null_raises`
  4. `test_from_dict_asdict_round_trip_with_combined_rate`
- **第二步（7 个）**
  5. `test_tolerance_four_elements_combined`
  6. `test_tolerance_standard_requires_source`
  7. `test_tolerance_near_zero_relative_only_raises`
  8. `test_tolerance_near_zero_with_abs_tol_passes`
  9. `test_tolerance_spec_without_basis_raises`
  10. `test_tolerance_non_finite_fails_without_raising`
  11. `test_tolerance_zero_against_zero`
- **第三步（8 个）**
  12. `test_controlled_run_ok_and_env_whitelist`
  13. `test_controlled_run_timeout`
  14. `test_controlled_run_output_limit`
  15. `test_controlled_run_precheck_rejected`
  16. `test_controlled_run_network_block_sitecustomize`
  17. `test_controlled_run_script_error`
  18. `test_controlled_run_no_cross_run_leakage`
  19. `test_controlled_run_spec_and_precheck_rules`
- **第四步（7 个）**
  20. `test_calculation_normal_rectangle_area`
  21. `test_calculation_unit_conversion`
  22. `test_calculation_non_finite_input`
  23. `test_calculation_unknown_input_unit`
  24. `test_calculation_incompatible_output_unit`
  25. `test_calculation_execution_failed`
  26. `test_calculation_no_stale_result_on_rerun`
- **第五步（8 个）**
  27. `test_calculation_numeric_check_details`
  28. `test_calculation_cross_check_pass_and_deliverable_bound`
  29. `test_calculation_cross_check_failed_blocks_deliverable`
  30. `test_calculation_numeric_error_infinite_output`
  31. `test_calculation_optional_checks_not_provided`
  32. `test_benchmark_simply_supported_beam_deflection`
  33. `test_benchmark_hydrostatic_pressure_with_unit_conversion`
  34. `test_benchmark_electrical_power`

**三个固定基准算例的输入与期望**：

- **简支梁挠度**（`test_benchmark_simply_supported_beam_deflection`）：`w=10000 N/m`、`L=6 m`、`E=2.0e11 Pa`、`I=8.33e-6 m^4`，期望约 `0.1013 m`。
- **静水压力**（`test_benchmark_hydrostatic_pressure_with_unit_conversion`）：`rho=1000 kg/m^3`、`g=9.81 m/s^2`、`h=10 m`，脚本返回 `Pa`、声明 `kPa`，期望 `98.1 kPa`。
- **电功率**（`test_benchmark_electrical_power`）：`V=220 V`、`R=48.4 ohm`，期望 `1000.0 W`。

### 3.2 测试与静态检查实测结果

| 检查项 | 本地环境 | 云测试机 `ple-test-1` |
| --- | --- | --- |
| 文件一致性 | 基准副本（5 个改动文件） | 5 个改动文件 md5 与本地一致 |
| D2 新增用例 | 34/34 通过 | 34 通过 |
| 全量回归 | 1118 通过、1 跳过、22 subtests | 1119 通过、0 跳过、22 subtests |
| `ruff` | 0 | 0 |
| `mypy`（自有配置） | 0（290 个源文件） | 0（290 个源文件） |
| `mypy`（默认口径 `--explicit-package-bases --ignore-missing-imports`） | 0（290 个源文件） | 0（290 个源文件） |

- **测试数量达成情况**：D2 新增测试目标至少 15 个，实际 34 个。P3 累计新增：D1 19 + D2 34 = 53，目标至少 60。
- **基线保护**：`taskbridge.py` 未动（SHA-256 不变），`submission.yaml` 模型仍为 `google-cloud/gemini-4-neon`。

## 4. 核验方式

每步交付后均在本地落地核验，依次运行新增用例、全量回归、`ruff` 以及 `mypy` 两套口径（自有配置与 `--explicit-package-bases --ignore-missing-imports`）。第五步完成后，将 5 个改动文件打包传至云测试机 `ple-test-1`，先比对 md5 一致性，再复跑全量测试与静态检查。

全过程核验修复共三处，均仅在落地副本中调整、原稿未动：

1. **第二步**：import 拼接与一处占位字符串替换。
2. **第三步**：import 合并排序。
3. **第四步**：`Quantity.si_value` 是 property 不是方法，落地副本去掉一对括号（源于规格描述笔误）。
4. **第五步**：零修复。

## 5. 已知事项

1. `calc_runner.py` 的旧回放容差路径（`_within_tol`、`DEFAULT_REL_TOL=1e-9`）未改接 `tolerance.py`，新计算路径走 `tolerance.py`；统一留待 D6 集成。
2. AST 预检是静态检查不是沙箱，防不住借未禁库绕过，真实隔离边界是任务容器。
3. `numeric_check` 的 `convergence` 与 `limiting_cases` 是诚实的 `not_run`（单次确定性计算无迭代过程，未提供极限工况定义），不是已核验。
4. `pint` 只是可选交叉核对（装了才跑），单位注册表是运行时权威；两者不一致时判 `unit_error` 不放行。
5. 三个基准算例的期望值是测试内独立算术（同一公式），不是第二种方法复核。