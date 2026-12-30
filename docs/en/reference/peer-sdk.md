# Gateway peer SDK

## Application bindings and direct WebSocket

**Choose the role of your plugin first.** Each binding gives one application a communication port. Gateway assembles ten provider roles for that port. Implement only the roles you add or replace.

| Goal | Implement | Reuse |
| --- | --- | --- |
| Send and receive application messages | Application registration, startup, handler and shutdown | Installed protocol, identity, routing and driver |
| Add a collaboration protocol | A `protocol` provider | Compatible trust services and driver |
| Change transport | A `driver` and, if needed, matching `link_auth` | Protocol and application |
| Change identity or directory services | The affected roles below | Remaining compatible providers |

Gateway registers providers, validates binding plans, loads applications and checks that every binding has been claimed. The driver starts when the application calls `await port.start()`.

### 1. Provider plugin entry point

Give the plugin a subdirectory under a search root. Declare `name: demo-codec` and `package_type: peer` in `extension.yaml`. Implement synchronous `create_peer_extension()` in the adjacent `extension.py`. Return one `PeerProvider` or a list or tuple of providers. The loader skips application registration for this package type.

```python
from agent_gateway.extensions.sdk.peer import PeerProvider
from .demo_codec import DemoCodec

def create_peer_extension():
    return PeerProvider("protocol", "demo", DemoCodec,
                        requires=frozenset({"bidirectional", "utf8", "mutual-tls"}))
```

The example assumes the adjacent `demo_codec.py` supplies the `DemoCodec` class. The first three arguments of `PeerProvider(kind, name, create, provides, requires)` are required.

- `kind` selects a role below. `name` is its configuration `id`, unique within the role, including built-ins.
- `create(options, scope)` is a synchronous factory. At claim time it receives the role's options dictionary and a `PeerScope` with node, domain, protocol, wire version, role, peers, frame size, concurrency and timeout in seconds. Return a non-null instance. Each binding needs a distinct driver instance.
- `provides` and `requires` default to empty sets. Selected providers must collectively satisfy all requirements. For example, `direct-ws` supplies `bidirectional`, `utf8` and `tls-peer`. The `mtls` provider requires `tls-peer` and supplies `mutual-tls`.
- Optional synchronous `attach(context)` receives the application's binding context, or the result of `context.for_provider(kind)` when available.

### 2. Provider interfaces

Gateway awaits methods marked `async` and calls the others synchronously. Raise an exception to reject input. In particular, returning `False` from `verify` or `check` does not stop delivery.

| Role | Instance interface | Responsibility |
| --- | --- | --- |
| `protocol` outbound | `prepare(actor, remote, message) → PeerEnvelope`, `seal(envelope, signature) → bytes` | Prepare a signable envelope including `signed`, then encode it with its signature. The default driver expects UTF-8 bytes. |
| `protocol` inbound | `inspect(data) → PeerEnvelope`, `decode_verified(envelope, sender, local) → PeerMessage`, property `replay_window` | Extract identities, key ID, frame ID, signature and signed bytes. Decode after verification. The replay window is in seconds. |
| `identity` | `acquire(subject)`, `recipient(wire)` | Return a current local `PeerParty` by subject or recipient tuple `(name, version)`. |
| `presence` | `open()`, `close()` | Activate the local identity before driver startup and withdraw it at shutdown. |
| `resolver` | `async resolve(actor, target, *, inbound) → PeerRoute` | Resolve an outbound subject or inbound sender name to a party, configured node, allowed key IDs and expiry in Unix seconds. |
| `key_resolver` | `async lookup(local, remote, kid)` | Find a verification key by local identity, remote route and key ID. |
| `signer` | `async sign(actor, data) → bytes` | Sign the prepared bytes as the current local identity. |
| `verifier` | `async verify(key, data, signature)` | Verify the received signature against the signed bytes. |
| `policy` | `check(actor, route)` | Authorize the route. The default `internal` policy restricts both parties to the configured domain. |
| `link_auth` | Driver-specific. For `direct-ws`, expose `tls` and `verify_peer(transport, expected)` | Supply the TLS context and authenticate the node. The default `mtls` checks its certificate pin. |
| `driver` | `async start(sink, auth)`, `async write(socket, body)`, `async stop()` | Establish authenticated links, send frames and stop listeners and retries. Raise `NotPublished` only for known non-delivery. |

Custom drivers call `link = sink.opened(node, socket, size)` after authentication and `sink.ready(link)` when usable. Pass each frame to `sink.received(link, data)`. A false result means rejection. Call `sink.lost(link)` on disconnect. Sockets must expose `closed` and async `close(code=...)`. Hop-by-hop relay authentication still requires node mapping and end-to-end message signatures.

### 3. Application plugin and port

Use another subdirectory with `package_type: application`, `name: demo-inbox` and `id: inbox` in `extension.yaml`. This `extension.py` acknowledges requests assuming the example protocol supports the response body.

```python
from agent_gateway.extensions.sdk.application_plugin import ApplicationPluginExtension
from agent_gateway.extensions.sdk.peer import PeerMessage

class Inbox(ApplicationPluginExtension):
    plugin_id = "inbox"

    async def initialize(self, config):
        self.port.on_message(self.receive)
        await self.port.start()

    async def receive(self, item):
        if item.message.kind == "request":
            response = PeerMessage("response", item.message.request_id, {"accepted": True})
            await self.port.reply(item.reply_ref, response)

    async def shutdown(self):
        await self.port.close()

async def register_extensions(registry):
    app = Inbox()
    registry.register_application_plugin(app)
    app.port = registry.bind_peer(app, "east", "demo")
    return app
```

In `register_extensions`, register the application before calling `registry.bind_peer(app, binding, protocol, context=None)` on that same instance. The binding name, `app.plugin_id` and protocol must match the configuration key, `owner` and `protocol.id` respectively. Claim each binding once. Return the application so the loader calls `initialize(config)` and the manager calls `shutdown()` on exit.

| Port call | Purpose |
| --- | --- |
| `port.on_message(handler)`, `await port.start()` | Register one async handler before starting. Requests and events arrive as `PeerInbound`. Gateway correlates responses to waiting calls. |
| `port.watch(handler)`, `port.connected` | Optional. The synchronous listener receives `(node, generation, up)`. Call the returned function to unsubscribe. The event indicates at least one connected peer. |
| `port.actor(subject)` | Get a local sending identity after startup. |
| `await port.call(actor, target, request, deadline=...)` | Send `PeerMessage("request", id, body)` with a string or integer ID and receive the matching response body. |
| `await port.reply(item.reply_ref, response)` | Consume the one-shot handle before the handler returns. Use kind `response` with the original request ID. |
| `await port.send(actor, target, event, deadline=...)` | Send `PeerMessage("event", None, body)` without waiting for an application receipt. |
| `await port.close()` | Stop the driver and release resources. |

Use an absolute event-loop deadline such as `asyncio.get_running_loop().time() + port.timeout`. Disconnection affects pending requests for that link generation only. Applications reconcile uncertain outcomes.

## config-gateway.yaml reference

### Plugin binding example

This connector template assumes `demo-codec` supplies the protocol, `demo-trust` registers the six trust services under `directory`, and `demo-inbox` supplies the application. Replace the example plugin names, provider IDs, endpoint, certificate paths and fingerprint with actual values.

```yaml
extensions:
  extension_dirs: /opt/gateway/plugins
  enabled: [demo-codec, demo-trust, demo-inbox]
  peer_bindings:
    east:
      owner: inbox
      trust_domain: lab.test
      protocol: {id: demo, wire: v1}
      identity: directory
      presence: directory
      resolver: directory
      key_resolver: directory
      signer: directory
      verifier: directory
      driver:
        node: node-a
        role: connect
        peers:
          node-b:
            url: wss://b.lab.test:18770/peer
            sha256: "<node-b DER SHA-256>"
      link_auth:
        id: mtls
        ca_file: /secure/ca.pem
        cert_file: /secure/a.pem
        key_file: /secure/a.key
```

On B set `node: node-b`, `role: listen`, move the listening address to `driver.url` and configure `peers.node-a` with A's pin. Both ends must agree on domain, protocol ID and wire version. The `gateway-peer-v2` HELLO / ACCEPT handshake checks node identities, domain, protocol, wire version and connection ID and negotiates the frame limit.

### Required, conditional and optional fields

The first table uses paths relative to `extensions`. Omit `peer_bindings` or use `{}` when plugin communication is unused.

| Field | Requirement | Meaning |
| --- | --- | --- |
| `peer_bindings` | Required for plugin communication | Nonempty mapping keyed by binding name, e.g. `east`. No `peer_api` setting is needed. |
| `extension_dirs` | Optional | Additional parent directories separated by semicolons. Gateway always searches the user plugin directory. |
| `include_package_extensions` | Optional | Defaults to `true`. Set to `false` to exclude packaged search paths. |
| `enabled` | Optional | Omit to skip name filtering. Lists match manifest `name` or the directory name if absent. Include the application and every required plugin. An empty list skips all discovered plugins. |

The following paths are relative to `extensions.peer_bindings.<name>`. Select a role with a string ID or a map containing `id`. Use a map for additional provider-specific settings. Unknown fields at the binding root and in `limits` are rejected.

| Field | Requirement | Meaning or default |
| --- | --- | --- |
| `owner`, `trust_domain` | Required | Nonempty application ID and trust domain. |
| `protocol.id`, `protocol.wire` | Required | Nonempty protocol provider ID and wire version strings. The wire version is independent of the SDK version. |
| `identity`, `presence`, `resolver`, `key_resolver`, `signer`, `verifier` | All required | Select a registered provider for each role. No global defaults. |
| `driver.node`, `driver.role`, `driver.peers` | All required | Every driver needs a local node, role and nonempty peer map. Each peer value is a map. Node names must be nonempty and exclude the local node from the peers. |
| `driver.id` | Optional | Defaults to `direct-ws`, which supports `listen` and `connect`. |
| `driver.url` / `driver.peers.<node>.url` | Conditional for direct links | Use the former for `listen`, the latter for each peer with `connect`. WSS only, without credentials, query or fragment. |
| `driver.backoff` | Optional | Direct reconnect interval in seconds, default 1, greater than 0 and at most 30. |
| `link_auth` | Driver-specific | Omitting the entire section selects `mtls`. Explicit maps require `id`. **The default direct link still needs the certificate settings below.** |
| `link_auth.ca_file`, `link_auth.cert_file`, `link_auth.key_file` | Required for `mtls` | Trusted CA, local certificate and private key. |
| `driver.peers.<node>.sha256` | Required for `mtls` | Distinct SHA-256 pin per remote DER leaf certificate, 64 lowercase hex digits. |
| `policy` | Optional | Defaults to `internal`. Explicit maps require `id`. The built-in policy defaults `require_message_signature` to `true` and rejects disabling it. |
| `limits.max_bytes` | Optional | Frame size in bytes, default 1048576, integer 4096–1048576. |
| `limits.max_inflight` | Optional | Concurrency limit, default 128, integer 1–4096. |
| `limits.deadline_ms` | Optional | Timeout in milliseconds, default 10000, integer 1–300000. |

See [SDK types](../../../agent_gateway/extensions/sdk/peer.py), [binding validation](../../../agent_gateway/peer/bindings.py), [port calls](../../../agent_gateway/peer/exchange.py) and [binding tests](../../../tests/unit_tests/extensions/test_peer_exchange.py).

Standalone plugins can use `create_private_port(spec, providers)` for binding-local providers. The plugin starts and closes its own port.

## Built-in messaging

No plugin is required. The default peer.mode is auto. Configure static trust below to start a mailbox. Without settings no listener opens. An enabled OPA application takes precedence and startup failures never trigger fallback. Explicit modes basic, plugin and disabled reject conflicting configuration. Use connect on the other node and move url under peers.node0. Replace paths and peer certificate pins. The loopback Bearer API under /v1/peer/ supports status, send, receive and reply.

```yaml
peer: {mode: auto}
extensions:
  basic_peer:
    enabled: true
    api: {port: 18771, token_file: /secure/a.token}
    local: {agent: alice/east@lab.test, version: 1, signing_key_file: /secure/a.sign.pem}
    link_auth: {ca_file: /secure/ca.pem, cert_file: /secure/a.pem, key_file: /secure/a.key}
    driver:
      node: node0
      role: listen
      url: wss://127.0.0.1:18770/peer
      peers:
        node1: {agent: bob/west@lab.test, version: 1, sha256: "<B DER SHA-256>", public_key_file: /secure/b.pub.pem}
```
