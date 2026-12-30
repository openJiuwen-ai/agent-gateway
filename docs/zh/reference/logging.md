# 日志参考

本页说明 Gateway 的日志级别配置与热路径日志契约。

## 日志文件与配置

网关组件日志写入 `logs/gateway/agent_gateway/gateway.log`（滚动文件）；组件按 logger 名划分，另产出 `channel.log`、`agent_server.log`、`full.log`、`permissions.log`。

独立部署时，每个组件文件默认在 20 MiB 轮转，保留最近 20 份归档。`logging.gateway` 段的 `max_bytes` 和 `backup_count` 可以覆盖全局轮转设置。`max_bytes` 为正整数，单位是字节。`backup_count` 为非负整数，`0` 表示关闭轮转。修改后重启网关。文件轮转使用 Gateway 锁定的 Agent Core 版本所提供的 `LogManager` API。安装的 Core 缺少文件日志接口时，Gateway 组件日志输出到控制台。

归档名使用轮转时的机器本地时间，格式为 `<文件名>_YYYYMMDD_HHMMSS.log`，例如 `gateway_20261222_090000.log`。保留份数只统计符合该格式的归档，超额归档按文件修改时间从旧到新清理。已有的编号归档留在原处。组件日志和 Runtime SDK 日志直接在当前文件上协调追加和轮转。归档或截断失败时保留当前日志。

用量文件 `context_usage.jsonl` 独立轮转，使用固定的 10 MiB 阈值，最多保留 3 份编号归档（`.1` 至 `.3`）。

与 JiuWenSwarm 一起安装时，Gateway 处理消息期间写出的日志由 JiuWenSwarm 写进它的 `logs/gateway/gateway.log`。这些行的关联键一栏带有当前消息的会话 id 和请求 id，取自消息的 `session_id` 和 `id`。

日志级别在 `logging` 段配置。网关先看自己的 `config-gateway.yaml`，那里没写的再看和 JiuWenSwarm 共用的 `config.yaml`；两处都写了时以 `config-gateway.yaml` 为准：

| 键 | 作用 | 默认 |
| --- | --- | --- |
| `level` | 所有组件的基础级别 | `INFO` |
| `console_level` | 控制台（stderr）输出级别 | 同 `level` |
| `gateway` | `logs/gateway/agent_gateway/gateway.log` 的级别 | 同 `level` |
| `channel` | `logs/gateway/agent_gateway/channel.log` 的级别 | 同 `level` |
| `agent_server` | `logs/gateway/agent_gateway/agent_server.log` 的级别 | 同 `level` |
| `permissions` | `logs/gateway/agent_gateway/permissions.log` 的级别 | 同 `agent_server` |
| `full` | 汇总日志 `full.log` 的级别（不含网关组件） | 同 `level` |

环境变量 `LOG_LEVEL` 只覆盖**控制台**级别，不改变组件日志文件的级别。

使用 `logging.gateway.level` 为网关文件设置默认级别，使用 `logging.gateway.files` 覆盖单个文件的级别。这里的 `agent_server.log` 和 `permissions.log` 属于 Gateway，设置放在 `logging.gateway.files`。键可带 `.log` 后缀，例如 `runtime.log` 或 `full.log`。

同一个配置文件里，只有缺少对应的 `logging.gateway.files` 设置时，Gateway 才读取旧的文件级别。升级时，可以将 `logging.server.agent_server`、`logging.server.permissions` 和 `logging.runtime.openjiuwen_runtime` 分别移到 `logging.gateway.files` 下的 `agent_server.log`、`permissions.log` 和 `runtime.log`。同一文件的级别在两份配置中都有设置时，以 `config-gateway.yaml` 为准。

企业版的 `permissions` 独立级别在 YAML 中配置。管理面更新其他日志级别时，已配置的 `permissions` 级别继续生效。

`harness` 可以随日志级别一起保存。企业版 AgentServer 启动时读取数据库中的 `harness` 级别。Gateway 使用上表中的字段控制自身日志级别。

网关自带的两份配置模板里不再带级别，新安装时只改 `config.yaml` 就能管到网关自己的日志。已有的 `config-gateway.yaml` 里如果写着这些级别，以它为准，`config.yaml` 里的级别对网关自己的日志不起作用；把 `config-gateway.yaml` 里 `logging` 段的这些级别删掉以后，才会跟着 `config.yaml` 走。

`logging.unified_dir` 设置日志根目录，`logging.gateway.dir` 可以指定网关的自定义位置。路径末尾已有 `gateway` 时直接使用，否则补上 `gateway`。位置优先从 `config-gateway.yaml` 读取，缺省时读取和 JiuwenSwarm 共用的 `config.yaml`。

网关进程的 Runtime SDK 和 E2A 协议库日志都写到网关目录下的 `runtime.log`，组件文件在同一服务目录下的 `agent_gateway/` 子目录。同一份配置中，文件级别优先读取 `logging.gateway.files` 里的 `runtime.log`，缺省时读取旧的 `logging.runtime.openjiuwen_runtime`。如果两份配置都没有设置该文件的级别，则依次取 `logging.gateway.level` 和 `logging.level`，默认 `INFO`。轮转的 `max_bytes` 和 `backup_count` 分别优先取 `logging.gateway` 段的值，再取全局值，默认 20 MiB 和 20 份。

Core 文件处理器挂载失败时，Gateway 会尝试通过 Runtime SDK 自带的文件处理器，将这两类日志写到数据目录下的 `logs/runtime/openjiuwen_runtime.log`。这个回退文件按 Runtime SDK 自己的规则轮转。

这两个配置文件的 `logging.unified_dir`、`logging.gateway.dir` 和 `logging.runtime.dir` 都兼容双引号内的 Windows 路径，例如 `"D:\jiuwenswarm\logs"` 和 `"\\server\share\logs"`。单引号、正斜杠和按 YAML 规则转义的反斜杠写法也可以使用。

进程在首次使用时读取日志目录配置。修改目录后重启服务，新的位置才会生效。

## 热路径日志契约

网关的请求派发与流式转发是每请求 / 每 chunk 级别的热路径。为避免日志本身成为吞吐瓶颈，这些路径上的日志已收敛到 **DEBUG**。默认 `INFO` 下：

- **仍保留 INFO**：每条流式任务的「Stream 正常完成 / 被取消」一条（含 `total_chunks`）；错误与异常（ERROR / EXCEPTION）；南向 AgentServer 发送失败（WARNING）；以及登录失效提示（同一 session 60 秒内最多一条）。
- **降为 DEBUG**：请求入站与派发（`dispatch`）、E2A 出入站方向行（`[E2A][norm]` / `[E2A][out]`）、流式任务启动与逐 chunk 进度、`is_processing=false` 补发、ws 注册、`send()` 的逐帧诊断等。

排障需要这些明细时，把 `config.yaml` 中 `logging.gateway` 调为 `DEBUG`。注意 `LOG_LEVEL` 只影响控制台，不会打开组件日志文件的 DEBUG 记录；DEBUG 会恢复全部热路径日志，峰值流量下日志量很大，建议只在排障窗口临时开启。

独立部署时，`setup_gateway_logger` 将 `agent_gateway.*` 接到 `gateway`，消息处理、南向转发和 WebSocket 等模块的日志遵循同一套 Gateway 文件和控制台级别。

## 相关

- [命令行与环境变量](cli-and-environment.md)
- [E2A 协议](e2a-protocol.md) 的日志建议一节
