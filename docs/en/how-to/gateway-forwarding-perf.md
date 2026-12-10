# Benchmark Gateway forwarding

`scripts/perf.py` runs the injector, the real Gateway, and a downstream mock in separate processes. It uses loopback listeners, a temporary workspace, and synthetic identities. It does not call a model or connect to a deployment. Run `uv sync --locked` from the repository root first.

| Scenario | Northbound | Southbound |
| --- | --- | --- |
| `personal` | WebSocket `/ws` | Fixed WebSocket target |
| `enterprise` | HTTP `POST /api/v1/chat/completions` with SSE on the same response | Runtime router and HTTP/SSE, including Gateway's session authentication, instance admission, and Agent admission; local mock services and SQLite replace external dependencies. |
| `agentos` | WebSocket `/ws` | ADX managed routing, with different prewarmed WebSocket targets for at least two users. A reconnect during measurement or unexpected environment creation invalidates the hot-path run. |

```bash
uv run --locked python scripts/perf.py run --scenario personal --profile quick
uv run --locked python scripts/perf.py run --scenario enterprise --profile quick
uv run --locked python scripts/perf.py run --scenario agentos --profile quick
uv run --locked python scripts/perf.py run --scenario enterprise --profile baseline --rate 30 --max-in-flight 8 --http-max-connections 8 --sessions 16 --users 2 --output baseline.json
uv run --locked python scripts/perf.py run --scenario personal --profile baseline --concurrency 8 --connections 16 --output closed.json
uv run --locked python scripts/perf.py run --scenario agentos --profile capacity --rates 20 40 80 --max-in-flight 16 --max-p95-ms 200 --output capacity.json
uv run --locked python scripts/perf.py compare baseline.json candidate.json
```

- `quick` checks single and overlapping streams, correct targets, ordered content, and successful termination. For enterprise, `chat.final` alone is not terminal; the request must receive the matching non-idle processing stop and a complete SSE response.
- Open-loop `baseline` holds the requested arrival schedule, distinguishing in-flight limit drops from injector lag. More than 1% injector lag invalidates the run. Closed loop holds the requested concurrency while healthy sessions remain. Failed sessions are quarantined rather than immediately reused.
- `baseline` and each `capacity` stage default to 15 seconds of warmup and 60 seconds of measurement. Capacity requires an explicit completion P95 threshold and checks the failure budget, sample count, drain, and backlog. If the highest stage passes, it reports a lower bound rather than claiming saturation.
- `completed_req_s` counts successful requests both issued and completed during the measurement window. The report also includes drained successes, useful payload bytes, directional P50/P95/P99 including adjacent loopback costs, CPU seconds, and end-of-window RSS. `first_text_net` excludes the mock's first-fragment wait.
- Compare only valid baseline reports with matching configuration and a clean worktree on both sides. The comparison lists the configuration keys that differ, and a baseline whose completed throughput is not a positive finite number is incomparable. `dirty_worktree` covers tracked changes and untracked `.py` files; untracked artifacts such as reports do not count. Report latency as a trend until both samples have at least 1,000 successes and repeat the tests on a dedicated runner before setting thresholds. Exit codes: `0` passed, `1` valid run failed a gate, `2` invalid or incomparable.

The examples are not performance targets. For the detailed methodology and controls, see the [Chinese guide](../../zh/how-to/gateway-forwarding-perf.md).
