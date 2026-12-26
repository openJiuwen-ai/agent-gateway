# 日志参考

本页说明 Gateway 的日志级别配置与热路径日志契约。

## 日志文件与配置

网关组件日志写入 `gateway.log`（滚动文件）；组件按 logger 名划分，另产出 `channel.log`、`agent_server.log`、`full.log`、`permissions.log`。

日志级别在 `config.yaml` 的 `logging` 段配置：

| 键 | 作用 | 默认 |
| --- | --- | --- |
| `level` | 所有组件的基础级别 | `INFO` |
| `console_level` | 控制台（stderr）输出级别 | 同 `level` |
| `gateway` | 网关组件日志文件级别 | 同 `level` |
| `channel` | 渠道组件日志文件级别 | 同 `level` |
| `agent_server` | AgentServer 组件日志文件级别 | 同 `level` |
| `full` | 汇总日志 `full.log` 的级别（不含网关组件） | 同 `level` |

环境变量 `LOG_LEVEL` 只覆盖**控制台**级别，不改变组件日志文件的级别。

## 热路径日志契约

网关的请求派发与流式转发是每请求 / 每 chunk 级别的热路径。为避免日志本身成为吞吐瓶颈，这些路径上的日志已收敛到 **DEBUG**。默认 `INFO` 下：

- **仍保留 INFO**：每条流式任务的「Stream 正常完成 / 被取消」一条（含 `total_chunks`）；错误与异常（ERROR / EXCEPTION）；南向 AgentServer 发送失败（WARNING）；以及登录失效提示（同一 session 60 秒内最多一条）。
- **降为 DEBUG**：请求入站与派发（`dispatch`）、E2A 出入站方向行（`[E2A][norm]` / `[E2A][out]`）、流式任务启动与逐 chunk 进度、`is_processing=false` 补发、ws 注册、`send()` 的逐帧诊断等。

排障需要这些明细时，把 `config.yaml` 中 `logging.gateway` 调为 `DEBUG`。注意 `LOG_LEVEL` 只影响控制台，不会打开组件日志文件的 DEBUG 记录；DEBUG 会恢复全部热路径日志，峰值流量下日志量很大，建议只在排障窗口临时开启。

### 网关日志的来源

独立启动时，入口的 `gateway` 日志与 `agent_gateway.*` 模块日志共用
`gateway.log` 和控制台输出。两者的文件级别都由 `logging.gateway` 控制。
如果 JiuwenSwarm 已经在同一进程中初始化了日志，默认调用 `setup_gateway_logger()`
会复用它的配置。首次调用时若显式传入 `log_directory`，两类网关日志都会写入
指定目录下的 `gateway.log`，JiuwenSwarm 自身的日志仍按原配置输出。

## 相关

- [命令行与环境变量](cli-and-environment.md)
- [E2A 协议](e2a-protocol.md) 的日志建议一节
