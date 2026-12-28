# CLI and Environment Reference

This page lists the `agent-gateway` command-line options, environment variables, configuration file, and runtime directories.

## CLI options

Entry points: `agent-gateway` (gateway + channels) and `agent-gateway-acp` (ACP bridge).

| Option | Default | Description |
| --- | --- | --- |
| `-u, --agent-server-url <URL>` | Built from `AGENT_SERVER_URL` or HOST/PORT | Downstream AgentServer WebSocket URL, highest priority |
| `-H, --host <HOST>` | `WEB_HOST` or `127.0.0.1` | WebChannel bind host |
| `-p, --port <PORT>` | `WEB_PORT` or `19000` | WebChannel bind port |
| `--web-path <PATH>` | `WEB_PATH` or `/ws` | WebChannel WebSocket path |
| `--name <name>` | none | Start a named instance from `instances.yaml` |
| `--dotenv <path>` | none | Load environment variables from the given `.env` at startup (startup phase only) |
| `-h, --help` | none | Show help and exit |

## Environment variables

### Downstream AgentServer

| Variable | Default | Description |
| --- | --- | --- |
| `AGENT_SERVER_URL` | unset | Downstream WebSocket URL, highest priority |
| `AGENT_SERVER_HOST` | `127.0.0.1` | Used to build `ws://host:port` when the URL is unset |
| `AGENT_SERVER_PORT` / `AGENT_PORT` | `18092` | Downstream port |
| `AGENT_CONNECT_RETRY` | `20` | Downstream connection retries; forced to at least `240` (about 60s) when targeting a loopback address (`127.0.0.1` / `localhost` / `::1`) |
| `AGENT_CONNECT_RETRY_INTERVAL` | `3` | Retry interval ceiling in seconds; loopback addresses back off exponentially from 0.05s up to 0.25s |

### Upstream entry points

AG-UI is enabled by default on WebChannel and accepts any origin by default. Set `AGENT_GATEWAY_ENABLE_ORIGIN_CHECK=1` to apply the WebSocket origin policy to both preflight and run requests at `/api/ag-ui/run`. List permitted hostnames in `AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS`, separated by commas. Include `none` to permit requests without an Origin header. Rejected requests return HTTP 403 with `ORIGIN_NOT_ALLOWED`.

With origin checks off and no authentication configured, any webpage that can reach Gateway can invoke the agent anonymously and read its SSE responses. Configure authentication in production. Use the shared origin check or a reverse proxy to restrict browser origins as needed. Require valid credentials when exposing the endpoint to public or untrusted networks.

WebChannel binds to `--host` or `WEB_HOST`. Dynamic ports use `channels.web_proxy.listen_host`. When Web TLS is enabled, Gateway opens no additional plaintext listener. AgentOS deployment scripts set both addresses to `127.0.0.1` for HTTPS/WSS access through Nginx. Deployments without certificates keep their existing HTTP/WS settings.

| Variable | Default | Description |
| --- | --- | --- |
| `WEB_HOST` | `127.0.0.1` | WebChannel bind host |
| `WEB_PORT` | `19000` | WebChannel port |
| `WEB_PATH` | `/ws` | WebChannel WebSocket path |
| `WEB_WS_PERMESSAGE_DEFLATE` | Off | Enable permessage-deflate frame compression on the gateway WebSocket. Compression zlib-compresses every frame; on loopback / LAN deployments the CPU cost outweighs the bandwidth saving, so it is off by default. Public-network deployments can set it to `1` to enable |
| `GATEWAY_HOST` | `127.0.0.1` | TUI route bind host |
| `GATEWAY_PORT` | `19001` | TUI route port; a fixed default, assign a distinct port when running several instances on one host |
| `GATEWAY_URL` | unset | Gateway public URL used by some extensions |
| `AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS` | On | Whether the Web (`/ws`), ACP (`/acp`) and TUI (`/tui`) entry points forward methods the Gateway has not registered to AgentServer under their original name. AgentServer owns the method set; the Gateway only blocks reserved prefixes, enterprise write-protected methods and personal-edition team-control methods. Set to `0` / `false` / `no` / `off` to restore the strict "static allowlist only" mode for staged rollout and rollback |
| `A2A_SERVER_ENABLED` | disabled | Set to `1` / `true` to enable A2A ingress |
| `A2A_SERVER_HOST` | `127.0.0.1` | A2A bind host |
| `A2A_SERVER_PORT` | `19100` | A2A port |
| `A2A_SERVER_PATH` | `/a2a` | A2A RPC path |
| `A2A_SERVER_CARD_PATH` | `/.well-known/agent-card.json` | Agent Card path |
| `A2A_SERVER_EXTENDED_CARD_PATH` | `/agent/authenticatedExtendedCard` | Extended Agent Card path |
| `A2A_SERVER_PROTOCOL_VERSION` | `1.0.0` | A2A protocol version |
| `A2A_SERVER_REQUEST_TIMEOUT_SEC` | `600` | Idle timeout in seconds while waiting for messages of one A2A request; every non-terminal message restarts the countdown and the task ends as failed on timeout. Invalid or non-positive values fall back to the default |

#### AG-UI shared threads

WebChannel selects thread storage automatically at startup. Personal keeps the original `agent/.checkpoint/ag_ui.sqlite3` file. Standalone Enterprise uses that file when Gateway uses SQLite and reuses the Gateway database when configured for MariaDB or PostgreSQL. If the deployment requires shared storage, WebChannel rejects SQLite before listening.

Install the Enterprise dependencies with `uv sync --extra enterprise`. Point every replica of the same Gateway at the same writable database and schema. Use `GATEWAY_DB_TYPE=mysql` for MariaDB or `GATEWAY_DB_TYPE=postgresql` for PostgreSQL. Shared storage is mandatory if `gateway.deployment_mode` or `DEPLOYMENT_MODE` declares `distributed` or `active-standby`, or if `GATEWAY_REPLICAS` exceeds one. These modes still require the shared database with one Pod or a degraded Redis connection. WebChannel checks both AG-UI tables and primary keys before listening. Database failures never trigger a fallback to local storage.

Before the first cutover, drain requests and back up each original `agent/.checkpoint/ag_ui.sqlite3` file. Migrate and verify active conversations, outstanding approvals and run records separately. Keep old and new backends from serving the same threads concurrently. Once the shared database receives writes, use only a compatible image for rollback.

After `RUN_FINISHED`, another replica can continue with the same thread and a new run ID. Running SSE connections cannot move between replicas. An unknown outcome keeps the claim until it can be reconciled. A storage failure returns HTTP 503 before streaming or `RUN_ERROR` during streaming when possible. If the first Runtime lookup fails before any host dispatch, Gateway releases the thread before sending `RUN_ERROR` and preserves pending tool results for a new run ID. If a claim times out after commit, Gateway checks ownership and the original snapshot before releasing the thread. Committed run IDs remain reserved. Verify any uncertain execution before retrying.

If a claim commits but Gateway loses the reply and cannot verify ownership, the request returns `503 STORE_UNAVAILABLE` without dispatching to the host. The shared database retains the claim across Gateway restarts. A new run ID on the same thread may receive `409 THREAD_BUSY`. Use `owner_pod`, `active_request_id` and `claimed_at` to check the host's execution records. Claims do not expire automatically.

When both `JIUWENSWARM_EDITION=enterprise` and `GATEWAY_AGENT_CLIENT_MODE=runtime` are set, send a current platform Bearer token, `X-Group-Id` and `X-Bot-Id` on each POST, including tool results. Users without an organization explicitly select `__none__`. Same-origin clients can send the `openjiuwen_user_access_token` cookie with JSON when Authorization is absent. Preflight additionally accepts these scope headers and optional `X-User-Id`. The platform session determines the user. Header, query and top-level body declarations must agree.

Gateway checks top-level `user_id`, `group_id` and `bot_id` in the original body, then removes them and the untrusted `gateway_id` before validating `RunAgentInput`. Fields with these names inside `state` or `forwardedProps` remain application data and cannot override the verified routing identity.

WebChannel verifies membership, instance access and Agent execution access before claiming the thread. HTTP 401, 403 or 503 at this step leaves the pending batch and run ID untouched. The same group, bot and user can resume after a token refresh. Other scopes cannot resume that thread. User-only and anonymous records are never consulted in Enterprise runtime mode. Other modes retain their existing handshake and storage keys.

### Workspace and runtime

| Variable | Default | Description |
| --- | --- | --- |
| `AGENT_GATEWAY_HOME` | user home | User home; the instance root is `.jiuwenswarm` under it. |
| `AGENT_GATEWAY_DATA_DIR` | unset | Directly sets the instance root; takes priority over `AGENT_GATEWAY_HOME`. |
| `AGENT_GATEWAY_RUNTIME_WORKSPACE_READY` | unset | Internal marker; set by parent processes such as the desktop app to skip duplicate workspace initialization |
| `JIUWEN_HARMONY_RUNTIME` | unset | The HarmonyOS launcher sets this to `1` before starting the process. It must enforce one instance per workspace and serialize config initialization. Keep this flag out of `.env`. |
| `AGENT_GATEWAY_CONFIG_DIR` | unset | Gateway config directory for `config-gateway.yaml`. Relative paths resolve against the default config directory. Set before starting Gateway. |
| `BROWSER_PROFILE_NAME` | `jiuwenclaw` | Profile name for browser-related features |

### Health check / heartbeat

| Variable | Default | Description |
| --- | --- | --- |
| `HEALTH_CHECK_INTERVAL` / `HEARTBEAT_INTERVAL` | `health_check.every` from `config-gateway.yaml`, else `60` | Check interval in seconds |
| `HEALTH_CHECK_TIMEOUT` | unset | Timeout per check in seconds |
| `HEALTH_CHECK_RELAY_CHANNEL_ID` / `HEARTBEAT_RELAY_CHANNEL_ID` | `health_check.target` from `config-gateway.yaml`, else `web` | Channel that receives the result |

### Compatibility

For existing deployments, Gateway still reads the legacy variable names; new deployments should use `AGENT_GATEWAY_*`.

- When both names are set to different values, path variables fail at startup; other variables use the new name and log one warning. Blank values count as unset and fall back to the next name.
- When deployed together with the JiuwenSwarm AgentServer, make sure both sides use the same data directory, file download secret, and other shared values.
- When deployed with another harness, set Gateway's data directory explicitly with `AGENT_GATEWAY_DATA_DIR`. Set any `JIUWENSWARM_*` variables the harness itself uses (for example `JIUWENSWARM_DATA_DIR`, which agent-core reads) only for the harness process, not for Gateway.
- JWS-specific variables that Gateway injects into the AgentServer keep their original names.

`.env.example` at the repository root is a reference for a standalone deployment or another harness, not the JiuwenSwarm `.env` template. To make it effective, copy it to `<data root>/config/.env` (default `~/.jiuwenswarm/config/.env`) or start Gateway with `--dotenv <path>`; exporting the variables also works. For the personal edition the location follows `AGENT_GATEWAY_DATA_DIR` / `AGENT_GATEWAY_HOME`, not `AGENT_GATEWAY_CONFIG_DIR`. AgentOS deployments load `<workspace>/config/.env`, shared with the AgentServer. JiuwenSwarm deployments should use JiuwenSwarm's own `.env.template` and launcher.

## Configuration file

Gateway reads `<root>/config/config-gateway.yaml` by default. AgentServer uses a separate `config.yaml` file.

Use `AGENT_GATEWAY_CONFIG_DIR` to select a dedicated config directory. Gateway still reads `logging.yaml` from the default config directory.

Set this variable before the Gateway process starts (a systemd drop-in, the launch command, or an early `--dotenv`). `agent_gateway.common.config` binds the config path at import time, so changing the variable while the process runs is not supported and can make reads and writes disagree.

When the config file is missing, Gateway reads the bundled `config.yaml` template. A standalone start installs this template only if the file is missing. If the managed HarmonyOS sandbox rejects hard links, Gateway checks the destination again before moving the completed temporary file into place. The launcher must allow only one process to initialize this file at a time.

The following example shows common settings.

```yaml
channels: {}          # Only IM channels present here are initialized
health_check:
  every: 60           # Health check interval in seconds
  target: web         # Channel that receives the result
```

## Runtime directories

| Path | Content |
| --- | --- |
| `<root>/config/config-gateway.yaml` | Gateway / channel configuration |
| `<root>/profile/agent/sessions/` | Session data (written by the AgentServer) |
| `<root>/logs/gateway/` | Logs of the gateway process; the gateway package's own log handlers write under `logs/gateway/agent_gateway/` |
| `<root>/.gateway.lock` | Gateway process metadata. Desktop deployments hold an OS lock on `.gateway.lock.lock`. The HarmonyOS launcher enforces single-instance execution in managed mode. |
| `<root>/profile/gateway/cron/cron_jobs.json` | Cron job store (maintained by the gateway) |

`<root>` is `AGENT_GATEWAY_DATA_DIR` when set, otherwise `AGENT_GATEWAY_HOME/.jiuwenswarm`.

Enterprise deployments mount only `<root>/profile/` on shared PVC/NFS storage; system
paths such as `config/`, `logs/`, `auth/`, and `runtime/` stay in the flat data root and
remain Pod-local. Do not mount the entire data root. Personal deployments use the same
paths as ordinary directories. Runtime logs, including `context_usage.jsonl`, belong in
`logs/gateway/` and are collected through stdout in enterprise deployments.

On upgrade from the earlier flat layout, known durable business directories are moved
under `profile/`; their former paths are kept as symlinks when the platform permits.
System directories and existing logs remain in place; logs are neither moved nor linked. The unreleased intermediate `domain/infra` layout is not a supported upgrade path.

## Exit behavior

| Scenario | Behavior |
| --- | --- |
| Workspace lock already held | Prints `[App] Another Gateway is already serving this workspace` and exits non-zero |
| `--name` instance missing or workspace absent | Fails before startup with a non-zero exit |
| `Ctrl+C` | Shuts down WebChannel, channels, and background tasks, then exits |

---

## Navigation

- [Documentation home](../../README.md)
- [Quick Start](../tutorial/01-quick-start.md)
- [Multiple instances](../how-to/run-multiple-instances.md)

## Native ADX ingress in Runtime mode

Set these variables with `GATEWAY_AGENT_CLIENT_MODE=runtime` and restart Gateway. Each process uses one tenant and one AgentServer port.

| Variable | Meaning |
|---|---|
| `GATEWAY_RUNTIME_ADX_ENABLED` | Unset or blank values disable ADX. Set true to enable. |
| `GATEWAY_RUNTIME_ADX_INGRESS_URL` | Required when enabled. Trusted HTTPS origin such as `https://ingress.example.org`, optionally with an ingress port. |
| `GATEWAY_RUNTIME_ADX_AGENT_PORT` | AgentServer HTTP port inside the sandbox. Defaults to 8766. |
| `GATEWAY_RUNTIME_ADX_INGRESS_KEY` | Required when enabled. Inject the tenant ingress key through a secret manager. |

Runtime must return `{origin}/{pod_id}/{agent_port}/api/v1/events/stream`. Gateway sends X-Auth only to validated instances. Runtime control requests and routeless operations omit the key. The HTTP client must trust the ingress certificate. Enforced link mTLS is incompatible with this mode.

These settings apply only to delegated Runtime routing. Static HTTP and the managed `adx_router` client ignore them. Explicit management broadcasts use full instance addresses and exclude the default routeless address. If you set `JIUWENSWARM_AGENT_RPC_TOKEN`, configure matching service credentials on Gateway and the target AgentServer.

For routeless calls such as `initialize` and `agent.reload_config`, set `GATEWAY_RUNTIME_DEFAULT_HTTP_BASE` to a directly reachable AgentServer HTTP endpoint. The ADX ingress origin lacks the instance path, and these calls omit the ingress key.
