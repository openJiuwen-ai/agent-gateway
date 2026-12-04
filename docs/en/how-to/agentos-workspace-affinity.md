# Deploy Gateways on workspace nodes

Run one AgentGateway on each AgentOS appliance node. The VIP handles login and refresh. The client then connects to `data.connection.gateway_url` on the node that owns its workspace. If Alice's workspace belongs to B, B handles her Web/TUI connections and scheduled jobs even when A holds the VIP.

## Configure each service

```sh
JIUWENSWARM_RUNTIME_PROFILE=agentos
AGENTOS_WORKSPACE_AFFINITY=true
AGENTOS_NODE_IP=192.0.2.2
AGENTOS_PLATFORM_GATEWAY_URL=http://127.0.0.1:28090
AGENTOS_WORKSPACE_API_PORT=18889
```

Replace the example IP with each node's ownership IP. Set `gateway.cron.store_backend` to `etcd` and configure the same endpoints and job prefix on every node. For workspace API mTLS, supply `AGENTOS_WORKSPACE_API_TLS=true` and the `AGENTOS_WORKSPACE_API_TLS_CA`, `_CERT` and `_KEY` files. Keep a single service with a stable local instance directory on each node so that the Gateway process lock covers restarts and upgrades. Start all business nodes independently of VIP ownership and advertise a client-reachable address for each.

## Verify the deployment

Set `gateway.agentos.auth_enabled` to `true` and `gateway.agentos.auth_service_url` to the local PlatformGateway (`http://127.0.0.1:28090` by default) so the existing token permission check also uses the local endpoint.

- Enable the existing AgentOS authentication and deploy a local PlatformGateway implementing `POST /api/v1/workspace/connection/verify`. The PC proxy or TUI sends `Authorization: Bearer <access_token>` and `X-Workspace-Ticket: <data.connection.ticket>` in the WebSocket upgrade request. Obtain a fresh ticket for each connection.
- Cron uses the job's `user_id` as the workspace username and reads `GET /v1/workspaces/{owner}` from the local workspace service. Only local users' jobs enter the scheduler. Unknown ownership suspends new execution. Ownerless records are retained and the global proactive job is skipped.
- With both nodes online, schedule a Web job for a user on B and check AgentServer requests for that run. Expect zero executions from A and one from B. B's jobs pause if B is down. Check B's existing connections and subsequent scheduled runs after moving the VIP.
