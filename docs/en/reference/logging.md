# Logging Reference

This page describes the Gateway's log level configuration and the hot-path logging contract.

## Log files and configuration

Gateway component logs are written to `logs/gateway/agent_gateway/gateway.log` (rotating file); components are split by logger name and also produce `channel.log`, `agent_server.log`, `full.log`, and `permissions.log`.

In standalone deployments, each component file defaults to a 20 MiB rotation threshold and 20 retained archives. Set `max_bytes` and `backup_count` under `logging.gateway` to override the global rotation settings. `max_bytes` accepts 1 byte to 100 MiB. `backup_count` accepts a nonnegative integer. Set it to `0` to disable rotation. Restart the gateway to apply changes.

Archive names use the machine's local time at rotation in `<name>_YYYYMMDD_HHMMSS.log`, for example `gateway_20261222_090000.log`. Only archives matching this format count toward retention. Excess archives are removed in order of file modification time, oldest first. Existing numbered archives remain in place. Component and Runtime SDK handlers coordinate appends and rotation by locking the active log file directly. If archiving or truncation fails, the current log is kept.

When Gateway is installed together with JiuWenSwarm, the lines Gateway writes while it handles a message are written by JiuWenSwarm into its own `logs/gateway/gateway.log`. The correlation column of these lines carries the session id and the request id of the message being handled, taken from its `session_id` and `id`.

Log levels are configured in the `logging` section. Gateway first looks in its own `config-gateway.yaml`, then in the `config.yaml` it shares with JiuwenSwarm for what that file does not set; when both files hold a setting, `config-gateway.yaml` wins:

| Key | Purpose | Default |
| --- | --- | --- |
| `level` | Base level for every component | `INFO` |
| `console_level` | Console (stderr) output level | Same as `level` |
| `gateway` | Level of `logs/gateway/agent_gateway/gateway.log` | Same as `level` |
| `channel` | Level of `logs/gateway/agent_gateway/channel.log` | Same as `level` |
| `agent_server` | Level of `logs/gateway/agent_gateway/agent_server.log` | Same as `level` |
| `permissions` | Level of `logs/gateway/agent_gateway/permissions.log` | Same as `agent_server` |
| `full` | Level for the aggregate `full.log` (excludes the gateway component) | Same as `level` |

The `LOG_LEVEL` environment variable only overrides the **console** level; it does not change component log file levels.

Use `logging.gateway.level` to set the default for Gateway files and `logging.gateway.files` to override levels per file. Gateway owns its `agent_server.log` and `permissions.log`, so configure them under `logging.gateway.files`. File keys may include `.log`, as in `runtime.log` or `full.log`.

In Enterprise Edition, set the independent `permissions` level in YAML. The configured level still applies when the management plane updates other log levels.

You can save `harness` alongside the log levels. In Enterprise Edition, AgentServer reads the `harness` level from the database at startup. Gateway uses the fields in the table above for its own logs.

The two configuration templates shipped with Gateway no longer carry levels, so in a new installation changing `config.yaml` alone also governs the gateway's own logs. When an existing `config-gateway.yaml` holds these levels, they take precedence and the levels in `config.yaml` do not apply to the gateway's own logs; delete them from the `logging` section of `config-gateway.yaml` to make the logs follow `config.yaml`.

`logging.unified_dir` sets the log root. `logging.gateway.dir` can set a custom location. The path receives a `gateway` suffix unless it already ends with that directory name. Gateway reads locations from `config-gateway.yaml` first and falls back to the shared JiuwenSwarm `config.yaml`.

The Gateway Runtime SDK writes `runtime.log` in the Gateway directory. Component files use its `agent_gateway/` subdirectory. The file's level comes from the first available setting in this order: `runtime.log` in `logging.gateway.files`, `logging.gateway.level`, then `logging.level`. The default is `INFO`. The rotation settings `max_bytes` and `backup_count` each use the Gateway value, then the global value, with defaults of 20 MiB and 20 archives.

The process reads log directory settings on first use. Restart the service after changing a log directory to apply the new location.

## Hot-path logging contract

Request dispatch and streaming fan-out in the gateway run per request and per chunk. So that logging itself does not become a throughput bottleneck, logs on these paths are converged to **DEBUG**. At the default `INFO` level:

- **Still INFO**: one "Stream completed / cancelled" line per streaming task (with `total_chunks`); errors and exceptions (ERROR / EXCEPTION); southbound AgentServer send failures (WARNING); and the login-expired hint (at most once per session per 60 seconds).
- **Demoted to DEBUG**: inbound requests and dispatch, E2A direction lines (`[E2A][norm]` / `[E2A][out]`), streaming task start and per-chunk progress, `is_processing=false` follow-ups, ws registration, per-frame `send()` diagnostics, and similar.

When troubleshooting needs this detail, set `logging.gateway` to `DEBUG` in `config.yaml`. Note that `LOG_LEVEL` only affects the console and does not enable DEBUG records in component log files; DEBUG restores all hot-path logging, which is very voluminous under peak traffic — enable it only for a troubleshooting window.

In standalone deployments, `setup_gateway_logger` attaches the `agent_gateway.*`
loggers to `gateway`. The file and console levels apply to message processing,
southbound forwarding, and WebSocket modules.

## See also

- [CLI and environment variables](cli-and-environment.md)
- The logging guidance section of the [E2A protocol](e2a-protocol.md)
