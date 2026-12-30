# Sessionless team quota reads allocate empty runtime sessions

## Problem

`team.quota.get` is a session-agnostic catalog read used by the team panel. Calls without an explicit `session_id` allocated a fresh route session on both WebSocket and HTTP ingress. Repeated panel refreshes could therefore leave empty runtime session records.

## Root Cause

- HTTP `bind_http_session()` did not include `team.quota.get` in `_SHARED_ROUTE_READ_METHODS`, so sessionless calls received a new `webhttp_*` route.
- WebSocket `_handle_raw_message()` called `make_session_id()` for every sessionless request, including quota reads.

## Fix

- Add `team.quota.get` to the shared read methods used by HTTP ingress.
- Reuse the existing per-user `shared_user_*` route for WebSocket quota reads without an explicit session.
- Do not inject the shared route into request params and do not register it as an explicit WebSocket chat session.
- Preserve caller-supplied sessions and existing request-scoped behavior for `chat.send`.

## Regression Tests

Before the fix, the two new sessionless-route cases failed while the explicit-session and chat controls passed.

After the fix:

```text
uv run --no-sync pytest -q \
  tests/unit_tests/test_web_http.py \
  tests/unit_tests/gateway/test_web_sessionless_team_reads.py \
  tests/unit_tests/channel/test_web_channel_ws_sessions.py \
  tests/unit_tests/gateway/test_team_route_binding.py --no-cov

196 passed at the original `4bb8e705` base. After rebasing onto `16cbdcf9`, the same command reports `195 passed, 1 failed`: the unrelated `test_openapi_lists_core_routes` snapshot mismatch also fails in a clean `16cbdcf9` worktree. All new quota routing tests and the existing WebSocket session tests pass.
```

The tests use only synthetic identities (`alice`, `bob`) and synthetic session IDs. They contain no deployment addresses, real user identifiers, production logs, conversation content, or credentials.
