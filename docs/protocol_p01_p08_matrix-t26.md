# PLE Rev 4.0 §7.4 协议契约测试对照表（P-01 至 P-08）

| 用例编号 | 协议场景 | 注入条件 | 预期结果 | 对应测试文件与用例 |
|---|---|---|---|---|
| **P-01** | 正常 task 首帧 | `protocol=1`、`session_id`、`instruction`、`timeout_s` 齐全 | `validate_task_frame` 返回合法 `TaskContext`，协议版本为 1 | `tests/test_protocol_p01_p08.py::test_p01_valid_initial_task_frame` |
| **P-02** | 非法协议版本 (`protocol != 1`) | 首帧 `protocol=2`（或非 1 值） | `validate_task_frame` 抛出 `ProtocolVersionError`，终止会话不发非法请求 | `tests/test_protocol_p01_p08.py::test_p02_unsupported_protocol_version` |
| **P-03** | 两个请求结果乱序返回 | 依次注册 `req-1`、`req-2`，先 `resolve(req-2)` 再 `resolve(req-1)` | `InFlightRouter` 严格按 `request_id` 路由，调用者收到各自正确结果 | `tests/test_protocol_p01_p08.py::test_p03_out_of_order_request_routing` |
| **P-04** | `exec` 返回超时 | `exit_code=124` 或 `timed_out=True` | `check_exec_timeout` 抛出 `ToolTimeoutError`，正常返回不抛出 | `tests/test_protocol_p01_p08.py::test_p04_exec_timeout_detection` |
| **P-05** | `read_file` 返回截断 | 首次读取 `truncated=True`，后续分片 `truncated=False` | `read_full_file_guarded` 自动分页读取拼接完整文本，不把截断片段当完整文件 | `tests/test_protocol_p01_p08.py::test_p05_read_file_truncated_guard` |
| **P-06** | 收到 `cancel` 控制帧 | 在途请求挂起时调用 `InFlightRouter.handle_cancel()` | 取消全部在途 Future，后续 `register()` 抛出 `asyncio.CancelledError` | `tests/test_protocol_p01_p08.py::test_p06_cancel_stops_new_requests` |
| **P-07** | 超过 16 MiB 帧或畸形 JSON | 发送 >16 MiB 载荷或含 `NaN` 不可序列化载荷 | `encode_guarded_frame` 本地拦截并抛出 `ProtocolFrameError` | `tests/test_protocol_p01_p08.py::test_p07_oversized_or_malformed_frame_blocked` |
| **P-08** | 长命令持续运行 | 长命令超时（如 600s）远超心跳间隔 | `websocket_keepalive_kwargs` 解耦 `ping_interval=20s` 与 `ping_timeout`，不误断连接 | `tests/test_protocol_p01_p08.py::test_p08_long_command_keepalive_policy` |
