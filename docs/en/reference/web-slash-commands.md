# Web Slash Command API (Batch 1)

Focused English reference for the slash-command HTTP surface added in batch 1
(gateway PR #928, AgentServer PR #12644 — cross-repo, same-version release).
The full Web API reference is authoritative in Chinese:
[Gateway 接口文档](../../zh/reference/gateway-web-api.md) (§4.7 command contracts,
§9.4 HTTP endpoints, §10.4 `commands.list`).

## Endpoints

Mounted on the enterprise `/api/v1` plane (`enterprise/plane.py` →
`register_web_http_api_routes`; the route table `http_routes/mapped.py:_COMMAND_ROUTES`
contains the command rows for both editions, but the HTTP plane itself is
enterprise-mounted; personal deployments use the WS methods). All three share the
unified `invoke.py` inbound pipeline with WS and return the standard res envelope
projected to JSON.

| Route | Method | Request | Success response |
| --- | --- | --- | --- |
| `/api/v1/commands` | GET | Query: `work_mode` (optional). No session binding (does not consume a session slot). | `{commands:[…]}` — built-in command catalog |
| `/api/v1/sessions/{session_id}/commands/compact` | POST | Path: `session_id`. Body: RPC params (optional JSON object, e.g. `mode`). | Enterprise web: `{operation_id, status:"accepted"}` (async task) |
| `/api/v1/sessions/{session_id}/commands/compact/{operation_id}` | GET | Path: `session_id`, `operation_id`. | `{operation_id, status, …}` — task status |

Error mapping (envelope code → HTTP status): `FORBIDDEN` → 403,
`METHOD_NOT_FOUND` → 404, `SERVICE_UNAVAILABLE` → 503, `AGENT_SERVER_TIMEOUT` → 504.

## Enterprise catalog filtering (`GET /api/v1/commands`)

- Keeps only commands that are both checked in the Agent template's
  `data.slash_commands` config and have a Web execution entry (batch 1: `compact` only).
- Each kept entry carries `allowed_args`: template-checked args intersected with the
  Web entry's arg list. The `compact` Web entry defines no args in batch 1, so
  `allowed_args` is always `[]`.
- Identity comes only from the trusted inbound metadata projection
  (`agent_identity.agent_template_id` first, `routing.bot_id` → instance row
  `ref_template_id` fallback) — the same decision as the execution gate.
  Client-supplied `agent_template_id`/`bot_id` in query/body/params are ignored.
- Fail-closed: when the template cannot be identified or the config read fails, the
  catalog is `{commands: []}`.
- Personal edition: no filtering, no `allowed_args`.

## Execution gate (`command.compact`, `command.compact.status`)

- Enterprise: the template must have `compact` checked in `data.slash_commands`;
  otherwise the request is rejected with `FORBIDDEN` (HTTP 403) before forwarding.
- Config missing or read failure is treated as "unchecked" (fail-closed deny).
- Identity source is the trusted metadata projection only (same as the catalog).
- Personal edition: no gate. TUI/ACP forwarding sets exclude `command.compact.status`.

## Async compact contract (enterprise web)

Verified against the AgentServer batch-1 branch `feat/web-mcp-compact@64ce4e3ca`
(PR #12644), not the develop baseline:

- Submit returns `{operation_id:"cmp_<uuid>", status:"accepted"}` immediately;
  compaction runs in the background. Resubmitting while a task is in progress is
  idempotent (returns the same task).
- Status polling: in progress `{operation_id, status:"accepted"|"running"}`;
  success `{operation_id, status:"succeeded", result, stats}`; failure
  `{operation_id, status:"failed", error:{code:"INTERNAL_ERROR", message}}`.
- Unknown `operation_id`, or after an AgentServer restart (tasks are kept in memory,
  not persisted): `{operation_id, status:"failed", reason:"lost",
  error:{code:"INTERNAL_ERROR"}}`.
- Terminal states write a `context.compact_task` history record.
- Personal web / TUI / ACP / non-web channels keep the synchronous response
  `{result:"compressed"|"noop"|…, stats, summary?, compact_summary?}`.

## Navigation

- [Documentation home (EN)](../../README_EN.md)
- [Full Web API reference (Chinese, authoritative)](../../zh/reference/gateway-web-api.md)
