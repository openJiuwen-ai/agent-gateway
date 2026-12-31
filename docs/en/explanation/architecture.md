# Architecture

This page explains the role, data flow, module layout, and key design decisions of Agent Gateway.

## Role

The system uses a split deployment: **Gateway + AgentServer**.

- **Gateway**: the access layer for clients and IM platforms. It handles multi-channel access, request normalization, routing, session binding, cron scheduling, heartbeat, and health checks.
- **AgentServer**: the execution layer. It runs the agent loop, model calls, workspace I/O, tool sandboxing, and file persistence.

The gateway is stateless with respect to agent execution: everything that touches the workspace, model credentials, or the tool sandbox is executed by the AgentServer.

## Data flow

```text
 Web UI / TUI / ACP / IM channels
              │  WebSocket frames, IM events, etc.
              ▼
     Agent Gateway
       ├─ MessageHandler + ChannelManager
       ├─ WebChannel (uvicorn) / TUI route
       ├─ Cron scheduler · heartbeat · health check
       └─ southbound
           ├─ WebSocket → AgentServer at a fixed address or in an ADX sandbox
           └─ HTTP/SSE  → AgentServer Pod selected by Runtime
```

A typical request path:

1. A channel receives the raw message (WebSocket frame, IM platform event, and so on).
2. The gateway normalizes it into unified E2A request fields (`user_id`, `message_id`, `params`, session info, and so on).
3. `MessageHandler` parses commands and routing information; `ChannelManager` keeps channel and session bindings.
4. `MessageHandler` passes the request to the southbound client selected at startup. The client resolves the target and uses the corresponding connection to exchange messages.
5. The gateway projects the response back to the originating channel (WebSocket events, IM messages, ACP/A2A responses, and so on).

See the [E2A protocol reference](../reference/e2a-protocol.md) for field definitions.

## Trace a streaming chat request

For `chat.send`, start in `southbound/orchestration/` to see **which instance handles the request**.
The client calls `control/` as needed to read an address, manage a sandbox, or ask Runtime for a route.
To check **whether Gateway sent the message**, follow the connection in `southbound/data/`.

**Client selection at startup.** [application/services.py](../../../agent_gateway/application/services.py) calls
[assemble_client](../../../agent_gateway/southbound/orchestration/assembly.py) and passes the resulting client to `MessageHandler`.
[mode.py](../../../agent_gateway/southbound/orchestration/mode.py) decides whether to use an extension client or build a fixed client.
With `GATEWAY_AGENT_CLIENT_MODE=runtime`, startup fails if no valid Runtime client is available.

**Dispatch.** Start at `self.agent_client.send_request_stream(env)` in
[MessageHandler._process_stream_impl](../../../agent_gateway/message_handler/message_handler.py).
If your editor takes you to the abstract method on `AgentServerClient`, look for
[SouthboundAgentClient.send_request_stream](../../../agent_gateway/southbound/client.py) in the same file.
All three paths go through `gateway.southbound_dispatch`. An extension can return a result or reject the request
without invoking the default send. On the default streaming path, `_execute_dispatch_native` calls
`_send_request_stream_native` on the selected client.

| Deployment | Where to follow the request | Target and transport |
| --- | --- | --- |
| Personal or direct enterprise | `StaticAgentClient` in [static/client.py](../../../agent_gateway/southbound/orchestration/static/client.py) | `StaticRouter` resolves the fixed address. `StaticWebSocketTransport` reuses its WebSocket. |
| ADX appliance | `AdxRouterClient` inherits the send methods from `ManagedRouter` in [managed/router.py](../../../agent_gateway/southbound/orchestration/managed/router.py) | `_resolve_agent` acquires an instance. `_get_ws_client` gets a connection by sandbox ID. The client syncs channel settings if needed before sending the chat request. |
| Enterprise with Runtime routing | `RuntimeRoutedAgentClient` inherits the send methods from `DelegatedRouter` in [delegated/router.py](../../../agent_gateway/southbound/orchestration/delegated/router.py) | `_route_with_retry` gets a Pod address from Runtime. `_stream_with_touch` keeps the binding alive while Gateway sends HTTP directly to the Pod and reads SSE. |

**Network I/O.** For WebSocket, check `ws.send` in `WebSocketConnection._send_wire_payload` in
[websocket.py](../../../agent_gateway/southbound/data/websocket.py). ADX may send channel settings first.
Check `method` and `request_id` to distinguish the two writes. For Runtime, check `http.stream` in
`HttpSseConnection.send_request_stream` in [http_sse.py](../../../agent_gateway/southbound/data/http_sse.py).
After reaching the write call, check for exceptions and inspect the response to confirm success.

**Completion and cancellation.** The shared dispatch method calls
[ManagedStream._finish()](../../../agent_gateway/extensions_v2/business_streams.py) in `finally` to close the source stream.
Closing a local stream and sending `chat.interrupt` to AgentServer are separate operations.

- For fixed and ADX targets, `WebSocketConnection._request_exchange` removes the request's response queue. The connection can serve other requests.
- For ADX, `ManagedRouter` also releases the active reference in `finally` using `expected_agent_id`. The sandbox can serve other requests.
- For Runtime, `_stream_with_touch` removes the stream record and releases its keepalive reference. Background Team tasks can still hold session affinity.

## Modules

| Module | Responsibility |
| --- | --- |
| `app_gateway.py`, `startup/`, `application/`, `transport/` | Process entry point, composition root, staged startup/shutdown orchestration, and uvicorn listener management |
| `channel_manager/`, `im_pipeline/`, `message_handler/` | Northbound channel registration and lazy loading (`web/`, `tui/`, `im_platforms/`, `protocol/`), IM inbound/outbound media pipeline, command and session handling |
| `routing/`, `southbound/` | E2A forwarding, session and route bindings, southbound transport/orchestration (Static / Managed / Delegated), and internal contracts |
| `cron/`, `heartbeat/`, `health_check/`, `config_poll/`, `hooks/`, `runtime/` | Cron job persistence and scheduling, heartbeat and health checks, config polling, lifecycle hooks, and shared runtime models |
| `storage/`, `storage_assembly/`, `config/` | Persistent / Ephemeral storage abstraction, edition-aware storage assembly, and configuration repositories |
| `auth/`, `enterprise/` | Unified authentication gates and session credentials, enterprise control/data plane, and the `is_enterprise()` boundary |
| `extensions/`, `extensions_v2/` | V1 profile extensions (AgentOS, ADX, and so on) and V2 extension runtime with WebUI host bridges |
| `common/`, `resources/` | Stateless shared utilities (environment registry, config loading, logging, TLS, secret persistence) and packaged static resources |

## Startup sequence

1. Parse `--dotenv` and environment variables and prepare the workspace and default config as needed.
2. Read `config-gateway.yaml` and parse `channels` and `health_check`.
3. Acquire the workspace lock. In managed HarmonyOS deployments the launcher enforces single-instance execution and Gateway only records process metadata.
4. Assemble and start the southbound client. Fixed clients connect over WebSocket and retry according to `AGENT_CONNECT_RETRY`. ADX and Runtime clients can start before connecting to any user's sandbox or Pod.
5. Start the cron scheduler, heartbeat and health checks, WebChannel, and the TUI route.
6. Lazily load IM channels and their dependencies for entries present under `channels`.

## Outbound target model

For ordinary targeted delivery, interactive channels (Web / TUI / ACP) check **request >
connection > session** and stop at the first open connection. Explicit broadcasts and team
fan-out have separate policies. Web team events check `RoutingTarget` first, while responses
check the request connection first.

| Target class | Authoritative source |
| --- | --- |
| Request | Web `metadata.ws_id`, TUI request-correlation entries, ACP request contexts |
| Connection | physical connection ids such as `routing_target.delivery.ws_id` |
| Session | open connections of the session id / routing key |

The resolution outcome is read-only and used only for diagnostic logs and test
assertions; it does not change the return contract of `channel.send` /
`dispatch_to_session`:

- `delivered`: the channel sent the frame to the resolved recipients.
- `no_target`: no candidate could be resolved.
- `ambiguous`: several incompatible candidates at one level; **never delivered**, none is picked arbitrarily.
- `disconnected`: the original target disconnected and no eligible replacement was found.

Invariants:

- When a request target is gone, an A4P rebind or a reconnect successor for the same subject and session takes priority. The grace period limits when a successor can claim the request, not how long it can receive output while connected to that session.
- Without an explicit team target or a successor, Web sends a background heartbeat event only to a single matching WebSocket. Zero or multiple matches mean no delivery. Other responses and events can reach session subscribers filtered by frame identity only while the session has an active deferred round registration. An ordinary disconnect never triggers a session broadcast.
- No level may fall back across users or across sessions.
- Session-less broadcast is allowed only for explicit policies (cron push, cron status, health-check relay, proactive notification) and is never the fallback of a failed resolution.

## Scenario baseline

`channel_manager/catalog.py` is the single source of channel facts (pure data), and the
repo tool `scripts/northbound_support_matrix.py` builds a read-only scenario view on top
of it: the current scenario is derived from `JIUWENSWARM_RUNTIME_PROFILE` /
`JIUWENSWARM_EDITION` (AgentOS first, then enterprise, otherwise personal), and each
family gets a support state plus the normalization progress of the first refactor round.

The tool is not shipped with the package, imports no channel implementation and triggers
no assembly or start/stop; being listed in the catalog does not mean a scenario is fully
supported, and restricted combinations (IM under AgentOS, proxy channels under
personal/enterprise, plain A2A under enterprise) keep an explicit state. See the
[northbound channel support matrix](../reference/northbound-support-matrix.md).

### Enterprise Runtime client

With `GATEWAY_AGENT_CLIENT_MODE=runtime`, the Runtime extension still constructs
[`RuntimeRoutedAgentClient`](../../../agent_gateway/extensions/runtime_management_extension/runtime_routed_client.py).
It supplies authorization, envelope preparation, the HTTP client factory and link settings.
Follow unary and streaming requests in its parent class,
[`DelegatedAgentClient`](../../../agent_gateway/southbound/orchestration/delegated/client.py).

Follow `_send_routed_unary` for unary requests such as `session.list` or `_send_request_stream_native`
for streaming chat. Both enter
[`DelegatedRouter.resolve`](../../../agent_gateway/southbound/orchestration/delegated/router.py).
It implements [RoutePolicy](../../../agent_gateway/southbound/orchestration/route_policy.py) by returning a
Pod URL and route ID for one send attempt. The deadline in `lookup` covers only the Runtime query and its
retries. It ends before push setup and HTTP delivery.

The client decides whether it can safely resend the request. It can select a target again once, keeping
the original business request ID. For unary calls, it renews the route after receiving the response and
rebinds the session after creation if needed. Each streaming attempt stays inside `resolve` throughout
iteration. Once the client delivers a chunk, it never resends that request. At stream end it renews the
last route it successfully selected. If a new lookup fails after selecting Pod A, it still renews A's route.
`_stream_with_touch` manages periodic renewal while the stream is active.

Runtime creates and reclaims Pods. Interrupts and affinity recovery call `lookup` directly. Interrupts
try Pods still streaming for the session first. Tool replies go only to the Pod that initiated the call.

If you used `delegated.router.DelegatedRouter` to send requests, switch to `delegated.client.DelegatedAgentClient`.
The new `DelegatedRouter` only selects targets and has no send methods. Keep using `delegated.client` for log filters.

### Fixed WebSocket connections

When Runtime is not selected and no extension supplies a southbound client, both editions use
`StaticAgentClient` to connect to the configured AgentServer. Each enterprise direct request
now passes through `gateway.southbound_dispatch` once, including streaming requests. Check
extension matching rules before upgrading. Existing handlers can now rewrite, handle or reject this traffic.

Before sending, the enterprise client replaces any supplied expert packages with the current
bot's bindings or an empty list. Handling or rejecting a request skips the default lookup and send.
Enterprise direct connections support reconnection without sharing local directories or restarting
the AgentServer process.

To check the fixed target and its origin, follow `_resolved_target` in [static/client.py](../../../agent_gateway/southbound/orchestration/static/client.py)
to `StaticRouter.resolve` in [static/router.py](../../../agent_gateway/southbound/orchestration/static/router.py).
`StaticRouter` explicitly inherits [RoutePolicy](../../../agent_gateway/southbound/orchestration/route_policy.py)
with `RouteRequest` as input and `RouteSelection` as the result.
The client keeps the `async with` block open until the unary request finishes or the response stream closes.
In the personal edition, [static/recovery.py](../../../agent_gateway/southbound/orchestration/static/recovery.py) handles terminal instance failures when a `restart_agentserver` callback is configured.
Each recovery attempt requests at most one restart. The client rejects new requests until the replacement is ready and does not replay them afterward.

### Upgrading extensions and choosing a client

[mode.py](../../../agent_gateway/southbound/orchestration/mode.py) reads the client mode and validates configuration and extension registration.
To trace client selection, start at `assemble_client` in [assembly.py](../../../agent_gateway/southbound/orchestration/assembly.py).
It calls `resolve_agent_server_client` in the same module to prefer the registered extension's client and invoke `websocket_factory` only for built-in direct connections.
Explicit `runtime` mode fails startup if no valid Runtime client is available.

The forwarding module `agent_gateway.southbound.orchestration.client` has been removed. In extensions and tests,
import `assemble_client` from `agent_gateway.southbound.orchestration.assembly` and `SouthboundAgentClient`
from [`agent_gateway.southbound.client`](../../../agent_gateway/southbound/client.py).

`WebSocketAgentServerClient` has been removed from `agent_gateway` and `agent_gateway.routing.agent_client`.
Check imports, constructors and subclasses in extensions, scripts and tests before upgrading.

- For transport alone, use `agent_gateway.southbound.data.websocket.WebSocketConnection`. It provides no business dispatch or enterprise expert package preparation.
- If an extension returns a fixed-target client from `get_client()`, set `shared_directory_layout=True` only when both ends share the same single-user directory. Sharing defaults to off.

The example below assumes the extension knows the AgentServer URL at construction time. The `uri` string must
match the URL Gateway uses at startup exactly. Even a trailing slash difference causes `StaticAgentClient.connect()`
to raise `ValueError`. Gateway retries the connection and fails to start when it exhausts the retry budget.

The Gateway CLI uses `--agent-server-url` first, then `AGENT_SERVER_URL`, then builds `ws://host:port`.
The host comes from `AGENT_SERVER_HOST` and defaults to `127.0.0.1`. The port comes from `AGENT_SERVER_PORT`,
then `AGENT_PORT`, and defaults to `18092`.

```python
from agent_gateway.southbound.orchestration.assembly import resolve_envelope_preparer
from agent_gateway.southbound.orchestration.static.client import build_static_client

client = build_static_client(uri, prepare_envelope=resolve_envelope_preparer())
```

`get_client()` receives no startup URL, so reading environment variables alone can miss a CLI override.
If the extension cannot determine the URL in advance, implement `AgentServerClient`, declare
`requires_initial_connection = True` and use the inherited `start()` method. Gateway then passes the final URL to `connect(uri)`.

- **TLS** Ordinary `wss://` connections can use the default trust store. Gateway does not inject its built-in TLS settings into extension clients. For a private CA or mutual TLS, pass the appropriate `ssl_context` to `build_static_client`.
- **Process recovery** The example omits `restart_agentserver`. WebSocket reconnection still works, but the client will not restart the local AgentServer process in the personal edition.

Extensions implementing `AgentServerClient` directly keep their existing interface. Subclasses of
`SouthboundAgentClient` must implement both `_send_request_native` and `_send_request_stream_native`.
The streaming method returns an asynchronous iterator. Incomplete subclasses cannot be instantiated.

### ADX southbound client on appliances

[`managed.router.ManagedRouter`](../../../agent_gateway/southbound/orchestration/managed/router.py) selects and holds an instance for ordinary unary and streaming requests.
Extensions and tests that need the former client should import `ManagedAgentClient` from
`agent_gateway.southbound.orchestration.managed.client`.
The extension import paths for `AdxRouterClient` and `AgentOSRouterClient` are unchanged.

In ADX deployments, the `agentos_router` extension returns an `AdxRouterClient` that inherits
instance management and request orchestration from `ManagedAgentClient`.
The client and its `ManagedRouter` share one `AgentManager`. To trace a request, start with the send method in
[`ManagedAgentClient`](../../../agent_gateway/southbound/orchestration/managed/client.py).

| Request | Selection path | When the hold ends |
| --- | --- | --- |
| Ordinary unary request, such as listing projects | `_send_request_native` → `ManagedRouter.resolve` | Response, error or cancellation |
| Streaming chat | `_send_request_stream_native` → `ManagedRouter.resolve` | End of stream, early close, error or cancellation |
| Interrupt or cleanup | `_send_request_native` → `_send_existing` → `ManagedRouter.resolve_existing` | Only a ready instance is held, until the request exits |

The first two paths use `async with self._instance_router.resolve(request) as runtime` under the
[RoutePolicy](../../../agent_gateway/southbound/orchestration/route_policy.py) contract. On entry, the router reuses or
creates an instance and calls [`AdxRouterClient._prepare_runtime`](../../../agent_gateway/extensions/adx/router_client.py)
to update the network configuration if needed. The client then obtains the connection, synchronizes channel configuration
as needed and sends the request inside the block. The router releases the hold on exit.

If preparation fails, the router releases the hold before the client reports the error. The client sends no business request.
Interrupts and cleanup skip preparation and never start a sandbox. SSH still uses `_resolve_agent` and holds the instance
for the relay session.

Business requests, file operations and SSH relays share the same instance records. V2 business extensions can call
`ops.targets()` to list the verified caller's existing instances. Each entry contains only the
instance ID, agent type and status. The query never creates or wakes an instance.

## Key design decisions

- **Team rounds and workflows finish separately**: a round can run several SwarmFlow workflows in parallel. The Gateway and AgentServer track each run by `workflow.id`. A leader's `chat.final` cannot end the round while a workflow is running, a team task is open, a member is busy, or a leader tool call is pending. Once that work settles, a new leader summary can end the round. Explicit `team.completed` events still take precedence.
- **Partial results in scheduled runs**: the round tracks an independent task even when `team.task.started` or `team.task.claimed` arrives without a creation event in that round. If the stream times out or ends while work is still in progress, the scheduler marks the run as failed. If all work has finished and only the leader's summary is missing, the scheduler can still use a valid result from a completed workflow.
- **Connection reuse by target.** Direct clients reuse a WebSocket at a fixed address. ADX reuses a WebSocket per sandbox. Each connection matches responses to requests by `request_id`. With Runtime routing, Gateway reads chunks from the HTTP response stream for each request.
- **Lazy channel loading**: only channels present under `channels` are initialized; unconfigured channels pull in no dependencies and hold no connections.
- **Routing state lives in the gateway**: on reconnect or channel switch, the gateway preserves session, project, work mode, and channel bindings.
- **One Gateway per workspace** prevents duplicate cron scheduling. By default the OS releases the file lock when the process exits. A HarmonyOS launcher that sets `JIUWEN_HARMONY_RUNTIME=1` must wait for the old process to exit before starting its replacement.
- **Security boundary**: WebSocket Origin checks, `user_id` allow-list, explicit stripping of client-forged auth keys, and credentials forwarded only from authenticated channels.
- **System task protection**: system-owned jobs such as `proactive.tick` cannot be created or edited manually.
- **Execution neutrality**: the gateway never writes into the user's project directory; IM files are persisted by the AgentServer.

## Non-goals

- Running the agent loop or calling models.
- Reading or writing business files in the user's project directory.
- Replacing the AgentServer's permission, tool, or sandbox controls.

---

## Navigation

- [Documentation home](../../README.md)
- [E2A protocol reference](../reference/e2a-protocol.md)
- [Northbound channel support matrix](../reference/northbound-support-matrix.md)
- [CLI and environment](../reference/cli-and-environment.md)
