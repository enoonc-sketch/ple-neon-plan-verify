# Rev 4.0 §7.4 协议契约测试对照表（P-01 至 P-08）

| 用例编号 | 注入条件 | 预期结果 | 对应测试文件与用例 |
|---|---|---|---|
| **P-01** | 发送合法首帧 `type="task", protocol=1, session_id, instruction` | `validate_task_frame` 正确返回 `TaskContext`，协议版本为 `1`，`cancelled=False` | `tests/test_protocol_contract.py::test_p01_valid_initial_task_frame` |
| **P-02** | 首帧 `protocol=2`（`protocol != 1`） | `validate_task_frame` 抛出 `ProtocolVersionError`，拒绝建立会话 | `tests/test_protocol_contract.py::test_p02_unsupported_protocol_version_rejected` |
| **P-03** | 并发注册 `req-A`、`req-B`，先收到 `req-B` 响应再收到 `req-A` 响应 | `InFlightRouter` 严格按 `request_id` 路由，各调用者 Future 收到对应结果 | `tests/test_protocol_contract.py::test_p03_out_of_order_responses_routed_by_request_id` |
| **P-04** | `exec` 返回 `exit_code=124` 或 `timed_out=True` | `check_exec_timeout` 抛出 `ToolTimeoutError` 标记工具超时，供上层重试或重规划 | `tests/test_protocol_contract.py::test_p04_exec_timeout_detected_via_exit_code_124_or_timed_out` |
| **P-05** | `read_file` 返回 `truncated=True` | `read_full_file_guarded` 不将截断内容当完整文件，自动分页读取至 `truncated=False` | `tests/test_protocol_contract.py::test_p05_read_file_truncated_paginates_until_complete` |
| **P-06** | 收到 `cancel` 信号 | `InFlightRouter.handle_cancel()` 取消在途请求并阻止后续新请求（抛 `CancelledError`） | `tests/test_protocol_contract.py::test_p06_cancel_cancels_inflight_and_blocks_new_requests` |
| **P-07** | 出站帧超过 16 MiB 或含非标准 JSON（如 `NaN`） | `encode_guarded_frame` 在本地发送前拦截并抛 `ProtocolFrameError` | `tests/test_protocol_contract.py::test_p07_oversized_or_malformed_json_blocked_locally` |
| **P-08** | 长命令持续运行（如 `command_timeout_s=900`） | `websocket_keepalive_kwargs` 合理配置 `ping_interval` / `ping_timeout` 与 16 MiB `max_size`，避免误断 | `tests/test_protocol_contract.py::test_p08_long_command_keepalive_kwargs` |
