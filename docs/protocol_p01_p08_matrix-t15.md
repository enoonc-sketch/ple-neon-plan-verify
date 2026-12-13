# PLE Rev 4.0 §7.4 协议契约验收对照表（P-01 至 P-08）

| 用例编号 | 场景名称 | 注入条件 | 预期结果 | 对应实现 (`ple/protocol/p01_p08_guards.py`) | 对应测试 (`tests/test_protocol_contract.py`) |
|---|---|---|---|---|---|
| **P-01** | 正常 task 首帧 | 发送 `type="task"`, `protocol=1`, 完整 `session_id`/`instruction`/`timeout_s` | 正确解析 `TaskContext`，协议版本为 1，会话正常建立 | `validate_task_frame`, `TaskContext` | `test_p01_valid_initial_task_frame` |
| **P-02** | 非法协议版本 (`protocol != 1`) | 首帧 `protocol=2` | 抛出 `ProtocolVersionError`，记录不支持的协议版本并拒绝后续非法请求 | `validate_task_frame` | `test_p02_reject_unsupported_protocol_version` |
| **P-03** | 请求结果乱序返回 | 并发注册 `req-1` 与 `req-2`，响应按 `req-2` → `req-1` 乱序返回 | `InFlightRouter` 严格按 `request_id` 路由，双方 Future 收到各自对应结果 | `InFlightRouter.register` / `resolve` | `test_p03_out_of_order_inflight_routing` |
| **P-04** | `exec` 超时 | `exec` 返回 `exit_code=124` 与 `timed_out=True` | 抛出 `ToolTimeoutError` 标记工具超时，供上层有限重试或重规划 | `check_exec_timeout` | `test_p04_exec_timeout_exit_124_and_timed_out_flag` |
| **P-05** | `read_file` 截断 | `read_file` 首段返回 `truncated=True`，次段返回 `truncated=False` | 不将截断文本视为完整文件，自动分段读取拼接完整内容 | `read_full_file_guarded` | `test_p05_read_file_truncated_paginates_to_complete` |
| **P-06** | 收到 `cancel` | 触发 `handle_cancel()` 后取消在途请求并尝试注册新请求 | 停止新请求（抛出 `asyncio.CancelledError`），在允许窗口内走收尾 `done` | `InFlightRouter.handle_cancel` / `register` | `test_p06_cancel_blocks_new_requests_and_cancels_inflight` |
| **P-07** | 超 16 MiB 帧或畸形 JSON | 发送含 `NaN` 不可严格序列化对象或超过 `16 MiB` 负载 | 发送前本地抛出 `ProtocolFrameError` 拦截，不向 evaluator 推出协议错误 | `encode_guarded_frame` | `test_p07_intercept_oversized_frame_and_invalid_json_locally` |
| **P-08** | 长命令 keepalive 保护 | 长命令 `command_timeout_s=600.0` 下配置 WebSocket keepalive 参数 | `ping_interval=20s` 与 `ping_timeout`（60–180 s）与命令超时解耦，防误断 | `websocket_keepalive_kwargs` | `test_p08_long_command_keepalive_decouples_ping_timeout` |
