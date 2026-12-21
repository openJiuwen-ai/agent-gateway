---
id: S_02_auth_revocation_subscription
title: AgentOS 账户吊销订阅规约
type: S
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [extensions/agentos]
files: [agent_gateway/extensions/agentos/auth_revocation/__init__.py, agent_gateway/extensions/agentos/auth_revocation/event.py, agent_gateway/extensions/agentos/auth_revocation/watch.py, agent_gateway/extensions/agentos/auth_revocation/service.py, agent_gateway/extensions/agentos/auth_revocation/connections.py]
---

# AgentOS 账户吊销订阅规约

## 元信息

| 项 | 值 |
| --- | --- |
| 类型 | spec |
| 编号 / slug | S_02 / auth_revocation_subscription |
| 关联模块 | `agent_gateway/extensions/agentos/auth_revocation` |
| 最近一次修订日期 | 2026-12-16 |
| 关联 feature | [F_20261210_1341_agentos_auth_revocation_subscription](../../features/F_20261210_1341_agentos_auth_revocation_subscription.md) |
| 设计依据 | [D-20261210-1341-agentos-auth-revocation](../../designs/active/D-20261210-1341-agentos-auth-revocation/design.md) |

本规约定义用户删除标记的格式、Gateway 订阅标记时的行为，以及订阅向调用方提供的判断依据。目前完成的只有订阅组件本身。把订阅接到连接失效、实例停止和定时任务清理上的工作尚未完成，这些条款在第 6 章标为待实现。

## 1. 范围、术语与适用条件

### 1.1 责任范围

- **本规约管：** 标记的键和值的格式与校验；订阅的状态、代次、活性检测、暂停和恢复；失效标记的保留；订阅组件和 etcd 访问组件对调用方的接口。
- **本规约不管：** 管理面如何删除用户、写入标记和执行同名冷却；用户工作区、实例和定时任务的清理（待实现，见第 6 章）；客户端收到关闭码后的行为。

### 1.2 术语与适用条件

- **标记**：管理面删除用户提交后写入 etcd 的一条记录，键为 `/agentos/manager/deleted-user/{username}`，值为被删除账户的 UUID，带有固定 86400 秒的租约。它同时充当删除通知和同名冷却缓存。
- **失效标记**：订阅在进程内为某个账户留下的记录。有失效标记的账户被报告为已失效。
- **代次**（`epoch`）：订阅开始一轮的累计次数。每开始一轮加一。
- **进度确认**：etcd 对进度请求的回答，表示到某个修订号为止的变更都已经发送给本进程。
- **适用条件**：订阅由调用方启动和停止。订阅目前没有被装配进 Gateway 进程，以下条款描述的是组件被创建并启动之后的行为。

### 1.3 复用与适配边界

| 既有能力 / 权威规约 | 复用的契约及适用条件 | 本模块的适配责任 | 未覆盖的保证与限制入口 |
| --- | --- | --- | --- |
| `common/etcd/client.py` 的 `EtcdJsonClient` | 范围读取，带端点轮换和 TLS 设置 | 用它读取标记的快照；传入 `kv_client` 时端点必须一致，否则构造抛 `ValueError` | 它的 Watch 只返回键值列表，不用于本模块 |
| etcd v3 的 JSON 网关（`/v3/watch`） | 在一个 HTTP 请求上承载一条双向的 Watch 流 | 用 aiohttp 实现这条流：请求体持续写入，响应体持续读取 | etcd 的部署需要允许这种用法，见第 6 章 |

## 2. 数据结构与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建、更新与释放 |
| --- | --- | --- | --- |
| 账户是否有效 | 全部账户 | Manager 的数据库 | Gateway 不修改。Gateway 通过标记得知用户被删除 |
| 标记 | 一次用户删除，保留 86400 秒 | etcd | 管理面创建；租约到期后由 etcd 删除。Gateway 不创建、不删除、不续期 |
| 失效标记 | 本进程内的一个账户 | 订阅对象（仅内存） | 由标记创建，内容不可逆；满足不变量 I-3 的条件后删除 |
| 订阅状态 | 本进程的订阅 | 订阅对象（仅内存） | 由订阅在状态转移时更新；进程重启后不保留 |

| 字段 | 类型与默认值 | 语义 | 约束 |
| --- | --- | --- | --- |
| `state` | `SubscriptionState`，初始为 `paused` | 订阅当前所处的状态 | 取值为 `syncing`、`ready`、`paused`，见第 5 章 |
| `epoch` | 整数，初始为 0 | 已经开始的订阅轮数 | 只增不减 |
| `reason` | 字符串，初始为 `not started` | 进入当前状态的原因 | 供日志和排障使用，不是稳定的错误码 |
| `applied_revision` | 整数，初始为 0 | 本轮已经处理到的 etcd 修订号 | 就绪之前表示快照或最近一条消息的修订号 |
| `unready_since` | 单调时钟读数或 `None`，初始为创建时刻 | 闸门最近一次关闭的时刻 | 就绪时为 `None` |

## 3. 不变量

1. **I-1 不理解的标记既不应用也不跳过：** 标记不符合 4.1 的任一约束时，订阅不应用它，并结束当前这一轮、进入暂停。
2. **I-2 失效不可逆：** 账户的失效标记被删除之前，订阅始终把这个账户报告为已失效。标记的键被删除不改变这一点。
3. **I-3 标记的删除条件：** 失效标记只在同时满足以下三个条件时删除：标记已经不在 etcd 中；没有该账户的引用（见 4.2 的 `retain_user`）；从首次标记起已经满 `mark_retention_seconds`（默认 86400 秒）。删除标记不改变任何连接。
4. **I-4 就绪的条件：** 订阅报告就绪，当且仅当本轮的快照已经应用、etcd 已经确认订阅，并且一次进度确认已经按顺序处理完毕。
5. **I-5 按序且幂等：** 就绪之后到达的标记按修订号的顺序处理。同一个账户的第一条标记触发一次 `on_revoke`，之后的标记不再触发。
6. **I-6 同名隔离：** 匹配只按 UUID 值进行。同一个 username 在租约到期后归属新账户时，旧失效标记不影响新账户（`is_revoked` 按小写 UUID 比较）。
7. **I-7 停止：** `stop` 返回之后，订阅不处于就绪状态，`wait_until_ready` 不会返回 `True`。
8. **I-8 端点一致：** 传入 `kv_client` 时，`endpoints` 与它的端点不一致则构造抛 `ValueError`。

## 4. 接口契约

### 4.1 标记

- **位置与形态：** etcd 的键 `/agentos/manager/deleted-user/{username}`，值为纯 UUID 字符串（36 字符，大小写归一为小写）。username 是键在前缀之后的最后一段，其中不能再有斜杠，也不含空白与控制字符，长度 1 到 128。
- **消费方：** `parse_deleted_user_mark`，由订阅在读取快照和 Watch 变更时调用。

| 错误 / 边界条件 | 判定位置与时机 | 对外结果 | 状态与副作用 |
| --- | --- | --- | --- |
| 键不在 `/agentos/manager/deleted-user/` 前缀内，或 username 不是单段路径、含空白、超长、非 UTF-8 | 解析时 | 抛出 `DeletedUserMarkError` | 不产生任何失效标记 |
| 值不是 UTF-8 或不是 UUID（含括号、urn 前缀、JSON 封装、多余空白等） | 解析时 | 抛出 `DeletedUserMarkError` | 不产生任何失效标记 |

### 4.2 订阅 `RevocationSubscription`

- **构造：** `RevocationSubscription(*, store, on_revoke=None, on_state_change=None, progress_interval_seconds=5.0, progress_timeout_seconds=15.0, reconnect_delays=(0.5, 1.0, 2.0, 5.0, 10.0), mark_retention_seconds=86400.0, clock=time.monotonic)`。`progress_interval_seconds` 必须为正且小于 `progress_timeout_seconds`，`reconnect_delays` 不能为空，否则抛出 `ValueError`。
- **调用方与前置条件：** 所有方法和属性都在创建它的事件循环上调用。`store` 提供 4.3 的两个操作。

| 方法 / 属性 | 调用条件 | 结果 | 副作用与异常 |
| --- | --- | --- | --- |
| `await start()` | 无正在运行的后台任务 | 立即返回，订阅在后台开始第一轮 | 正在运行时再次调用不产生第二个后台任务 |
| `await stop()` | 任意 | 订阅进入 `paused`，原因为 `stopped` | 先同步关闸，再最多等待后台任务 5 秒；超过后记录一条告警并返回，任务尚未结束期间 `start` 不会再启动一轮。可以重复调用 |
| `await wait_until_ready(timeout=None)` | 任意 | 就绪时返回 `True`；超过 `timeout` 秒仍未就绪返回 `False` | 每次事件唤醒后复核状态，就绪后停止的时序不会返回 `True` |
| `is_ready`、`state`、`reason`、`epoch`、`applied_revision`、`unready_since` | 任意 | 见第 2 章的字段表 | 无 |
| `is_revoked(user_id)` | 任意 | 该账户是否有失效标记；比较前把入参转小写 | 无 |
| `retain_user(user_id)` | 任意 | 无 | 该账户的引用数加一。用于握手或连接开始时 |
| `release_user(user_id)` | 任意 | 无 | 该账户的引用数减一；减到零时按 I-3 检查是否删除标记。没有引用时调用不产生错误 |
| `on_revoke(mark)` | 由订阅调用，每个账户一次 | 返回后订阅才处理下一条消息 | 抛出异常时当前这一轮失败，订阅进入暂停。该账户的失效标记已经生效。长时间不返回同样使这一轮失败 |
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

UUID 大小写与订阅一致（归一后比较）。标记的删除条件（I-3）不受本组件影响：引用只是让标记活到引用全部释放。

### 4.2b Web 入口接线（PR3）

- **构造：** `WebChannel(..., revocation_gate=...)`。`revocation_gate` 是 4.2a 的 `ConnectionIndex` 或按同契约实现的替身；`None`（默认）表示未启用，握手与派发的全部吊销检查旁路。
- **身份来源：** 登记与复核用握手认证出的 IAM UUID（`ws.authenticated_user_id`），存于连接属性；路由身份（username）不变。未认证连接（个人版）不登记、不受拦。

| 检查点 | 调用条件 | 结果 | 副作用与异常 |
| --- | --- | --- | --- |
| 握手登记 | `gateway.connect` 放行之后（被扩展拒绝的连接不登记，不留引用） | `register(uuid, ws)` 返回 `False`（账户已失效）即关闭 `1008 "account revoked"` 并结束连接 | 拒绝路径先 `unregister_ws` 摘除路由注册；登记自身的引用语义见 4.2a |
| 派发复核 | 两处：WS 在 `_handle_request_message` 的扩展拦截之前（`gateway.request` 扩展不得先于吊销给出应答）；HTTP 在 `dispatch_web_request` 入口 | 复核失效即回 `ok=False, error="account revoked", code="FORBIDDEN"`，不执行方法 | 复核用连接属性里的 UUID，经 4.2a 的 `is_revoked`；无属性（未登记）不拦 |
| 断开摘除 | 连接收尾 | `unregister(uuid, ws)` | 在 `unregister_ws` 之前执行；未登记的摘除不做任何事 |

### 4.3 etcd 访问 `EtcdRevocationStore` 与 `EtcdWatchStream`

- **`await snapshot(prefix)`**：线性一致地读取前缀下的全部键值，返回 `EtcdRangeResult`。返回值里的修订号是快照的修订号。没有配置端点或请求失败时抛出 `EtcdError`。
- **`open_watch(prefix, start_revision=...)`**：返回一个 `EtcdWatchStream`，用 `async with` 打开。打开时依次尝试各个端点。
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
| 端点不可达、返回的状态码不是 200、超过 10 秒没有收到状态码，或读非 200 应答的错误体失败 | 打开失败，抛出 `EtcdError`，换下一个端点重试 | 每个端点都失败时抛出最后一个错误；失败的响应总是被关闭 |
| 流上有无法解析的内容 | 抛出 `EtcdError` | 流不能再使用 |

etcd 只在订阅已经跟上存储时才回答进度请求，否则不回答。

## 5. 状态与生命周期

| 当前状态 | 输入 / 条件与转移主体 | 下一状态 | 写入 / 事件顺序 | 非法或重复操作 |
| --- | --- | --- | --- | --- |
| `paused`（未启动） | 调用 `start` | `syncing` | 代次加一，通知状态变化 | 正在运行时重复的 `start` 不做任何事 |
| `syncing` | 快照已读取并应用、订阅已确认、进度确认已处理 | `ready` | 先进入状态、打开闸门，状态变化的通知随后发出 | — |
| `syncing` | 任何一步失败，或 15 秒内没有收到带修订号的消息 | `paused` | 记录原因，通知状态变化 | 等待重连间隔后自动开始下一轮 |
| `ready` | 流断开、取消、压缩、静默，已到达的消息超过 15 秒未被应用，或标记无法处理 | `paused` | 同上 | 同上 |
| `paused`（重连间隔结束） | 订阅自身 | `syncing` | 代次加一 | — |
| 任意 | 调用 `stop` | `paused`，原因为 `stopped` | 先同步进入 `paused` 关闸，再取消后台任务、释放流 | 重复的 `stop` 不做任何事 |

未列出的转移不会发生。`ready` 只能从 `syncing` 进入，也只能回到 `paused`。

每一轮的步骤：

1. 读取快照。用快照核对已有的失效标记：快照里已经没有的标记，视为已经离开 etcd。
2. 应用快照里的全部标记，然后从快照修订号加一开始订阅。
3. 等待 etcd 确认订阅。这期间到达的标记照常处理。
4. 请求进度，等进度确认被处理。
5. 进入 `ready`。之后每隔 `progress_interval_seconds` 请求一次进度。

重连间隔从 0.5 秒开始逐次加长：第一个没有达到 `ready` 的轮已经等待最短间隔，之后每个未服务的轮取下一个更长的值，最长为 `reconnect_delays` 的最后一个值。一轮曾经达到 `ready` 时，下一轮从最短的间隔开始。

## 6. 适用限制与兼容性

- **当前限制：接线尚未在生产装配。** PR3 已把 Web 入口接到 4.2a 的索引（构造注入，默认 None 即旁路），但 `revocation_gate` 的生产装配方（订阅启动、etcd 端点）属于装配批；`revocation_gate` 为 None 时 Web 入口行为与未引入时一致。以下能力仍待实现：
  - 收到标记后按原 UUID 关闭存量连接（PR6）、停止写出投递（PR4）；
  - 取消本地待执行请求、清理该用户定时任务、停止旧用户实例；
  - 断线发现后以 1013 关闭存量连接，新请求返回 503。
- **进度确认的前提：** etcd 没有跟上存储时不回答进度请求，订阅会在 15 秒后暂停并重新开始一轮。
- **停止与卡死的回调：** `stop` 同步关闸。`on_revoke` 长时间不返回（已到达的消息超过 15 秒未被应用）同样使这一轮失败并关闸；`on_state_change` 卡住只被记录，不阻止关闸。
- **兼容边界：** 标记值只接受纯 UUID。其他形态（JSON 封装、urn 等）使订阅暂停。
- **对 etcd 的要求：** Watch 需要在一个 HTTP 请求上同时写入和读取。请求或响应经过会缓存整个请求体的中间件时，这种用法不能工作。

## 7. 关联规约与验证索引

### 7.1 关联规约

无。管理面发布标记的行为由管理面负责，本仓库没有对应的规约。

### 7.2 验证索引

- 4.1 标记的格式与校验：`tests/unit_tests/extensions/test_agentos_auth_revocation_event.py`。
- 4.2a 连接索引的接口与引用语义：`tests/unit_tests/extensions/test_agentos_auth_revocation_connections.py`。
- 4.2b Web 入口的握手登记、1008 拒绝、派发阻断与默认关闭旁路：`tests/unit_tests/channel/test_web_revocation_gate.py`。
- 4.3 etcd 访问、流上的消息和错误、非 200 泄漏与端点一致性：`tests/unit_tests/extensions/test_agentos_auth_revocation_watch.py`。
- 3 的不变量、4.2 的接口和第 5 章的状态转移：`tests/unit_tests/extensions/test_agentos_auth_revocation_service.py`。
- 4.3 在真实 HTTP 栈上的行为：`tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py`。它面对的是回环服务器上的替身，不是真实的 etcd。
