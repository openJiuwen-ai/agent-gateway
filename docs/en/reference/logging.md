# Logging Reference

This page describes the Gateway's log level configuration and the hot-path logging contract.

## Log files and configuration

Gateway component logs are written to `logs/gateway/agent_gateway/gateway.log` (rotating file); components are split by logger name and also produce `channel.log`, `agent_server.log`, `full.log`, and `permissions.log`.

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

`agent_server` and `permissions` can also be written inside the `server` section. When `gateway` or `channel` is written as the section of its directory, the level goes inside that section.

In Enterprise Edition, set the independent `permissions` level in YAML. The configured level still applies when the management plane updates other log levels.

You can save `harness` alongside the log levels. In Enterprise Edition, AgentServer reads the `harness` level from the database at startup. Gateway uses the fields in the table above for its own logs.

The two configuration templates shipped with Gateway no longer carry levels, so in a new installation changing `config.yaml` alone also governs the gateway's own logs. When an existing `config-gateway.yaml` holds these levels, they take precedence and the levels in `config.yaml` do not apply to the gateway's own logs; delete them from the `logging` section of `config-gateway.yaml` to make the logs follow `config.yaml`.

The location of the logs is also set in the `logging` section: `unified_dir` is the directory of all logs, and `gateway` and `runtime` can each be a section whose `dir` is the location of that directory. The location is also read from `config-gateway.yaml` first, then from the `config.yaml` shared with JiuwenSwarm for what that file does not set. See the JiuwenSwarm log documentation for the form and the rules.

In both files, `logging.unified_dir`, `logging.gateway.dir`, and `logging.runtime.dir` accept double-quoted Windows paths such as `"D:\jiuwenswarm\logs"` and `"\\server\share\logs"`. Single quotes, forward slashes, and YAML-escaped backslashes also work.

The process reads log directory settings on first use. Restart the service after changing a log directory to apply the new location.

## Hot-path logging contract

Request dispatch and streaming fan-out in the gateway run per request and per chunk. So that logging itself does not become a throughput bottleneck, logs on these paths are converged to **DEBUG**. At the default `INFO` level:

- **Still INFO**: one "Stream completed / cancelled" line per streaming task (with `total_chunks`); errors and exceptions (ERROR / EXCEPTION); southbound AgentServer send failures (WARNING); and the login-expired hint (at most once per session per 60 seconds).
- **Demoted to DEBUG**: inbound requests and dispatch, E2A direction lines (`[E2A][norm]` / `[E2A][out]`), streaming task start and per-chunk progress, `is_processing=false` follow-ups, ws registration, per-frame `send()` diagnostics, and similar.

When troubleshooting needs this detail, set `logging.gateway` to `DEBUG` in `config.yaml`. Note that `LOG_LEVEL` only affects the console and does not enable DEBUG records in component log files; DEBUG restores all hot-path logging, which is very voluminous under peak traffic — enable it only for a troubleshooting window.

### Wiring status (standalone deployment)

`setup_gateway_logger` configures only the `gateway` logger tree. Today only
`app_gateway` uses `logging.getLogger("gateway")`; modules such as
`message_handler`, `routing/agent_client`, `web/web_connect`, and
`routing/base_ws_channel` use `getLogger(__name__)` (i.e. `agent_gateway.*`)
and are not yet attached to that tree in a standalone deployment. Therefore:

- Logs from those modules do not reach `gateway.log` or the component console;
  setting `logging.gateway` to `DEBUG` currently restores only the `app_gateway`
  hot-path detail, and the per-stream completion/cancellation INFO lines are
  likewise not visible yet.
- This wiring gap is a repository-split legacy; once it is fixed, the contract
  above applies in full. Co-installed deployments (where the mother repo's
  `setup_logger` already configures the root logger tree) are unaffected and
  can use the level contract as-is.

## See also

- [CLI and environment variables](cli-and-environment.md)
- The logging guidance section of the [E2A protocol](e2a-protocol.md)
