# PLE Rev 4.0 §7.4 协议契约验收对照表（P-01 至 P-08，T17 v3 Canonical）

| 用例编号 | 场景 / 注入条件 | 预期行为 | 共享协议守卫符号 (`ple/protocol/p01_p08_guards.py`) | 对应测试文件与用例函数 |
|---|---|---|---|---|
| **P-01** | 正常 `task` 首帧（`protocol=1`、含 `session_id`/`instruction`/`timeout_s`） | 返回合法 `TaskContext`，协议版本与会话上下文正确初始化 | `validate_task_frame`, `TaskContext` | `tests/test_protocol_contract.py::test_p01_valid_task_first_frame` |
| **P-02** | 首帧 `protocol != 1`（如 `protocol=2`） | 记录不支持协议版本，抛出 `ProtocolVersionError`，不发非法请求 | `validate_task_frame`, `ProtocolVersionError` | `tests/test_protocol_contract.py::test_p02_unsupported_protocol_rejected` |
| **P-03** | 两个在途请求（`req-1`, `req-2`）结果乱序返回（先回 `req-2` 后回 `req-1`） | 按 `request_id` 精确路由，各自 Future 收到正确结果 | `InFlightRouter.register`, `InFlightRouter.resolve` | `tests/test_protocol_contract.py::test_p03_out_of_order_response_routing` |
| **P-04** | `exec` 工具返回 `exit_code=124` 或 `timed_out=True` | 抛出 `ToolTimeoutError` 标记工具超时，供上层有限重试或重规划 | `check_exec_timeout`, `ToolTimeoutError` | `tests/test_protocol_contract.py::test_p04_exec_timeout_detection` |
| **P-05** | `read_file` 返回 `truncated=True` | 绝不把截断内容当完整文件，循环分段读取直至 `truncated=False` | `read_full_file_guarded` | `tests/test_protocol_contract.py::test_p05_read_file_truncated_paginates_to_completion` |
| **P-06** | 会话运行中收到 `cancel` 帧 | 取消全部在途 Future，阻断任何新 `register` 请求并进入收尾 | `InFlightRouter.handle_cancel`, `InFlightRouter.cancelled` | `tests/test_protocol_contract.py::test_p06_cancel_stops_new_requests_and_cancels_inflight` |
| **P-07** | 出站帧大于 `16 MiB` 或包含非法 JSON（如 `NaN`） | 本地发送前抛出 `ProtocolFrameError` 拦截，不推给 evaluator | `encode_guarded_frame`, `ProtocolFrameError`, `MAX_FRAME_BYTES` | `tests/test_protocol_contract.py::test_p07_oversize_or_malformed_json_blocked` |
| **P-08** | 长命令持续运行（如 `command_timeout_s=600`） | 合理配置 WebSocket `ping_interval`/`ping_timeout`/`max_size`，避免 ping timeout 误断 | `websocket_keepalive_kwargs` | `tests/test_protocol_contract.py::test_p08_long_command_keepalive_guard` |
