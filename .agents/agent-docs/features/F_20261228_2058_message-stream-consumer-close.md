---
id: F_20261228_2058_message-stream-consumer-close
title: MessageHandler 在消费中断时等待南向流关闭
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [message_handler]
files:
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_message_handler_stream_cancel.py
designs: []
design_note: 单模块收回自己消费的迭代器的关闭责任，沿用客户端异步迭代接口和异常处理约定。
---

# MessageHandler 在消费中断时等待南向流关闭

## 决策与范围

`_process_stream_impl` 保留 `send_request_stream` 返回的迭代器，消费中断时在原消费者任务内等待关闭。
正常迭代耗尽后不再尝试关闭；预处理未取得流、迭代器不提供 `aclose` 时无需清理。关闭过程中出现的普通异常只记告警，
不替换发布错误或把原取消改成失败。没有引入后台任务、逐帧检查、重试或第二套超时。

`SouthboundAgentClient` 仍负责业务流及其依赖的释放，传输实现仍负责队列和连接。未改变远端中断、完成通知、
Push 终态快照与补发条件，遵循 [出站状态帧去重规约](../specs/message_handler/S_01_processing-status-dedup.md) 的流收尾判定。
该问题与后台任务登记不同，见 [发布中断回归](../bugfix/message_handler/B_20261228_2058_message-stream-consumer-close.md)。

## 验证与限制

基于 `df081d333`，Windows、Python 3.14.0、`PYTHONUTF8=1`，`python -m pytest --no-cov -q`：

- `tests/unit_tests/gateway/` 下 662 项通过：`test_message_handler_stream_cancel`、`test_business_southbound_dispatch`、
  `extensions_v2/test_business_streams`、`test_message_handler_processing_status`、`test_issue_5448_zombie_stream_terminal_frame`、
  `test_stream_round_terminal`、`test_message_handler_background_drain`、`test_message_handler_awaiting_completion_release`、
  `test_message_handler_cron_push`、`test_message_handler_stop_clears_session_caches`、`test_message_handler_evolution`、
  `test_message_trace_pipeline`、`test_gateway_transport_trace`、`test_static_southbound_client`、`test_app_gateway_acp`、`test_agent_client`。
- `tests/integration/gateway/test_gateway_message_trace.py` 的 `test_stream_trace_waits_for_producer_and_web_writer`、
  `test_stream_trace_finishes_on_failure_or_cancellation`、`test_stream_business_delivery_without_tracing` 共 28 项通过。
- 另用本机 WebSocket 对端发送握手和首帧，保留分发流引用并在发布等待时取消。消费者返回时响应队列和请求跟踪均为零，
  迟到帧标记一个，断开后标记清零。含测试的依赖守卫基线外新增 0 处。
- 未联调真实 AgentServer 或外部扩展。中断收尾时间取决于具体流的关闭实现；不宣称远端执行已撤销。

## 2026-12-28 检视修订

`eff109530` 上的中断清理会阻塞错误投递和消费者退出，见上方故障记录。以下调整替代首次实现中
“原任务直接等待关闭、不增加任务”的决定：

- 先按原路径投递错误，再在 `finally` 中、清理请求跟踪之前等待关流。正常耗尽和未取得流时不创建任务；
  每个中断的流只增加一次关闭任务，不增加逐帧工作。
- 使用 `asyncio.wait` 复用停机排空的 5 秒预算。`wait_for` 取消后仍会等待被取消方，不能覆盖扩展吞掉取消的情况。
  超时告警；超时或消费者再次被取消时，尚未完成的关闭任务转交现有后台登记并请求取消，结束后注销，
  迟到的普通异常仍记录请求 ID。上限针对单个消费者的关流等待，不是整个停机流程或远端执行的时限。

同一组 16 个单测文件（含新增的 3 个场景）665 项通过，以上 3 组流式集成测试 28 项通过。
Windows / Python 3.14.0，使用 `uv sync --frozen --extra test --no-install-project` 隔离环境，
agent-core `4b98e7482`、agent-protocol `3d70ab8a9`。旧环境缺少 `openjiuwen.core.extension.conflicts`；
隔离环境首次导入 `pysbd` 的无效转义警告被 pytest 提升为错误，单独导入 `pysbd` 后按原配置复跑通过。
未修改依赖或告警过滤规则，未跑全仓及外部服务。
