# Deploy Gateways on workspace nodes

Run one AgentGateway on each AgentOS appliance node. If Alice's workspace belongs to B, her client logs in through the VIP, gets B's address and connects to B for chat. Only B runs her scheduled jobs, even when she is offline. `AGENTOS_WORKSPACE_AFFINITY` controls job placement independently of chat authentication.

## Configure each service

```sh
JIUWENSWARM_RUNTIME_PROFILE=agentos
AGENTOS_WORKSPACE_AFFINITY=true
AGENTOS_NODE_IP=192.0.2.2
AGENTOS_WORKSPACE_API_PORT=18889
```

Replace the example IP with each node's ownership IP. Set `gateway.cron.store_backend` to `etcd` and configure the same endpoints and job prefix on every node. For workspace API mTLS, supply `AGENTOS_WORKSPACE_API_TLS=true` and the `AGENTOS_WORKSPACE_API_TLS_CA`, `_CERT` and `_KEY` files. Keep a single service with a stable local instance directory on each node so that the Gateway process lock covers restarts and upgrades. Start all business nodes independently of VIP ownership and advertise a client-reachable address for each.

## Verify the deployment

Set `gateway.agentos.auth_enabled` to `true` and point `gateway.agentos.auth_service_url` at the deployed PlatformGateway (for example, `http://127.0.0.1:28090`).

- Chat: when Platform resolves ownership, the login response includes the node IP in `data.connection.node_ip`. If the lookup fails, login can still succeed without that routing information. After selecting a node, the PC proxy or TUI sends `Authorization: Bearer <access_token>` during the WebSocket upgrade. Gateway keeps the existing `/api/v1/auth/verify` and username checks. TUI uses the username returned by IAM, even if the client doesn't send `X-User-Id` or `user_id`. Gateway does not require a workspace ticket or reject or redirect clients based on workspace ownership.
- Cron uses the job's `user_id` as the workspace username and reads `GET /v1/workspaces/{owner}` from the local workspace service. Only local users' jobs enter the scheduler. Unknown ownership suspends new execution. Ownerless records are retained and the global proactive job is skipped.
- With both nodes online, schedule a Web job for a user on B and check AgentServer requests for that run. Expect zero executions from A and one from B. B's jobs pause if B is down. Check B's existing connections and subsequent scheduled runs after moving the VIP.
