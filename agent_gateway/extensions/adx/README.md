# Prepared Local launch specifications

Third-party launch-spec writers prepare offline images and merge image defaults
before registration. The Gateway maps the registered source directly to the ADX
creation request.

```yaml
runtime_spec:
  sandbox_type: runsc
  rootfs:
    type: local
    path: /var/lib/agentos/local-images/objects/local-IMAGE_ID/rootfs
    user: '1000:1000'
  cmds: [[python3, /app/server.py]]
  code_path: /app
env_vars:
  PATH: /usr/local/bin:/usr/bin:/bin
```

`cmds`, `code_path` and `rootfs.user` map to the existing ADX process fields.
`env_vars` supplies the final environment. Local paths must exist on eligible
execution nodes. An Image source continues to use the existing Image request.
The ADX runtime controls the Local rootfs mount and any writable overlay.
Deploy an ADX API server with native Local rootfs support.

Enterprise resolves builtin Local images into `gateway.adx.builtin_launch.rootfs`
and explicit launch settings. Tool sources are persisted in each workspace's
`sandbox.rootfs` and consumed by the existing Core provider.

## Upgrade and environment variables

For an existing offline registration that only contains an image reference, its
launch-spec writer must publish a complete Local specification before the new
Gateway creates that Agent. The obsolete `gateway.adx.local_images` key is
accepted during upgrades. Agent creation uses the registered source, so Image
registrations require the configured image source to be available.

The `sandbox.rootfs_template` setting is removed. Configure
`sandbox.rootfs: {type: local, path: /absolute/node/rootfs}` directly. A template
name is not converted to a path by the Gateway or Core provider.

Enterprise stores literal image defaults in `image_env` under `sandbox` and
`gateway.adx.builtin_launch`. For each section, configuration loading expands
placeholders in the explicit `env` and combines it with the literal image
defaults. Explicit `env` values take precedence. The final ADX request carries
the combined values as `env`.

## Builtin AgentServer credentials

Gateway injects its configured ADX credential directly as `ADX_TOKEN` into builtin
AgentServer launch environments. The launch metadata preserves this value while
Swarm loads the user's dotenv. Credential injection is limited to builtin
AgentServers; custom Agents do not receive the Gateway credential automatically.

The same metadata retains the node endpoint and node-context file bindings.
Swarm applies those bindings to its tool connection while keeping the user's
static runtime, rootfs, resource and workspace configuration.

## Default node CA certificate mount

`gateway.adx.ca_cert_path` names a host certificate path (empty disables it).
Every Environment created by the Gateway mounts that path read-only at the fixed
sandbox target `/run/agentos/certs/ca.crt`, unless the launch specification
already mounts that target. Gateway only provides the file; each Agent chooses
whether and how to consume it (for example `NODE_EXTRA_CA_CERTS` for Node-based
MCP/HTTPS clients, or `SSL_CERT_FILE` for OpenSSL-based clients).
