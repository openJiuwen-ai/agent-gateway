# Northbound Channel Support Matrix

This page is the scenario support fact table for northbound channels. Its content is
generated from the catalog declarations in `channel_manager/catalog.py` by the repo
tool `scripts/northbound_support_matrix.py`, which is not shipped with the package.

The profile only describes and queries: it imports no channel implementation and
triggers no assembly, start/stop or configuration write. **Being listed in the
catalog does not mean a scenario is fully supported**; normalization progress and
scenario support state are declared separately.

## Scenario Detection

| Scenario | Condition |
| --- | --- |
| `agentos` | `JIUWENSWARM_RUNTIME_PROFILE=agentos` (takes precedence) |
| `enterprise` | `JIUWENSWARM_EDITION=enterprise` |
| `personal` | otherwise |

## State And Normalization

Scenario support state:

- `core`: primary entry of the scenario, assembled at startup.
- `configurable`: generic implementation exists, enabled via `channels.<key>` or environment variables.
- `dedicated`: depends on the scenario's southbound routing or external infrastructure.
- `restricted`: template or entry exists but has an explicit gate or capability gap; **not counted as supported**.

Normalization progress (first northbound refactor round):

- `normalized`: outbound target model unified for interactive channels (Web / TUI / ACP).
- `management_only`: IM channels unified at catalog/management level only; outbound and persistent delivery are out of this round.
- `compat`: kept compatible, not yet unified; the A2A data plane and proxy channel governance are left to later dedicated work.

## Support Matrix

| Family | Kind | personal | enterprise | agentos | Normalization | Config entry |
| --- | --- | --- | --- | --- | --- | --- |
| `web` | message | core | core | core | normalized | `channels.web` |
| `tui` | message | core | configurable | core | normalized | none (always assembled) |
| `acp` | message | core | configurable | configurable | normalized | none (always assembled) |
| `a2a` | message | configurable | restricted | configurable | compat | `A2A_SERVER_*` env |
| `feishu` | message | configurable | configurable | restricted | management_only | `channels.feishu` |
| `feishu_enterprise` | message | configurable | configurable | restricted | management_only | `channels.feishu_enterprise` |
| `xiaoyi` | message | configurable | configurable | restricted | management_only | `channels.xiaoyi` |
| `dingtalk` | message | configurable | configurable | restricted | management_only | `channels.dingtalk` |
| `welink` | message | configurable | configurable | restricted | management_only | `channels.welink` |
| `telegram` | message | configurable | configurable | restricted | management_only | `channels.telegram` |
| `discord` | message | configurable | configurable | restricted | management_only | `channels.discord` |
| `slack` | message | configurable | configurable | restricted | management_only | `channels.slack` |
| `whatsapp` | message | configurable | configurable | restricted | management_only | `channels.whatsapp` |
| `wecom` | message | configurable | configurable | restricted | management_only | `channels.wecom` |
| `wechat` | message | configurable | configurable | restricted | management_only | `channels.wechat` |
| `ssh` | proxy | restricted | restricted | dedicated | compat | `channels.ssh` |
| `web_proxy` | proxy | restricted | restricted | dedicated | compat | `channels.web_proxy` |

## Negative Gates

`restricted` combinations keep an explicit state and are never treated as supported
just because a catalog entry or config key exists:

- **AgentOS + IM**: multi-user IM routing is incomplete, so every IM family is restricted in `agentos`.
- **personal / enterprise + proxy channels**: `ssh` and `web_proxy` depend on AgentOS southbound routing; the plain WebSocket southbound is not started.
- **enterprise + plain A2A**: the inbound path has no auth middleware and is explicitly disabled for enterprise.

## How To Verify

```bash
.venv/bin/python scripts/northbound_support_matrix.py            # current scenario
.venv/bin/python scripts/northbound_support_matrix.py agentos    # explicit scenario
```

The script prints a Markdown table plus the restricted families of that scenario, so
this page can be checked against it. It only reads the catalog and environment
variables and changes no configuration or runtime state.

---

## Navigation

- [Documentation home](../../README.md)
- [Architecture](../explanation/architecture.md)
