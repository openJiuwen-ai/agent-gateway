# Web Slash Command API (Batches 1 & 2)

Focused English reference for the slash-command HTTP surface. Batch 1 added
`compact` (gateway PR #928, AgentServer PR #12644); batch 2 adds `mcp`
(gateway PR #1130, AgentServer PR #12950) — cross-repo, same-version release.
The full Web API reference is authoritative in Chinese:
[Gateway 接口文档](../../zh/reference/gateway-web-api.md) (§4.7 command contracts,
§9.4 HTTP endpoints, §10.4 `commands.list`).

## Endpoints

Mounted on the enterprise `/api/v1` plane (`enterprise/plane.py` →
`register_web_http_api_routes`; the route table `http_routes/mapped.py:_COMMAND_ROUTES`
contains the command rows for both editions, but the HTTP plane itself is
enterprise-mounted; personal deployments use the WS methods). All endpoints share the
unified `invoke.py` inbound pipeline with WS and return the standard res envelope
projected to JSON.

| Route | Method | Request | Success response |
| --- | --- | --- | --- |
| `/api/v1/commands` | GET | Query: `work_mode` (optional). No session binding (does not consume a session slot). | `{commands:[…]}` — built-in command catalog |
| `/api/v1/sessions/{session_id}/commands/compact` | POST | Path: `session_id`. Body: RPC params (optional JSON object, e.g. `mode`). | Enterprise web: `{operation_id, status:"accepted"}` (async task) |
| `/api/v1/sessions/{session_id}/commands/compact/{operation_id}` | GET | Path: `session_id`, `operation_id`. | `{operation_id, status, …}` — task status |
| `/api/v1/sessions/{session_id}/commands/mcp` | POST | Path: `session_id`. Body: RPC params (`action` defaults to `list`; `name`, etc.). | `{type:"list"\|"detail"\|"tools", …}` — MCP read result |

Error mapping (envelope code → HTTP status): `FORBIDDEN` → 403,
`MCP_FORBIDDEN_ACTION` → 403, `MCP_BAD_REQUEST` → 400, `MCP_NOT_FOUND` → 404,
`MCP_INTERNAL` → 500, `MCP_CONFIG_UNAVAILABLE` → 503, `METHOD_NOT_FOUND` → 404,
`SERVICE_UNAVAILABLE` → 503, `AGENT_SERVER_TIMEOUT` → 504.

## Enterprise catalog filtering (`GET /api/v1/commands`)

- Keeps only commands that are both checked in the Agent template's
  `data.slash_commands` config and have a Web execution entry (`compact`, `mcp`).
- Each kept entry carries `allowed_args`: template-checked args intersected with the
  Web entry's arg list. The `compact` Web entry defines no args, so its
  `allowed_args` is always `[]`. The `mcp` Web entry defines `("list", "show")`;
  when that intersection is empty the parameterized `mcp` command is omitted from
  the catalog.
- Identity is resolved only from the metadata routing `routing.bot_id` → instance row
  `ref_template_id` — the same decision as the execution gate. Client-supplied
  `agent_template_id`/`bot_id` in query/body/params are ignored by the catalog
  filter, and `agent_identity.agent_template_id` is pass-through display identity
  only (never used for authorization). The instance row's `match_expr` must match
  the routing identity (same rule as Runtime Agent admission), and when the
  authenticated organization list is present the routing `group_id` must belong to
  it; mismatch fails closed.
- Fail-closed: when the template cannot be identified or the config read fails, the
  catalog is `{commands: []}`.
- Personal edition: no filtering, no `allowed_args`.

## Execution gate (`command.compact`, `command.compact.status`, `command.mcp`)

- `command.compact` / `command.compact.status`: enterprise requests require
  `compact` to be checked in `data.slash_commands`; otherwise they are rejected with
  `FORBIDDEN` (HTTP 403) before forwarding. Personal edition: no gate. TUI/ACP
  forwarding sets exclude `command.compact.status`.
- `command.mcp`: `params.action` is stripped and lowercased, defaulting to `list`.
  `required` is `"show"` for `action=list_tools`, otherwise the action itself.
  `required` must appear in BOTH the Web-selectable arg list `("list", "show")` AND
  the template's `data.slash_commands.mcp`; otherwise the request is rejected with
  `MCP_FORBIDDEN_ACTION` (HTTP 403). Write actions (`add`/`update`/`enable`/
  `disable`/`remove`/`delete`/`inspect_inventory`, etc.) are not selectable and are
  denied even if an abnormal template config lists them. Enterprise web supports only
  the read-only actions `list` (default), `show`, and `list_tools`; any action outside
  that whitelist (including unknown values, typos, and write actions), or any
  unchecked action, is rejected by the gateway gate with `MCP_FORBIDDEN_ACTION`
  (HTTP 403) before forwarding. `MCP_BAD_REQUEST` only applies after the gate passes,
  when a supported read-only action fails downstream parameter validation (for
  example `list_tools` without `name`).
- Config missing or read failure is treated as "unchecked" (fail-closed deny).
- Identity source is the metadata routing `routing.bot_id` only (same as the catalog):
  instance row `ref_template_id` with the `match_expr` and organization-membership
  checks. `agent_identity.agent_template_id` is downstream display pass-through only
  and is not used for authorization.

## Async compact contract (enterprise web)

Verified against the AgentServer batch-1 branch `feat/web-mcp-compact@64ce4e3ca`
(PR #12644), not the develop baseline:

- Submit returns `{operation_id:"cmp_<uuid>", status:"accepted"}` immediately;
  compaction runs in the background. Resubmitting while a task is in progress is
  idempotent (returns the same task).
- Status polling: in progress `{operation_id, status:"accepted"|"running"}`;
  success `{operation_id, status:"succeeded", result, stats}`; failure
  `{operation_id, status:"failed", error:{code:"INTERNAL_ERROR", message}}`.
- Unknown `operation_id`, evicted entries, or after an AgentServer restart (tasks are
  kept in memory per session, not persisted; terminal entries are bounded to 1024 and
  new sessions evict the oldest terminal entry while in-progress tasks are kept):
  `{operation_id, status:"failed", reason:"lost", error:{code:"INTERNAL_ERROR"}}`.
- Terminal states (success, failure, and background task cancellation) write a
  `context.compact_task` history record.
- Personal web / TUI / ACP / non-web channels keep the synchronous response
  `{result:"compressed"|"noop"|…, stats, summary?, compact_summary?}`.

## MCP command contract (enterprise web)

- Read-only actions: `list` returns `{type:"list", items, cache?}` (all visible
  candidates, including disabled entries); `show` returns enabled entries or
  `{type:"detail", item, tool_count, tools?}`; `list_tools` returns
  `{type:"tools", tools, server_name}`. Actions outside `list`/`show`/`list_tools`
  are rejected at the gateway gate with `MCP_FORBIDDEN_ACTION` (HTTP 403);
  `MCP_BAD_REQUEST` is a downstream error for supported read-only actions that fail
  parameter validation.
- Errors: gateway gate `MCP_FORBIDDEN_ACTION`; downstream `MCP_NOT_FOUND` /
  `MCP_BAD_REQUEST` / `MCP_INTERNAL` / `MCP_CONFIG_UNAVAILABLE`.
- Personal edition / non-web channels keep the full process-level command behavior
  (including write actions); see the authoritative Chinese reference §4.7.

## Navigation

- [Documentation home (EN)](../../README_EN.md)
- [Full Web API reference (Chinese, authoritative)](../../zh/reference/gateway-web-api.md)
