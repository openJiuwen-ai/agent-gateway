# 跨网关通信扩展 SDK

## 应用绑定与 WebSocket 直连

**先确定插件承担的职责。** 一个绑定把一个应用接到一个通信端口。Gateway 为这个端口组装十类提供者，一个插件只需实现自己要新增或替换的角色。

| 目标 | 需要实现 | 可复用 |
| --- | --- | --- |
| 让业务应用收发消息 | 应用注册、启动、收件回调、关闭 | 已安装的协议、身份、路由和驱动 |
| 新增协作协议 | `protocol` 提供者 | 兼容的身份、签名、寻址及驱动 |
| 更换通信方式 | `driver` 提供者，必要时配套 `link_auth` | 协议及业务应用 |
| 更换身份或目录服务 | 下表中受影响的提供者 | 其余兼容的提供者 |

Gateway 在启动时先注册提供者，再校验绑定配置，最后加载应用并检查所有绑定已认领。**注册提供者不会打开连接**，应用调用 `await port.start()` 才会启动驱动。

### 1. 提供者插件入口

在扩展搜索目录下为插件建立独立子目录。用 `extension.yaml` 声明 `name: demo-codec` 和 `package_type: peer`，在同目录的 `extension.py` 中实现同步函数 `create_peer_extension()`。返回一个 `PeerProvider` 或由它们组成的列表、元组。此入口不调用应用注册函数。

```python
from agent_gateway.extensions.sdk.peer import PeerProvider
from .demo_codec import DemoCodec

def create_peer_extension():
    return PeerProvider("protocol", "demo", DemoCodec,
                        requires=frozenset({"bidirectional", "utf8", "mutual-tls"}))
```

示例假设同目录的 `demo_codec.py` 提供 `DemoCodec` 类。`PeerProvider(kind, name, create, provides, requires)` 的前三项必填。

- `kind` 是下表的角色，`name` 是配置中选择它的 `id`。同一角色下名称唯一，也不能覆盖内置项。
- `create(options, scope)` 是同步工厂。应用认领时，Gateway 传入该角色的配置字典和 `PeerScope`，返回非空实例。作用域包含本机节点、信任域、协议、线版本、角色、对端表、帧上限、并发上限和超时秒数。每个绑定须创建独立的驱动实例。
- `provides` 和 `requires` 默认为空集合。同一绑定选中的提供者共同满足全部依赖。例如内置 `direct-ws` 提供 `bidirectional`、`utf8`、`tls-peer`，`mtls` 要求 `tls-peer` 并提供 `mutual-tls`。
- 可选同步方法 `attach(context)` 接收应用认领时传入的上下文。若上下文有 `for_provider(kind)`，则传入其返回值。

### 2. 各类提供者的接口

下表中标有 `async` 的方法由 Gateway 等待执行，其余方法同步调用。校验不通过时抛出异常，尤其是 `verify` 和 `check`，返回 `False` 不会阻止投递。

| 角色 | 实例接口 | 功能 |
| --- | --- | --- |
| `protocol` 发出 | `prepare(actor, remote, message) → PeerEnvelope`、`seal(envelope, signature) → bytes` | 生成含待签名字节 `signed` 的信封，再将签名封入传输帧。默认驱动要求字节可按 UTF-8 解码。 |
| `protocol` 接收 | `inspect(data) → PeerEnvelope`、`decode_verified(envelope, sender, local) → PeerMessage`、属性 `replay_window` | 先提取两端身份、密钥 ID、帧 ID、签名和原始待验字节。Gateway 验签后再解码。重放窗口以秒为单位。 |
| `identity` | `acquire(subject)`、`recipient(wire)` | 按本地主体或收件人元组 `(name, version)` 返回有效的本地 `PeerParty`。 |
| `presence` | `open()`、`close()` | 驱动启动前启用本地身份，端口关闭时撤销。 |
| `resolver` | `async resolve(actor, target, *, inbound) → PeerRoute` | 出站按目标主体、入站按发送方名称查询。返回对端身份、已配置节点、允许的密钥 ID 和到期时间（Unix 秒）。 |
| `key_resolver` | `async lookup(local, remote, kid)` | 根据本地身份、远端路由和密钥 ID 取得验签密钥。 |
| `signer` | `async sign(actor, data) → bytes` | 用当前本地身份对待签名字节签名。 |
| `verifier` | `async verify(key, data, signature)` | 验证收到的字节和签名。 |
| `policy` | `check(actor, route)` | 判断是否允许使用该路由。默认 `internal` 仅允许双方处于指定信任域。 |
| `link_auth` | 与驱动约定。使用 `direct-ws` 时提供 `tls` 和 `verify_peer(transport, expected)` | 提供 TLS 上下文并核验对端节点。默认 `mtls` 检查证书指纹。 |
| `driver` | `async start(sink, auth)`、`async write(socket, body)`、`async stop()` | 建立并认证连接、写入帧、停止监听及重连。仅在确定未发出时抛出 `NotPublished`。 |

自定义驱动在认证后调用 `link = sink.opened(node, socket, size)`，连接就绪后调用 `sink.ready(link)`。每帧调用 `sink.received(link, data)`，返回 `False` 表示该帧未被接纳。断开时调用 `sink.lost(link)`。套接字须提供 `closed` 和异步 `close(code=...)`。中继只认证单跳时，仍须校验节点映射与端到端消息签名。

### 3. 应用插件与消息端口

应用另建子目录，在 `extension.yaml` 中声明 `package_type: application`、`name: demo-inbox` 和 `id: inbox`。下面的 `extension.py` 对请求返回简单回执，假设示例协议支持这个消息体。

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

`register_extensions` 先注册应用，再用同一个实例调用 `registry.bind_peer(app, binding, protocol, context=None)`。绑定名、`app.plugin_id`、协议名必须分别匹配配置键、`owner` 和 `protocol.id`。每个绑定只能认领一次。返回应用实例后，加载器调用 `initialize(config)`，退出时管理器调用 `shutdown()`。

| 端口调用 | 用途 |
| --- | --- |
| `port.on_message(handler)`、`await port.start()` | 启动前登记唯一的异步回调。请求和事件以 `PeerInbound` 传入，响应由 Gateway 匹配到等待中的调用。 |
| `port.watch(handler)`、`port.connected` | 可选。同步回调接收 `(node, generation, up)`，返回的函数可取消订阅。事件表示至少一个节点已连接。 |
| `port.actor(subject)` | 启动后取得发送用的本地身份。 |
| `await port.call(actor, target, request, deadline=...)` | 发送 `PeerMessage("request", id, body)`，ID 为字符串或整数，返回匹配响应的消息体。 |
| `await port.reply(item.reply_ref, response)` | 在回调返回前使用一次性句柄，响应类型为 `response` 且 ID 与请求相同。 |
| `await port.send(actor, target, event, deadline=...)` | 发送 `PeerMessage("event", None, body)`，不等待业务回执。 |
| `await port.close()` | 停止驱动并释放端口资源。 |

`deadline` 使用事件循环的绝对单调时间，例如 `asyncio.get_running_loop().time() + port.timeout`。断线只影响该代连接上的请求。发送结果未知时，由应用核对投递结果。

## config-gateway.yaml 配置参考

### 插件绑定示例

以下是 A 端的连接配置模板。假设 `demo-codec` 提供协议，`demo-trust` 以 `directory` 为名提供六类身份和信任服务，`demo-inbox` 提供应用。三者都是示例插件名。使用时替换为已安装插件的名称、提供者 ID、地址、证书路径和实际指纹。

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

B 端将 `node` 改为 `node-b`，`role` 改为 `listen`，监听地址填在 `driver.url`，对端改为 `peers.node-a` 并配置 A 的指纹。两端信任域、协议 ID 和线版本须一致。直连握手使用子协议 `gateway-peer-v2`，通过 HELLO / ACCEPT 校验两端节点、域、协议、线版本、连接 ID 并协商帧上限。

### 必填、条件必填与可选项

下表第一组路径相对于 `extensions`。没有插件通信需求时可省略 `peer_bindings`，或设为 `{}`。

| 字段 | 要求 | 含义 |
| --- | --- | --- |
| `peer_bindings` | 插件通信必填 | 非空映射，键为绑定名，如 `east`。无需设置 `peer_api`。 |
| `extension_dirs` | 可选 | 额外的插件父目录，多个路径用分号分隔。用户插件目录始终参与搜索。 |
| `include_package_extensions` | 可选 | 默认 `true`，设为 `false` 排除包内搜索目录。 |
| `enabled` | 可选 | 省略时不按名称过滤。列表匹配清单 `name`，缺失时使用目录名。须包含应用及全部依赖插件，空列表会跳过所有发现的插件。 |

以下路径相对于 `extensions.peer_bindings.<绑定名>`。角色可写成字符串 ID 或包含 `id` 的映射，有附加字段时使用映射。提供者可在自己的映射中要求额外参数。绑定顶层和 `limits` 不接受未知字段。

| 字段 | 要求 | 含义或默认值 |
| --- | --- | --- |
| `owner`、`trust_domain` | 必填 | 非空的应用 ID 和信任域。 |
| `protocol.id`、`protocol.wire` | 必填 | 协议提供者 ID 和线版本，均为非空字符串。线版本独立于 SDK 版本。 |
| `identity`、`presence`、`resolver`、`key_resolver`、`signer`、`verifier` | 均必填 | 每个角色都要选中已注册的提供者，无全局默认值。 |
| `driver.node`、`driver.role`、`driver.peers` | 均必填 | 任意驱动都需要本机节点名、角色和非空对端映射。每个对端值为映射，节点名非空且不能是本机。 |
| `driver.id` | 可选 | 默认 `direct-ws`，只接受 `listen` 或 `connect`。 |
| `driver.url` / `driver.peers.<节点>.url` | 直连条件必填 | `listen` 填前者，`connect` 为每个对端填后者。仅允许 WSS，不含凭据、查询串或片段。 |
| `driver.backoff` | 可选 | 直连重连间隔默认 1 秒，须大于 0 且不超过 30 秒。 |
| `link_auth` | 取决于驱动 | 整段省略时选用 `mtls`。显式写映射必须有 `id`。**默认直连仍需填写下列证书参数。** |
| `link_auth.ca_file`、`link_auth.cert_file`、`link_auth.key_file` | `mtls` 必填 | 信任的 CA、本端证书及私钥。 |
| `driver.peers.<节点>.sha256` | `mtls` 必填 | 各对端叶证书 DER 的 SHA-256 指纹，64 位小写十六进制，各不相同。 |
| `policy` | 可选 | 默认 `internal`。显式写映射须含 `id`。内置策略的 `require_message_signature` 默认为 `true`，不可关闭。 |
| `limits.max_bytes` | 可选 | 帧上限，默认 1048576 字节，整数 4096–1048576。 |
| `limits.max_inflight` | 可选 | 并发上限，默认 128，整数 1–4096。 |
| `limits.deadline_ms` | 可选 | 超时，默认 10000 毫秒，整数 1–300000。 |

实现依据见 [SDK 类型](../../../agent_gateway/extensions/sdk/peer.py)、[绑定校验](../../../agent_gateway/peer/bindings.py)、[端口调用](../../../agent_gateway/peer/exchange.py)与[绑定测试](../../../tests/unit_tests/extensions/test_peer_exchange.py)。

独立插件可用 `create_private_port(spec, providers)` 创建私有端口。提供者只在该绑定内生效，插件负责启动和关闭端口。

## 内置基础通信

无需插件。peer.mode 默认 auto，配置下列静态信任后启动。未配置时不开放端口。启用完整 OPA 应用时自动让出，应用加载失败不降级。basic 和 plugin 强制选择一种模式，disabled 关闭，冲突配置报错。对端使用 connect 并将 url 移入 peers.node0。替换示例路径和对端证书指纹。回环 API /v1/peer/ 需要 Bearer 令牌，支持 status、send、receive、reply。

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
