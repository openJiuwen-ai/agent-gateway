---
id: S_02_auth_revocation_subscription
title: AgentOS 账户吊销订阅规约
type: S
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [extensions/agentos]
files: [agent_gateway/extensions/agentos/auth_revocation/__init__.py, agent_gateway/extensions/agentos/auth_revocation/assembly.py, agent_gateway/extensions/agentos/auth_revocation/event.py, agent_gateway/extensions/agentos/auth_revocation/watch.py, agent_gateway/extensions/agentos/auth_revocation/service.py, agent_gateway/extensions/agentos/auth_revocation/connections.py, agent_gateway/extensions/agentos/auth_revocation/close.py, agent_gateway/extensions/agentos/auth_revocation/jobs.py, agent_gateway/extensions/agentos/auth_revocation/cron_cleanup.py]
---

# AgentOS 账户吊销订阅规约

## 元信息

| 项 | 值 |
| --- | --- |
| 类型 | spec |
| 编号 / slug | S_02 / auth_revocation_subscription |
| 关联模块 | `agent_gateway/extensions/agentos/auth_revocation` |
| 最近一次修订日期 | 2026-12-31 |
| 关联 feature | [订阅与装配](../../features/F_20261210_1341_agentos_auth_revocation_subscription.md)、[轮次隔离](../../features/F_20261229_1435_revocation-round-isolation.md)、[快照客户端生命周期](../../features/F_20261229_1810_revocation-store-lifecycle.md) |
| 设计依据 | [D-20261210-1341-agentos-auth-revocation](../../designs/active/D-20261210-1341-agentos-auth-revocation/design.md)、[D-20261229-1429-revocation-round-isolation](../../designs/active/D-20261229-1429-revocation-round-isolation/design.md)、[D-20261229-1759-revocation-store-lifecycle](../../designs/active/D-20261229-1759-revocation-store-lifecycle/design.md) |

本规约定义删除记录的格式、Gateway 订阅记录时的行为，订阅向调用方提供的判断依据，以及订阅在 Gateway 进程里的装配。订阅、两个入口的接线、关闭连接和清理定时任务的执行器、停止实例的处理器和分发器都已在仓库中，并由装配（4.2h）接到一起：在一体机运行时下，进程读完删除记录后才开始监听，收到记录后关闭连接、清理定时任务、停止实例；订阅中断超过 30 秒时停止处理请求，直到恢复。还没有验证或仍有限制的地方在第 6 章列出。

## 1. 范围、术语与适用条件

### 1.1 责任范围

- **本规约管：** 记录的键和值的格式与校验；订阅的状态、代次、活性检测、暂停和恢复；失效标记的保留；订阅组件和 etcd 访问组件对调用方的接口；web_proxy 入口按失效标记进行的登记、转发前复核和写出检查；订阅在进程里的装配、启动顺序和关停顺序。
- **本规约不管：** 管理面如何删除用户或沙箱、写入记录；用户工作区的清理；客户端收到关闭码后的行为。

### 1.2 术语与适用条件

- **记录**：管理面每次删除后写入 etcd 的一个 JSON 对象，删用户的记录写在 `/agentos/manager/delete/{user_id}`，删实例的记录写在 `/agentos/manager/delete/{user_id}/{inst_id}`，键的层数区分两种删除。记录含 `user_id`、`user_name`、`scope`、`agent_type` 四个字段，各自带固定租约（`user` 记录 86400 秒，`sandbox` 记录 600 秒）。删除之间互不覆盖。它只是删除通知，不是账户状态的权威来源，也不提供同名账户的冷却。
- **失效标记**：订阅在进程内为某个账户留下的记录。有失效标记的账户被报告为已失效。只有 `user` 记录会产生失效标记。
- **代次**（`epoch`）：订阅开始一轮的累计次数。每开始一轮加一。
- **进度确认**：etcd 对进度请求的回答，表示到某个修订号为止的变更都已经发送给本进程。
- **适用条件**：订阅只在一体机运行时装配，并且要求配置了 etcd 端点、不是企业版（4.2h）。其他部署不装配，两个入口的行为与引入之前一致。以下各节先描述组件被创建并启动之后的行为，4.2h 描述进程何时创建、启动和停止它。

### 1.3 复用与适配边界

| 既有能力 / 权威规约 | 复用的契约及适用条件 | 本模块的适配责任 | 未覆盖的保证与限制入口 |
| --- | --- | --- | --- |
| `common/etcd/client.py` 的 `EtcdJsonClient` | 范围读取，带端点轮换和 TLS 设置 | 用它读取记录的快照；传入 `kv_client` 时端点必须一致，否则构造抛 `ValueError` | 它的 Watch 只返回键值列表，不用于本模块 |
| etcd v3 的 gRPC `Watch` 接口 | 在一条双向流上发送订阅请求和进度请求，按顺序接收事件和进度确认 | 用 `grpc.aio` 实现这条流，请求和响应的 protobuf 编码在模块内完成，不依赖生成的桩代码。它是建立 Watch 的首选方式（4.3） | 端点带路径前缀或查询串、`https` 端点使用自定义证书配置时无法表达，改用 JSON 网关；运行环境没有安装 `grpcio` 时同样回退。还没有在真实 etcd 上运行验证 |
| etcd v3 的 JSON 网关（`/v3/watch`） | 在一个 HTTP 请求上承载一条双向的 Watch 流 | 用 aiohttp 实现这条流：请求体持续写入，响应体持续读取。只在 gRPC 不可用的情形下使用（4.3） | etcd 的部署需要允许这种用法，见第 6 章 |

## 2. 数据结构与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建、更新与释放 |
| --- | --- | --- | --- |
| 账户是否有效 | 全部账户 | Manager 的数据库 | Gateway 不修改。Gateway 通过记录得知用户被删除 |
| 记录 | 租约尚未到期的每次删除（用户，或用户的一种沙箱），每次删除一条 | etcd | 管理面创建，每次删除一个键；租约到期后由 etcd 删除。Gateway 不创建、不删除、不续期 |
| 失效标记 | 本进程内的一个账户 | 订阅对象（仅内存） | 由 `user` 记录创建，内容不可逆；满足不变量 I-3 的条件后删除 |
| 订阅状态 | 本进程的订阅 | 订阅对象（仅内存） | 由订阅在状态转移时更新；进程重启后不保留 |
| Watch 进度 | 单轮快照和 Watch | 本轮工作任务共享的内存状态 | 确认事件、进度屏障、消息队列、待应用时间及活性计时每轮独立，结束后不得复用 |

| 字段 | 类型与默认值 | 语义 | 约束 |
| --- | --- | --- | --- |
| `state` | `SubscriptionState`，初始为 `paused` | 订阅当前所处的状态 | 取值为 `syncing`、`ready`、`paused`，见第 5 章 |
| `epoch` | 整数，初始为 0 | 已经开始的订阅轮数 | 只增不减 |
| `reason` | 字符串，初始为 `not started` | 进入当前状态的原因 | 供日志和排障使用，不是稳定的错误码 |
| `applied_revision` | 整数，初始为 0 | 订阅最近公布的 etcd 修订号 | 有效快照到达前保留上次值；快照重设后仅由本轮推进，不表示清理任务已完成 |
| `unready_since` | 单调时钟读数或 `None`，初始为创建时刻 | 闸门最近一次关闭的时刻 | 就绪时为 `None` |

## 3. 不变量

1. **I-1 不合法的记录跳过：** 记录不符合 4.1 的任一约束时，订阅不应用它，记录一条警告后继续处理后续消息，订阅状态不变。
2. **I-2 失效不可逆：** 账户的失效标记被删除之前，订阅始终把这个账户报告为已失效。记录被删除不改变这一点。
3. **I-3 标记的删除条件：** 失效标记只在同时满足以下三个条件时删除：该账户的记录都已经不在 etcd 中（键被删除）；没有该账户的引用（见 4.2 的 `retain_user`）；从首次标记起已经满 `mark_retention_seconds`（默认 86400 秒）。删除标记不改变任何连接。
4. **I-4 就绪的条件：** 订阅报告就绪，当且仅当本轮的快照已经应用、etcd 已经确认订阅，并且一次进度确认已经按顺序处理完毕。
5. **I-5 按序且幂等：** 就绪之后到达的记录按修订号的顺序处理。同一个账户的第一条 `user` 记录触发一次 `on_revoke`，之后该账户的 `user` 记录（同一条被重读，或另一次删除）不再触发。同一条 `sandbox` 记录（键和修订号都相同）在本进程内只触发一次 `on_sandbox_delete`，不同键的 `sandbox` 记录各触发一次。
6. **I-6 同名隔离：** 账户的匹配只按 UUID 值进行。同一个 username 之后归属新账户时，旧失效标记不影响新账户（`is_revoked` 按小写 UUID 比较）。
7. **I-7 停止：** `stop` 返回之后，订阅不处于就绪状态，`wait_until_ready` 不会返回 `True`。
8. **I-8 端点一致：** 传入 `kv_client` 时，`endpoints` 与它的端点不一致则构造抛 `ValueError`。
9. **I-9 只认记录键：** 键不是 `/agentos/manager/delete/{user_id}` 或 `/agentos/manager/delete/{user_id}/{inst_id}` 的变更不处理，也不告警。

## 4. 接口契约

### 4.1 记录

- **位置与形态：** 删用户的记录写在 `/agentos/manager/delete/{user_id}`，删实例的记录写在 `/agentos/manager/delete/{user_id}/{inst_id}`。键里的 `user_id` 是被删除账户的 UUID，与值里的 `user_id` 是同一个账户，大小写不限。`inst_id` 是被删除沙箱的 ID，也就是注册表实例行里的 `instance_id`；解析结果保存在 `DeletionMark.inst_id` 中，供停止实例时核对是不是同一个沙箱。Gateway 不解释它，只要求它非空且不含 `/`。键里不带 username。值是一个 JSON 对象，恰好含下表四个键，每个键的值都是字符串；消费方去掉首尾空白后使用。

| 字段 | 含义 | 约束 |
| --- | --- | --- |
| `user_id` | 被删除账户的 UUID | 36 字符的 UUID（8-4-4-4-12），消费方归一为小写 |
| `user_name` | 账户的 username | 不能为空 |
| `scope` | 删除的范围 | `user`（删除用户）或 `sandbox`（只删除一种沙箱） |
| `agent_type` | 被删除沙箱的 agent 类型名 | `scope=sandbox` 时不能为空；`scope=user` 时不使用，解析结果中为空字符串 |

- **租约：** 每条记录写入时各自附带固定租约，`user` 记录 86400 秒，`sandbox` 记录 600 秒，不续期。一条记录的租约不受其他记录影响。Gateway 不读取租约。
- **互不覆盖：** 不同账户的记录、同一账户的账户记录与它的各条实例记录、不同实例的记录，键各不相同，新的删除不替换别的删除的记录；etcd 中同时存在的是租约尚未到期的全部记录。同一个沙箱的记录被再次写入时（例如管理面重试），重写的是它自己的键；沙箱重建后 ID 不同，记录写在新键下，不会覆盖旧的记录。
- **消费方：** `parse_deletion_mark(key, value, revision=0)`，由订阅在读取快照和 Watch 变更时调用，返回不可变的 `DeletionMark`，其中的 `key` 是这条记录自己的键。

| 错误 / 边界条件 | 判定位置与时机 | 对外结果 | 状态与副作用 |
| --- | --- | --- | --- |
| 键不是 `/agentos/manager/delete/{user_id}` 或 `/agentos/manager/delete/{user_id}/{inst_id}`，包括只与它们共享前缀的键、实例标识为空的键和层数更多的键 | 解析时 | 抛出 `DeletionMarkError`；订阅不处理这类变更，也不告警 | 不产生任何失效标记 |
| 键里的账户与值里的 `user_id` 不是同一个账户 | 解析时 | 抛出 `DeletionMarkError`；订阅记录警告（`revocation.record_skipped`）后继续 | 不产生任何失效标记，订阅状态不变 |
| 键的层数与值里的 `scope` 不一致，即删用户的记录写在了实例的键下，或删实例的记录写在了账户的键下 | 解析时 | 同上 | 同上 |
| 值不是 UTF-8、不是 JSON、不是 JSON 对象 | 解析时 | 抛出 `DeletionMarkError`；订阅记录警告（`revocation.record_skipped`）后继续 | 不产生任何失效标记，订阅状态不变 |
| 键不是恰好 `user_id`、`user_name`、`scope`、`agent_type` 四个（缺或多），或某个字段的值不是字符串 | 解析时 | 同上 | 同上 |
| `user_id` 不是 UUID、`user_name` 为空、`scope` 不是两个取值之一、`sandbox` 记录的 `agent_type` 为空 | 解析时 | 同上 | 同上 |

### 4.2 订阅 `RevocationSubscription`

- **构造：** `RevocationSubscription(*, store, on_revoke=None, on_sandbox_delete=None, on_state_change=None, progress_interval_seconds=5.0, progress_timeout_seconds=15.0, reconnect_delays=(0.5, 1.0, 2.0, 5.0, 10.0), mark_retention_seconds=86400.0, clock=time.monotonic)`。`progress_interval_seconds` 必须为正且小于 `progress_timeout_seconds`，`reconnect_delays` 不能为空，否则抛出 `ValueError`。
- **调用方与前置条件：** 所有方法和属性都在创建它的事件循环上调用。`store` 提供 4.3 的两个操作。

| 方法 / 属性 | 调用条件 | 结果 | 副作用与异常 |
| --- | --- | --- | --- |
| `await start()` | 无正在运行的后台任务 | 立即返回，订阅在后台开始第一轮 | 正在运行时再次调用不产生第二个后台任务 |
| `await stop()` | 任意 | 订阅进入 `paused`，原因为 `stopped` | 先同步关闸，再最多等待后台任务 5 秒；超过后记录一条告警并返回，任务尚未结束期间 `start` 不会再启动一轮。可以重复调用 |
| `await wait_until_ready(timeout=None)` | 任意 | 就绪时返回 `True`；超过 `timeout` 秒仍未就绪返回 `False` | 每次事件唤醒后复核状态，就绪后停止的时序不会返回 `True` |
| `is_ready`、`state`、`reason`、`epoch`、`applied_revision`、`unready_since` | 任意 | 见第 2 章的字段表 | 无 |
| `is_revoked(user_id)` | 任意 | 该账户是否有失效标记；比较前把入参转小写 | 无 |
| `retain_user(user_id)` | 任意 | 无 | 该账户的引用数加一。用于握手或连接开始时 |
| `release_user(user_id)` | 任意 | 无 | 该账户的引用数减一；减到零时按 I-3 检查是否删除失效标记。没有引用时调用不产生错误 |
| `on_revoke(mark)` | 由订阅调用，`user` 记录每个账户一次 | 返回后订阅才处理下一条消息 | 抛出异常时当前这一轮失败，订阅进入暂停。该账户的失效标记已经生效。长时间不返回同样使这一轮失败 |
| `on_sandbox_delete(mark)` | 由订阅调用，每条 `sandbox` 记录一次（按键及其修订号区分） | 返回后订阅才处理下一条消息 | 抛出异常时当前这一轮失败，订阅进入暂停。不产生失效标记，账户仍然有效。长时间不返回同样使这一轮失败 |
| `on_state_change(state, epoch, reason)` | 由订阅在每次状态变化之后调用 | 可以是普通函数或协程 | 抛出异常或长时间不返回时只记录日志，不影响状态转移和停止 |

### 4.2a 连接索引 `ConnectionIndex`（PR2）

- **构造：** `ConnectionIndex(subscription)`。连接类型是类型参数，各入口登记各自的连接对象。
- **调用方与前置条件：** 方法均为同步，在订阅所在的事件循环上调用。

| 方法 / 属性 | 调用条件 | 结果 | 副作用与异常 |
| --- | --- | --- | --- |
| `register(user_id, connection)` | 握手通过后 | 该账户未失效返回 `True`；已失效返回 `False` | 先 `retain_user` 再查 `is_revoked`；拒绝时不留引用。同一连接重复登记幂等（只占一个引用） |
| `unregister(user_id, connection)` | 连接断开时 | 无 | 摘除连接并 `release_user`；未登记的摘除不做任何事 |
| `connections(user_id)` | 任意 | 该账户的连接元组，按登记顺序 | 无 |
| `is_revoked(user_id)` | 派发前复核 | 与订阅的 `is_revoked` 一致（归一后比较） | 无。入口用它复核，保证复核的闸与放行登记的闸是同一个对象 |
| `user_ids()` | 任意 | 有连接的账户元组，排序 | 无 |
| `all_connections()` | 任意 | 全部账户的连接元组：账户顺序同 `user_ids()`，账户内按登记顺序 | 无 |
| `is_available` | 任意 | `True` 表示本进程对账户有效性的认识足够新，可以处理请求 | 无。装配方在订阅暂停超过 30 秒时把它改为 `False`，订阅重新就绪时改回（4.2i） |
| `set_available(available)` | 仅装配方调用 | 无 | 设置 `is_available`。索引自身不因此关闭或拒绝任何连接 |

UUID 大小写与订阅一致（归一后比较）。失效标记的删除条件（I-3）不受本组件影响：引用只是让失效标记活到引用全部释放。

### 4.2b Web 入口接线（PR3）

- **构造：** `WebChannel(..., revocation_gate=...)`。`revocation_gate` 是 4.2a 的 `ConnectionIndex` 或按同契约实现的替身；`None`（默认）表示未启用，握手与派发的全部吊销检查旁路。
- **身份来源：** 登记与复核用握手认证出的 IAM UUID（`ws.authenticated_user_id`），存于连接属性；路由身份（username）不变。未认证连接（个人版）不登记、不受拦。

| 检查点 | 调用条件 | 结果 | 副作用与异常 |
| --- | --- | --- | --- |
| 握手登记 | `gateway.connect` 放行之后（被扩展拒绝的连接不登记，不留引用） | `register(uuid, ws)` 返回 `False`（账户已失效）即关闭 `1008 "account revoked"` 并结束连接 | 拒绝路径先 `unregister_ws` 摘除路由注册；登记自身的引用语义见 4.2a |
| 派发复核 | 两处：WS 在 `_handle_request_message` 的扩展拦截之前（`gateway.request` 扩展不得先于吊销给出应答）；HTTP 在 `dispatch_web_request` 入口 | 复核失效即回 `ok=False, error="account revoked", code="FORBIDDEN"`，不执行方法 | 复核用连接属性里的 UUID，经 4.2a 的 `is_revoked`；无属性（未登记）不拦 |
| 断开摘除 | 连接收尾 | `unregister(uuid, ws)` | 在 `unregister_ws` 之前执行；未登记的摘除不做任何事 |
| 不可用时的握手 | gate 的 `is_available` 为 `False`（4.2i） | 经 FastAPI 入口进来的握手在被接受之前以 HTTP 503 结束；直接交给 `handle_connection` 的已接受连接以 1013 `account status unavailable` 关闭 | 不登记；关闭之前先 `unregister_ws` |
| 不可用时的请求 | 两处同“派发复核”，先于它检查 | 回 `ok=False, error="account status unavailable", code="SERVICE_UNAVAILABLE"`，不执行方法 | 不论连接是否带有身份都拒绝：这时拒绝的原因与账户无关 |

### 4.2e web_proxy 入口接线（PR5）

第三方 Agent 网页经 web_proxy 转发（每个 `agent_type` 一个端口）。每个被代理的请求都单独经过 IAM 鉴权，所以入口自己就能拿到账户的 IAM UUID，不依赖握手登记。

- **gate 的来源：** 与 4.2b 相同，取 `WebChannel` 的 `revocation_gate`；为 `None` 时本节全部旁路。
- **身份来源：** `_authenticate_web_proxy` 在 IAM 开启时额外返回 token 对应的 IAM UUID。IAM 关闭时没有 UUID，请求不登记、不受拦。路由与沙箱仍按 username 定位，不变。
- **认证成功却没有 UUID：** 吊销只能按 UUID 判断，这样的请求无法判断账户是否已删除。装配了吊销时拒绝，回 401 `{"error": "authenticated user identity is missing", "code": "UNAUTHORIZED"}`，隧道以 1008 `unauthorized` 关闭，与 Web 入口的处理一致；没有装配吊销时保持原来的行为。

| 检查点 | 调用条件 | 结果 | 副作用与异常 |
| --- | --- | --- | --- |
| 转发前登记与复核 | HTTP 在 `_prepare_http` 鉴权之后、解析沙箱之前；WebSocket 隧道在 `_proxy_ws` 鉴权之后 | `register(uuid, 请求或隧道)` 返回 `False`（账户已失效）时，HTTP 回 403 `{"error": "account revoked", "code": "FORBIDDEN"}`，隧道以 1008 `account revoked` 关闭 | 不解析沙箱，不向上游发出请求 |
| 不可用时的请求与隧道 | 与“转发前登记与复核”相同的位置，先于它检查 | gate 不可用时（4.2i），HTTP 回 503 `{"error": "account status unavailable", "code": "SERVICE_UNAVAILABLE"}`，新隧道在握手被接受之前以拒绝应答回 HTTP 503（与 Web 入口一致：被接受之前的 `websocket.close` 会被服务端当作 HTTP 403） | 不登记，不解析沙箱，不向上游发出请求 |
| HTTP 应答复核 | `_proxy_http` 读完上游应答、交给客户端之前 | 复核失效时不把上游内容交给客户端，改回 403；gate 不可用时改回 503 | 沙箱持有与登记照常释放 |
| 流式应答的写出前复核 | `_proxy_http` 收到上游应答、确定是流式应答之后、交给客户端之前 | 复核失效时不开始流，改回 403，与非流式应答一致；gate 不可用时改回 503 | 关闭上游连接；沙箱持有与登记照常释放 |
| HTTP 流式复核 | 流式应答每写出一块之前 | 复核失效，或 gate 变为不可用后停止写出，应答结束 | 流结束时释放沙箱持有与登记 |
| 隧道转发复核 | 上游到浏览器方向，每条消息转发之前 | 复核失效，或 gate 变为不可用后不再转发，隧道结束 | 两个方向的转发任务随之结束 |
| 摘除 | HTTP 在 `_proxy_http` 收尾（流式响应在流结束时）；隧道在 `_proxy_ws` 收尾 | `unregister(uuid, 请求或隧道)` | 转发前的任何提前返回也会摘除 |

登记的对象是请求或隧道本身（HTTP 为 `Request`，WebSocket 为浏览器的 `WebSocket`），保持到这次代理结束，供后续的关闭动作按账户找到它们。

### 4.2f 关闭执行器（PR6）

关闭连接要等待网络，所以不在订阅调用回调的位置进行。`ConnectionCloser(index)` 提供订阅的 `on_revoke` 回调：它只把记录里的账户交给 `BackgroundJobs` 并立即返回，关闭在该账户自己的后台任务里执行。一个账户的连接关闭得再慢，也不会推迟其他账户的记录，也不会触发订阅的看门狗。回调由装配方交给订阅，装配方同时在进程停止时先调用 `drain()` 等待手头的任务，再调用 `aclose()`（见 4.2h）；本组件不启动或停止订阅。

`close_account_connections(index, user_id)` 是在后台任务里执行的动作：按 4.2a 的索引取出该账户在本进程的全部连接，逐个关闭。

| 项 | 定义 |
| --- | --- |
| 关闭方式 | 对每个连接调用 `close(code=1008, reason="account revoked")`，按登记顺序逐个进行 |
| 返回值 | `close` 正常返回的连接数。它不等于客户端实际收到的关闭帧数：例如 Web 入口登记的适配器，在连接已经关闭或发送关闭帧失败时也正常返回 |
| 没有关闭方法的登记对象 | 跳过，不计入。例如被代理的 HTTP 请求：各入口已停止向它交付 |
| 关闭抛出异常 | 记录警告（`revocation.close_failed`，带异常类型和消息），继续关闭其余连接 |
| 关闭超过 5 秒未完成 | 放弃等待并记录警告（`revocation.close_timed_out`），继续关闭其余连接 |
| 与失效标记的关系 | 失效标记在回调之前已经生效，回调的全部结果都不改变它 |
| 耗时 | 没有总时限。最坏情况下一个账户的任务持续“连接数 × 5 秒”，在此期间只占用该账户自己的一个并发名额 |

`BackgroundJobs(work)`（`jobs.py`）供各清理动作共用，每个动作用自己的一个实例，键为账户 UUID：

| 项 | 定义 |
| --- | --- |
| 登记 | `submit(key)` 立即返回，`work(key)` 在后台任务里执行 |
| 按键合并 | 同一个键同时只有一个任务在运行。运行期间再次登记这个键，不启动第二个任务，只在运行中的任务结束后再执行一次：重复到达的记录不会让任务堆积，运行期间到达的请求也不会丢失 |
| 并发上限 | 同时运行的任务不超过 4 个（`DEFAULT_CONCURRENCY`），超出的按登记顺序等待 |
| 失败隔离 | 一个任务抛出异常只记录错误日志，不影响其他任务 |
| 生命周期 | 由装配方持有。`drain()` 等待已登记的任务全部结束；`aclose()` 取消尚未结束的任务并等待它们退出，此后 `submit` 不再接受任务。订阅暂停或重连不取消已登记的任务 |

`close_all_connections(index)` 是同一个动作的另一种用法：以指定的关闭码关闭索引里登记的全部连接，规则与本节相同，用在订阅暂停超过 30 秒的时候（4.2i）。

### 4.2g 定时任务清理（PR7）

删除定时任务要停掉正在执行的任务，并请求 AgentServer 删除它的会话，等待的是网络，所以和关闭连接一样不在订阅调用回调的位置进行。`CronCleaner(controller)` 提供订阅的 `on_revoke` 回调：它只把记录里的账户登记到自己的 `BackgroundJobs`（4.2f）并立即返回，删除在该账户的后台任务里执行。它与关闭连接各用一个 `BackgroundJobs` 实例，删除一个账户的定时任务不会等待另一个账户的连接关闭。回调由装配方交给订阅，装配方同时在进程停止时先调用 `drain()` 等待手头的任务，再调用 `aclose()`（见 4.2h）；本组件不启动或停止订阅。

`delete_account_jobs(controller, mark)` 是在后台任务里执行的动作：删除被删除账户留下的全部定时任务。

| 项 | 定义 |
| --- | --- |
| 找哪些任务 | `CronController.jobs_of_user(identity)` 列出 `user_id` 等于该身份的全部任务，不核对归属，也不做项目准入。先后用记录里的 `user_name` 和 `user_id` 各查一次，每次查询单独处理，同一个任务只删一次 |
| 为什么按 `user_name` 找 | 定时任务记录的是创建它的请求里的 `user_id`，也就是账户的 username，不记录 IAM UUID。再用 `user_id` 查一次，是为了覆盖把 UUID 记进任务的身份的部署 |
| 怎么删 | 逐个调用 `CronController.purge_job(job_id)`，它是供系统清理使用的删除：任务还启用着时先停用它并重载调度器，然后停掉正在执行的任务、删除它的会话，最后删除任务本身并重载调度器。企业版同样停止运行、删除会话；面向用户的 `delete_job` 在企业版只删除任务记录，这个行为不变。`purge_job` 不做归属检查（调用方是系统），也不保留“主动推荐”任务（那是为还能修改设置的用户保留的） |
| 返回值 | 删除成功的任务数。有身份没能查询或有任务没能删除时抛出 `CronCleanupIncomplete`（带没能查询的身份数和没能删除的任务数），此时能删的已经删了 |
| 一个任务删除失败 | 记录警告（`revocation.cron_job_delete_failed`，带异常类型和消息），继续删除其余任务，这一遍结束时按下面两行处理。停止运行、删除会话没有完成时，任务记录不删除，留给下一遍。存储读不到某个任务时（etcd 存储的 `get_job` 此时返回“没有这个任务”），这一遍也按没有删除处理，由下一遍重新列出后再判断 |
| 一个身份查询失败 | 记录警告（`revocation.cron_jobs_unreadable`，带身份、异常类型和消息），继续查询另一个身份，已经找到的任务照常删除。`jobs_of_user` 读不到时抛出异常，不返回空列表：etcd 存储和文件存储普通的 `list_jobs` 在读失败时也返回空列表，那样会把“读失败”当成“该账户没有任务”。etcd 存储用 `list_jobs_read_failure_safe()` 读取，只有 etcd 不可达才报错，单条损坏的记录照旧跳过；其他存储用 `list_jobs(strict=True)` |
| 没有清理完时 | `CronCleaner` 把这个账户再清理一遍，一直继续到清理完为止，进程运行期间不放弃。相邻两遍之间的等待依次是 1 秒、5 秒、30 秒、120 秒，之后保持 5 分钟。每一遍都重新列出该账户的任务，上一遍已经删除的、或者被其他请求删掉的任务，下一遍不会再列出。等待用定时器实现，等待中的账户不占用后台任务的并发名额。前 5 遍逐遍记录警告（`revocation.cron_cleanup_pending`，带遍数、下次重试的间隔、没能查询的身份数和没能删除的任务数），之后每 12 遍记录一次，既不被遗忘也不刷屏。记录在订阅里只应用一次，之后不会再触发这个账户的回调，所以重试由清理器负责。订阅重新开始一轮时，装配方调用 `retry_now()`，让所有还在清理中的账户立即再清理一遍 |
| 耗时 | 一遍没有时限。一次删除受控制器自己的等待限制：等正在执行的任务停止最多 10 秒，请求 AgentServer 删除会话最长 120 秒。清理完之后还要再确认一遍（见下一行） |
| 清理完之后的确认 | 一遍没有查到任务，并不代表这个账户以后也没有任务：账户失效之前已经通过入口检查的请求，可能在这一遍列出任务之后才把任务写入存储。所以账户被查空之后，30 秒后再查一遍（`CONFIRM_DELAY_SECONDS`）；查到任务就删除，并重新开始确认。连续两遍都没有查到任务，这个账户才不再被关注 |
| 身份为空 | `jobs_of_user` 返回空列表，不会把“没有身份”的任务当成某个账户的 |
| 与失效标记的关系 | 失效标记在回调之前已经生效，回调的全部结果都不改变它 |

停掉正在执行的任务时，发往 AgentServer 的中断请求是尽力而为的，发送失败只记录日志。

按 `user_name` 查找意味着：username 被新账户复用后，一条仍在租约内的旧记录会删掉新账户的定时任务。这与停止实例不核对归属是同一个取舍。

### 4.2h 装配（PR9）

`assemble_revocation(config, agent_client, cron_controller)` 把订阅和三个执行器接到一起，返回 `RevocationRuntime`；不满足启用条件时返回 `None`。`assemble_services` 调用它，结果保存在 `GatewayServices.revocation`。

| 项 | 定义 |
| --- | --- |
| 启用条件 | 运行时是一体机（`JIUWENSWARM_RUNTIME_PROFILE=agentos`），不是企业版，并且配置了 etcd 端点（`gateway.cron.etcd_endpoints`，与定时任务存储使用同一个配置项）。三者同时满足才装配，不设单独的开关。一体机运行时没有配置端点时不装配，记录一次警告（`revocation.not_assembled`）后照常启动：没有地方读取删除记录，属于部署问题，不以此拒绝启动 |
| etcd 端点 | 取 `gateway.cron.etcd_endpoints`，不新增地址配置。`EtcdRevocationStore` 用这些端点读取快照和建立 Watch（4.3） |
| 回调 | `on_revoke` 依次调用 `ConnectionCloser.on_revoke`（4.2f）、`CronCleaner.on_revoke`（4.2g）和实例停止分发器；`on_sandbox_delete` 只调用实例停止分发器。三个调用都只登记后台任务并立即返回，顺序不影响结果：关闭连接、清理定时任务和停止实例同时进行。停止实例通过进程的 AgentServer 客户端（一体机下是路由器，提供 `stop_instance` 和 `stop_user_instances`）进行，清理定时任务通过进程里的定时任务控制器进行 |
| 状态变化 | 订阅每进入一次 `ready`，装配方调用一次 `CronCleaner.retry_now()`：上一轮暂停期间没能清理完的账户，此时立即再清理一遍，不等各自的重试间隔 |
| 入口的连接索引 | `revocation.gate` 是订阅的 `ConnectionIndex`（4.2a）。`assemble_web` 把它作为 `revocation_gate` 传给 `WebChannel`，WebSocket 入口和 web_proxy 入口共用这一个通道对象，因此共用同一个索引。没有装配时传入 `None`，两个入口的检查全部旁路 |
| 依赖 | `grpcio` 声明为直接依赖。没有安装它时 Watch 回退到 JSON 网关（4.3），订阅照常工作 |

启动和关停由进程的启动流程负责：

| 时机 | 行为 |
| --- | --- |
| 启动 | `run_single` 在装配 Web 通道之前调用 `RevocationRuntime.start()`：启动订阅，并等待它的第一轮完成（`wait_until_ready`），最多等 30 秒（`STARTUP_READY_TIMEOUT_SECONDS`）。这段时间里没有监听端口，进程不会在不知道哪些账户已删除的情况下处理请求。就绪后记录 `revocation.ready`，启动阶段记为 `revocation_ready` |
| 启动时读不到记录 | 30 秒内没有完成第一轮：记录错误（`revocation.start_timeout`，带等待时长和订阅给出的原因），停止订阅和执行器，`start()` 抛出 `RuntimeError`，进程启动失败。订阅自己会一直重试，这里的时限只决定启动流程等待多久 |
| 关停 | `GatewayServices.stop()` 先停止吊销运行时，再停止定时任务和其余服务：清理会用到定时任务控制器和 AgentServer 客户端，它们此时都还在。顺序是：停止订阅（同步关闸，之后不再登记新的清理）；等待手头的清理，最多 5 秒（`SHUTDOWN_DRAIN_TIMEOUT_SECONDS`）；然后释放：取消还在进行的实例停止尝试，两个执行器的 `aclose()`。等待超时记录警告（`revocation.stop_timeout`），没有完成的清理不在这次关停里继续：记录还在 etcd 里，进程下次启动读到它时再做一遍 |
| 关停时出错 | 吊销运行时的停止抛出异常时记录错误日志（`[App] revocation stop failed`），其余服务照常停止 |
| 快照存储的归属 | `assemble_revocation` 自建的存储归运行时所有。每轮结束释放 Watch，暂停和重连复用快照客户端。直接传给 `RevocationRuntime` 的存储由调用方管理，即使它有 `aclose()` 也不代关 |
| 自建存储的终止 | 正常关停、启动失败或取消、未启动即回滚时，先禁止新的快照读取和开流，丢弃迟到的快照。即使订阅或执行器收尾抛错，仍尝试关闭存储。重复或并发停止共用一次关闭任务；每次另等最多 5 秒，超时或等待者取消不取消该任务。关闭异常不覆盖原异常，超时或失败不保证资源已释放。终止后再调用运行时的 `start()` 抛出 `asyncio.InvalidStateError`，须重新装配；不改变订阅本身的重启规则 |

| 日志事件 | 级别 | 含义 |
| --- | --- | --- |
| `revocation.assembled` | 信息 | 装配完成，带端点数 |
| `revocation.not_assembled` | 警告 | 一体机运行时没有配置 etcd 端点，删除记录不会被读取 |
| `revocation.ready` | 信息 | 启动时第一轮已完成 |
| `revocation.start_timeout` | 错误 | 启动时在时限内没有得到完整的记录视图，进程不启动 |
| `revocation.stop_timeout` | 警告 | 关停时手头的清理没有在时限内结束，已放弃等待 |
| `revocation.store_close_timeout` | 警告 | 自建快照存储的关闭仍在执行，已达到独立等待上限 |
| `revocation.store_close_failed` | 错误 | 关闭自建快照存储抛出异常，记录异常类型，不重试 |

装配所有权的选择与回归证据见[快照客户端实施记录](../../features/F_20261229_1810_revocation-store-lifecycle.md)。

### 4.2i 订阅暂停过久时的入口行为

订阅暂停（第 5 章）期间，进程按暂停前的认识继续处理请求：已有的失效标记继续生效，存量连接保持，新连接照常接入。暂停持续超过 30 秒（`PAUSE_TOLERANCE_SECONDS`）时，进程已经错过了这段时间里的删除记录，不再以此处理请求。

| 项 | 定义 |
| --- | --- |
| 计时 | 从订阅离开 `ready` 的第一次状态通知开始；之后每一轮失败都不重新计时，直到某一轮进入 `ready`。只在进程开始服务之后武装：启动阶段的第一轮不是暂停，它的超时按启动超时报告（4.2h） |
| 超过时限 | 记录错误（`revocation.paused_too_long`，带时限和暂停开始时的原因）；把连接索引标为不可用（`set_available(False)`）；在后台任务里以 1013 `account status unavailable` 关闭索引里登记的全部连接（`close_all_connections`）。关闭的规则与 4.2f 相同：没有 `close` 的登记对象跳过，单个连接关闭失败或超过 5 秒只记录警告（`revocation.unavailable_close_failed`、`revocation.unavailable_close_timed_out`），结束时记录数量（`revocation.unavailable_closed`）。暂停继续下去时不重复执行 |
| 不可用期间 | 入口的行为见 4.2b 和 4.2e：新握手回 HTTP 503，直接交给入口的已接受连接以 1013 关闭，WebSocket 上的请求回 `SERVICE_UNAVAILABLE`；被代理的 HTTP 请求回 503，新隧道在握手被接受之前以 HTTP 503 结束，进行中的流式应答和隧道停止交付 |
| 关闭的范围 | 关闭的是索引里登记的连接，也就是带有账户身份的连接。没有登记身份的连接不会被关闭，它们上面的请求同样被拒绝 |
| 恢复 | 订阅重新进入 `ready`：取消计时，把索引标回可用，记录信息（`revocation.available`）。被关闭的连接由客户端重连，进程不代为恢复 |
| 关停 | 先解除计时（并离开服务状态），再停订阅：订阅停止时通知的最后一次暂停不武装计时，已有的计时也不会在等待订阅停止的期间到期；为暂停执行的关闭任务也被取消，连接由各入口在关停时关闭 |
| 30 秒之内 | 暂停没有超过时限时，对客户端没有可见影响。这段时间里发生的删除要到订阅恢复之后才生效 |
| 客户端 | 1013 和 503 表示稍后重试：客户端保留凭据，退避后重连。1008 则不同，收到它之后客户端应清除凭据 |

### 4.3 etcd 访问 `EtcdRevocationStore` 与 `EtcdWatchStream`

- **`await snapshot(prefix)`**：线性一致地读取前缀下的全部键值，返回 `EtcdRangeResult`。返回值里的修订号是快照的修订号。没有配置端点或请求失败时抛出 `EtcdError`。
- **`open_watch(prefix, start_revision=...)`**：返回一个 `EtcdWatchStream`，用 `async with` 打开。打开时依次尝试各个端点。每个端点优先用 gRPC 建立 Watch，遇到下列情形时改用 JSON 网关：端点带路径前缀、查询串或片段（gRPC 无法表达，而它们属于端点的身份）；端点是 `https`、使用了自定义的证书配置，又没有给出 gRPC 的凭据（自定义的 `SSLContext` 无法转换成 gRPC 的凭据）；运行环境没有安装 `grpcio`。etcd 不接受 gRPC 调用时同样回退，见下表。两种传输对订阅呈现相同的消息和错误，订阅不区分它们。
- **`stream.request_progress()`**：在同一条流上请求一次进度。立即返回，不等待回答。
- **`stream.messages()`**：按 etcd 给出的顺序产出消息，只能迭代一次。

| 消息 | 含义 |
| --- | --- |
| `WatchCreated(watch_id, revision)` | etcd 接受了订阅。订阅在这之前不应该被认为已经建立 |
| `WatchPut(key, value, mod_revision, revision)` | 一个键被写入或更新 |
| `WatchDeleted(key, mod_revision, revision)` | 一个键被删除 |
| `WatchProgress(revision)` | 到 `revision` 为止的变更都已经发送 |

| 错误 / 边界条件 | 对外结果 | 状态与副作用 |
| --- | --- | --- |
| etcd 取消了订阅，包括所需的修订号已被压缩 | 抛出 `EtcdWatchCanceled`，带有原因和压缩修订号 | 流不能再使用 |
| etcd 结束了流 | 抛出 `EtcdWatchClosed` | 流不能再使用 |
| 端点不可达、超过 10 秒没有收到应答；JSON 网关返回的状态码不是 200，或读非 200 应答的错误体失败；gRPC 调用出现“不可用”“未实现”以外的错误 | 打开失败，抛出 `EtcdError`，换下一个端点重试 | 每个端点都失败时抛出最后一个错误；失败的响应总是被关闭 |
| gRPC 调用被 etcd 以“不可用”或“未实现”拒绝 | 这个端点改用 JSON 网关重试 | — |
| 流上有无法解析的内容 | 抛出 `EtcdError` | 流不能再使用 |

etcd 只在订阅已经跟上存储时才回答进度请求，否则不回答。

## 5. 状态与生命周期

| 当前状态 | 输入 / 条件与转移主体 | 下一状态 | 写入 / 事件顺序 | 非法或重复操作 |
| --- | --- | --- | --- | --- |
| `paused`（未启动） | 调用 `start` | `syncing` | 代次加一，通知状态变化 | 正在运行时重复的 `start` 不做任何事 |
| `syncing` | 快照已读取并应用、订阅已确认、进度确认已处理 | `ready` | 先进入状态、打开闸门，状态变化的通知随后发出 | — |
| `syncing` | 任何一步失败，或 15 秒内没有收到带修订号的消息 | `paused` | 记录原因，通知状态变化 | 等待重连间隔后自动开始下一轮 |
| `ready` | 流断开、取消、压缩、静默，已到达的消息超过 15 秒未被应用 | `paused` | 同上 | 同上 |
| `paused`（重连间隔结束） | 订阅自身 | `syncing` | 代次加一 | — |
| 任意 | 调用 `stop` | `paused`，原因为 `stopped` | 先同步进入 `paused` 关闸，再取消后台任务、释放流 | 重复的 `stop` 不做任何事 |

未列出的转移不会发生。`ready` 只能从 `syncing` 进入，也只能回到 `paused`。

每一轮的步骤：

1. 读取快照。用快照核对已有的失效标记：快照里已经没有的记录，视为已经离开 etcd。
2. 从快照修订号加一打开 Watch。读取消息和监测停滞可以与应用快照并行，应用任务先处理快照里的全部记录（已应用过的不再触发回调）。
3. 按序处理排队的消息，等待本轮 etcd 确认订阅。
4. 请求进度，等进度确认被处理。
5. 进入 `ready`。之后每隔 `progress_interval_seconds` 请求一次进度。

一轮结束时先使该轮失效并关闸，再取消读取、应用和监测任务，最多等待它们 5 秒。
仍未退出的任务不能阻止后续轮次恢复；重新取得执行权时必须退出，不得继续拉取或应用旧记录、
改变失效标记与沙箱去重、推进修订号或替新轮确认进度。此前已生效的标记与已登记的清理不回滚。
显式停止后，迟到的快照、Watch 打开结果或清理结果都不能触发就绪或自动重试；再次启动仍按 4.2 等待主任务退出。

重连间隔从 0.5 秒开始逐次加长：第一个没有达到 `ready` 的轮已经等待最短间隔，之后每个未服务的轮取下一个更长的值，最长为 `reconnect_delays` 的最后一个值。一轮曾经达到 `ready` 时，下一轮从最短的间隔开始。

## 6. 适用限制与兼容性

- **暂停后的 30 秒之内按暂停前的认识处理：** 订阅暂停后的 30 秒内，已有的失效标记继续生效，存量连接保持，新连接照常接入；这段时间里发生的删除要到订阅恢复之后才生效。暂停超过 30 秒时进程停止处理请求（4.2i）。
- **已经交给下游的请求不召回：** 账户失效或进程停止处理请求之后，尚未交给下游的请求被拒绝，连接随后关闭；在此之前已经交给下游的请求照常执行完毕。设计 5.7 里的“取消尚未交给下游的请求”和“写出前检查”由关闭连接代替。
- **还没有在真实 etcd 上运行：** 订阅的首次就绪、重连和压缩，以及 gRPC 与 JSON 网关两种传输，目前只在替身和回环服务器上验证过。
- **不再实施：写出前检查与 TUI 接线。** 一体机不向用户提供 TUI 和 ACP 入口；WebSocket 连接在账户失效后由 4.2f 关闭，关闭之后不再有写出。
- **进度确认的前提：** etcd 没有跟上存储时不回答进度请求，订阅会在 15 秒后暂停并重新开始一轮。
- **停止与卡死的回调：** `stop` 同步关闸。`on_revoke` 或 `on_sandbox_delete` 长时间不返回（已到达的消息超过 15 秒未被应用）同样使这一轮失败并关闸；`on_state_change` 卡住只被记录，不阻止关闸。回调因此只登记后台任务（4.2f 的 `BackgroundJobs`），不在其中等待。
- **兼容边界：** 记录只接受 4.1 的形态。其他形态（纯 UUID、带其他字段的 JSON、urn 前缀等）被跳过并告警，对应的删除不会生效。2026-12-15 版的 `/agentos/manager/deleted-user/{username}` 前缀，以及所有删除共用一个固定键 `/agentos/manager/deletion` 的写法，都不再被读取。装配之前没有进程读取过这些记录，没有需要迁移的在途记录。
- **离线超过租期的记录读不到：** 记录只保留一个租期（`user` 记录 24 小时，`sandbox` 记录 10 分钟）。进程离线或订阅暂停的时间超过租期时，这段时间里的记录已经过期，恢复后读不到它们。被删除用户的新连接仍会被 Manager 拒绝；它的定时任务和实例不会被这个进程清理。
- **创建中的沙箱没有 ID：** 实例层的键需要沙箱 ID，而沙箱创建完成之前它还不存在，这时管理面写不出删沙箱的记录。删除用户不受影响，账户层的键不需要沙箱 ID。
- **处理过慢时，被打断的那一条不会补做：** 一条记录的处理超过 15 秒时订阅暂停，并从新的快照开始。排在后面的记录仍在 etcd 中，新一轮会读到并应用它们。被打断的这一条不会在这个进程里重新执行：`user` 记录的失效标记已经生效，写出仍被拦住，但回调没有登记的部分不再执行。回调已经登记的后台任务不受影响，仍会执行。调用方的回调仍应只登记任务并立即返回。
- **重启后的重复执行：** 已应用过哪些记录只保存在进程内。进程重启后仍在租约内的记录会再触发一次回调（`user` 记录触发 `on_revoke`，`sandbox` 记录触发 `on_sandbox_delete`），调用方须保证重复执行无害。
- **删除会话的请求不会为没有实例的用户重建沙箱：** 定时任务的会话保存在用户沙箱的 AgentServer 里，删除会话就是向它发请求。路由器对一般请求是“没有就绪的实例就创建一个”，清理类的请求例外（取消对话、连接关闭通知、删除会话）：没有就绪的实例时直接按成功返回。用户被删除时，实例停止和定时任务清理同时进行，沙箱先被释放也不会因此重建。请求无法定位实例时（信封里没有用户，或者部署按会话划分实例而这个请求不带会话），返回的是路由错误而不是成功：调度器据此保留任务记录，清理之后再试。按会话划分实例（`agent_key_fields` 含 `session_id`）的部署里，这个请求始终定位不到实例，被删除账户的任务会一直重试并告警；这类部署里的会话清理需要另行设计。
- **对 etcd 的要求：** Watch 优先通过 gRPC 建立，Gateway 需要能直连 etcd 的 gRPC 端口。回退到 JSON 网关时，Watch 需要在一个 HTTP 请求上同时写入和读取，请求或响应经过会缓存整个请求体的中间件时，这种用法不能工作。

## 7. 关联规约与验证索引

### 7.1 关联规约

无。管理面发布记录的行为由管理面负责，本仓库没有对应的规约。

### 7.2 验证索引

- 4.1 记录的格式与校验（键的两种形态、键与值在账户和 scope 上一致、四个字段、各种不合法的形态）：`tests/unit_tests/extensions/test_agentos_auth_revocation_event.py`。
- 4.2a 连接索引的接口与引用语义：`tests/unit_tests/extensions/test_agentos_auth_revocation_connections.py`。
- 4.2b Web 入口的握手登记、1008 拒绝、派发阻断与默认关闭旁路：`tests/unit_tests/channel/test_web_revocation_gate.py`。
- 4.2e web_proxy 入口的登记、转发前复核、HTTP 应答与流式复核、隧道转发复核与摘除：`tests/unit_tests/channel/test_web_proxy_revocation_gate.py`。
- 4.3 etcd 访问、流上的消息和错误、非 200 泄漏与端点一致性：`tests/unit_tests/extensions/test_agentos_auth_revocation_watch.py`。
- 4.2f 关闭执行器（1008 关闭、跳过不可关闭的登记对象、失败与超时不影响其余连接、回调按记录里的账户关闭、回调先返回而关闭在后台进行、关闭超时后放弃等待、与真实的订阅一起运行时排在慢账户后面的记录不等它关闭完成）：`tests/unit_tests/extensions/test_agentos_auth_revocation_close.py`。
- 4.2f 后台任务（登记后立即返回、等待全部结束、同一个键同时只运行一个任务、运行期间再次登记只再执行一次、并发上限、失败隔离、关闭后不再接受任务）：`tests/unit_tests/extensions/test_agentos_auth_revocation_jobs.py`。
- 4.2g 定时任务清理（按 username 与 UUID 查找并去重、系统删除在企业版也停止运行和删除会话、读取失败不当作没有任务、没有清理完时一直重试、账户查空后再确认一遍、失败隔离、回调先返回而删除在后台进行、运行期间再次到达的记录让该账户再清理一次、`jobs_of_user` 的身份过滤）：`tests/unit_tests/extensions/test_agentos_auth_revocation_cron_cleanup.py`。其中系统删除和读取方式用真实的 `CronController` 验证，存储和调度器为替身。
- 删除会话的请求在没有就绪实例时不创建沙箱、实例就绪时照常转发、实例未就绪时直接成功（与取消对话、连接关闭通知相同的处理）；请求无法定位实例时返回路由错误（信封里没有用户、实例按会话划分而不带会话），连接关闭通知在同样情况下仍直接成功：`tests/unit_tests/extensions/test_agentos_router.py`，其中 ADX 控制面为替身。
- 4.2h 装配的启用条件（一体机之外、没有 etcd 端点、企业版都不装配）、端点的来源、装配后的行为（删除账户后关闭连接、清理定时任务、停止实例；删除沙箱只停止那一个实例；新一轮就绪后清理器立即重试）、启动时等待第一轮完成和超时失败、关停的顺序与等待上限、关停后不再清理：`tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py`。其中订阅是真实对象，etcd、定时任务控制器和路由器是替身。
- 4.2i 与 4.2a 的可用状态：索引默认可用、由装配方改写，`all_connections()` 的顺序；暂停在时限内结束时没有任何变化；超过时限后索引标为不可用、全部已登记连接以 1013 关闭并记录原因；订阅重新就绪后恢复可用；计时从第一次暂停开始、不因重试而重新开始；暂停持续时不重复关闭；进程停止时取消计时，订阅停止期间计时不武装也不到期，启动阶段的第一轮不算暂停：`tests/unit_tests/extensions/test_agentos_auth_revocation_connections.py`、`tests/unit_tests/extensions/test_agentos_auth_revocation_close.py`、`tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py`。
- 4.2b 在不可用期间的行为：握手在被接受之前回 503；直接交给入口的连接以 1013 关闭且不登记；WebSocket 和 HTTP 入口的请求回 `SERVICE_UNAVAILABLE`，不论连接是否带有身份：`tests/unit_tests/channel/test_web_revocation_gate.py`。
- 4.2e 在不可用期间的行为：HTTP 请求回 503 且不解析沙箱；等待上游应答和流式应答开始之前的复核改回 503；流式应答和隧道在不可用后停止交付；新隧道在握手被接受之前以拒绝应答回 503：`tests/unit_tests/channel/test_web_proxy_revocation_gate.py`。
- 4.2h 的三处接线（服务装配在一体机之外得到 `None`；Web 通道拿到的是装配对象的连接索引，没有装配时为 `None`；进程读完删除记录之后才装配 Web 通道并监听，读不到时不监听、启动失败）：`tests/unit_tests/gateway/test_application_assembly_contract.py`。
- 3 的不变量、4.2 的接口、第 5 章的状态转移及[迟到任务隔离](../../bugfix/agentos/B_20261229_1435_revocation-round-isolation.md)，以及按 `scope` 分派、不合法记录的跳过、多条记录的快照和 `sandbox` 记录的按键去重：`tests/unit_tests/extensions/test_agentos_auth_revocation_service.py`。
- 4.3 在真实 HTTP 栈上的行为：`tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py`。它面对的是回环服务器上的替身，不是真实的 etcd。
