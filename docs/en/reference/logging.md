# Logging Reference

This page describes the Gateway's log level configuration and the hot-path logging contract.

## Log files and configuration

Gateway component logs are written to `gateway.log` (rotating file); components are split by logger name and also produce `channel.log`, `agent_server.log`, `full.log`, and `permissions.log`.

Log levels are configured in the `logging` section of `config.yaml`:

| Key | Purpose | Default |
| --- | --- | --- |
| `level` | Base level for every component | `INFO` |
| `console_level` | Console (stderr) output level | Same as `level` |
| `gateway` | Gateway component log file level | Same as `level` |
| `channel` | Channel component log file level | Same as `level` |
| `agent_server` | AgentServer component log file level | Same as `level` |
| `full` | Level for the aggregate `full.log` (excludes the gateway component) | Same as `level` |

The `LOG_LEVEL` environment variable only overrides the **console** level; it does not change component log file levels.

## Hot-path logging contract

Request dispatch and streaming fan-out in the gateway run per request and per chunk. So that logging itself does not become a throughput bottleneck, logs on these paths are converged to **DEBUG**. At the default `INFO` level:

- **Still INFO**: one "Stream completed / cancelled" line per streaming task (with `total_chunks`); errors and exceptions (ERROR / EXCEPTION); southbound AgentServer send failures (WARNING); and the login-expired hint (at most once per session per 60 seconds).
- **Demoted to DEBUG**: inbound requests and dispatch, E2A direction lines (`[E2A][norm]` / `[E2A][out]`), streaming task start and per-chunk progress, `is_processing=false` follow-ups, ws registration, per-frame `send()` diagnostics, and similar.

When troubleshooting needs this detail, set `logging.gateway` to `DEBUG` in `config.yaml`. Note that `LOG_LEVEL` only affects the console and does not enable DEBUG records in component log files; DEBUG restores all hot-path logging, which is very voluminous under peak traffic — enable it only for a troubleshooting window.

### Gateway log sources

In standalone mode, the `gateway` entry point and `agent_gateway.*` modules
share the same console and `gateway.log` handlers. The `logging.gateway`
setting controls the file level for both. If JiuwenSwarm has already configured
logging in this process, `setup_gateway_logger()` reuses that configuration by default.
Passing `log_directory` on the first call sends both Gateway log sources to
`gateway.log` in that directory. JiuwenSwarm's own logs keep their existing destinations.

## See also

- [CLI and environment variables](cli-and-environment.md)
- The logging guidance section of the [E2A protocol](e2a-protocol.md)
