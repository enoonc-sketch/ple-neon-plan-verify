# Rev 4.0 §7.4 协议契约测试对照表（P-01 至 P-08）

| 用例编号 | 协议场景 | 注入条件 | 预期行为 | 对应测试文件与用例函数 |
|---|---|---|---|---|
| **P-01** | 正常 task 首帧 | `{"protocol": 1, "session_id": "...", "instruction": "...", "timeout_s": 21600}` | `validate_task_frame` 返回 `TaskContext`，`protocol == 1`、`session_id` 正确 | `tests/test_protocol_p01_p08.py::test_p01_valid_first_frame` |
| **P-02** | 不支持的协议版本 | 首帧 `protocol != 1`（如 `protocol=2`） | `validate_task_frame` 抛出 `ProtocolVersionError`，终止会话不发非法请求 | `tests/test_protocol_p01_p08.py::test_p02_unsupported_protocol_version` |
| **P-03** | 请求结果乱序返回 | `InFlightRouter` 注册 `req-1`、`req-2`，先 `resolve(req-2)` 后 `resolve(req-1)` | 严格按 `request_id` 路由，两个 Future 各自收到正确结果 | `tests/test_protocol_p01_p08.py::test_p03_out_of_order_response_routing` |
| **P-04** | `exec` 工具超时 | 工具返回 `exit_code=124` 或 `timed_out=True` | `check_exec_timeout` 抛出 `ToolTimeoutError`，触发有限重试或重规划 | `tests/test_protocol_p01_p08.py::test_p04_exec_timeout_retry_or_replan` |
| **P-05** | `read_file` 截断 | 工具返回 `truncated=True` | `read_full_file_guarded` 拒绝视为完整文件，自动分段读取直至 `truncated=False` | `tests/test_protocol_p01_p08.py::test_p05_read_file_truncated_guard` |
| **P-06** | 收到 `cancel` 信号 | 调用 `InFlightRouter.handle_cancel()` | 取消全部在途请求，拒绝后续 `register`（抛 `asyncio.CancelledError`），收尾窗口发 `done` | `tests/test_protocol_p01_p08.py::test_p06_cancel_stops_requests_and_emits_done` |
| **P-07** | 超大帧或畸形 JSON | 发送载荷 `> 16 MiB` 或含 `NaN` / 非法 JSON | `encode_guarded_frame` 在本地发送前抛 `ProtocolFrameError` 拦截 | `tests/test_protocol_p01_p08.py::test_p07_oversized_frame_and_malformed_json_blocked` |
| **P-08** | 长命令持续运行 | 长命令运行超过常规 WS ping 间隔 | `websocket_keepalive_kwargs` 合理配置 `ping_interval` / `ping_timeout` 与 `max_size` | `tests/test_protocol_p01_p08.py::test_p08_long_command_keepalive_policy` |
