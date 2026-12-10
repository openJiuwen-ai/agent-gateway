---
id: S_02_auth_revocation_subscription
title: AgentOS 账户吊销订阅规约
type: S
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [extensions/agentos]
files: [agent_gateway/extensions/agentos/auth_revocation/__init__.py, agent_gateway/extensions/agentos/auth_revocation/event.py, agent_gateway/extensions/agentos/auth_revocation/watch.py, agent_gateway/extensions/agentos/auth_revocation/service.py]
---

# AgentOS 账户吊销订阅规约

## 元信息

| 项 | 值 |
| --- | --- |
| 类型 | spec |
| 编号 / slug | S_02 / auth_revocation_subscription |
| 关联模块 | `agent_gateway/extensions/agentos/auth_revocation` |
| 最近一次修订日期 | 2026-12-10 |
| 关联 feature | [F_20261210_1341_agentos_auth_revocation_subscription](../../features/F_20261210_1341_agentos_auth_revocation_subscription.md) |
| 设计依据 | [D-20261210-1341-agentos-auth-revocation](../../designs/active/D-20261210-1341-agentos-auth-revocation/design.md) |

本规约定义账户删除通知的格式、Gateway 订阅通知时的行为，以及订阅向调用方提供的判断依据。目前完成的只有订阅组件本身。把订阅接到连接登记、请求派发和进程装配上的工作尚未完成，这些条款在第 6 章标为待实现。

## 1. 范围、术语与适用条件

### 1.1 责任范围

- **本规约管：** 通知的键和值的格式与校验；订阅的状态、代次、活性检测、暂停和恢复；失效标记的保留；订阅组件和 etcd 访问组件对调用方的接口。
- **本规约不管：** 管理面如何禁用账户和发布通知；用户工作区、沙箱和定时任务的清理；连接与流的登记和关闭，以及存量凭据的校准（待实现，见第 6 章）；客户端收到关闭码后的行为。

### 1.2 术语与适用条件

- **认证域**：一套账户体系在部署中选定的标识，1 到 63 个小写字母、数字或中间的连字符。它决定订阅哪一段 etcd 键。
- **通知**：管理面禁用账户后写入 etcd 的一条记录，带有固定 1800 秒的租约。通知只用于告知，不是账户状态的权威来源。
- **失效标记**：订阅在进程内为某个账户留下的记录。有失效标记的账户被报告为已失效。
- **代次**（`epoch`）：订阅开始一轮的累计次数。每开始一轮加一。
- **进度确认**：etcd 对进度请求的回答，表示到某个修订号为止的变更都已经发送给本进程。
- **适用条件**：订阅按认证域创建，由调用方启动和停止。订阅目前没有被装配进 Gateway 进程，以下条款描述的是组件被创建并启动之后的行为。

### 1.3 复用与适配边界

| 既有能力 / 权威规约 | 复用的契约及适用条件 | 本模块的适配责任 | 未覆盖的保证与限制入口 |
| --- | --- | --- | --- |
| `common/etcd/client.py` 的 `EtcdJsonClient` | 范围读取，带端点轮换和 TLS 设置 | 用它读取通知的快照 | 它的 Watch 只返回键值列表，不用于本模块 |
| etcd v3 的 JSON 网关（`/v3/watch`） | 在一个 HTTP 请求上承载一条双向的 Watch 流 | 用 aiohttp 实现这条流：请求体持续写入，响应体持续读取 | etcd 的部署需要允许这种用法，见第 6 章 |

## 2. 数据结构与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建、更新与释放 |
| --- | --- | --- | --- |
| 账户是否有效 | 一个账户体系的全部账户 | Manager 的数据库 | Gateway 不修改。Gateway 通过通知得知账户被删除 |
| 通知 | 一个认证域内的一次账户删除，保留 1800 秒 | etcd | 管理面创建；租约到期后由 etcd 删除。Gateway 不创建、不删除、不续期 |
| 失效标记 | 本进程、本认证域内的一个账户 | 订阅对象（仅内存） | 由通知创建，内容不可逆；满足不变量 I-3 的条件后删除 |
| 订阅状态 | 本进程、本认证域的订阅 | 订阅对象（仅内存） | 由订阅在状态转移时更新；进程重启后不保留 |

| 字段 | 类型与默认值 | 语义 | 约束 |
| --- | --- | --- | --- |
| `state` | `SubscriptionState`，初始为 `paused` | 订阅当前所处的状态 | 取值为 `syncing`、`ready`、`paused`，见第 5 章 |
| `epoch` | 整数，初始为 0 | 已经开始的订阅轮数 | 只增不减 |
| `reason` | 字符串，初始为 `not started` | 进入当前状态的原因 | 供日志和排障使用，不是稳定的错误码 |
| `applied_revision` | 整数，初始为 0 | 本轮已经处理到的 etcd 修订号 | 就绪之前表示快照或最近一条消息的修订号 |
| `unready_since` | 单调时钟读数或 `None`，初始为创建时刻 | 闸门最近一次关闭的时刻 | 就绪时为 `None` |

## 3. 不变量

1. **I-1 不理解的通知既不应用也不跳过：** 通知不符合 4.1 的任一约束时，订阅不应用它，并结束当前这一轮、进入暂停。
2. **I-2 失效不可逆：** 账户的失效标记被删除之前，订阅始终把这个账户报告为已失效。通知的键被删除不改变这一点。
3. **I-3 标记的删除条件：** 失效标记只在同时满足以下三个条件时删除：通知已经不在 etcd 中；没有该账户的引用（见 4.2 的 `retain_user`）；从首次标记起已经满 `mark_retention_seconds`（默认 1800 秒）。删除标记不改变任何连接。
4. **I-4 就绪的条件：** 订阅报告就绪，当且仅当本轮的快照已经应用、etcd 已经确认订阅，并且一次进度确认已经按顺序处理完毕。
5. **I-5 按序且幂等：** 就绪之后到达的通知按修订号的顺序处理。同一个账户的第一条通知触发一次 `on_revoke`，之后的通知不再触发。
6. **I-6 代次：** 每开始一轮订阅，代次加一。
7. **I-7 停止：** `stop` 返回之后，订阅不处于就绪状态，`wait_until_ready` 不会返回 `True`。

## 4. 接口契约

### 4.1 通知

- **位置与形态：** etcd 的键 `/mindagent/{认证域}/auth/revocations/{事件 ID}`，值为 JSON 对象。事件 ID 是键在前缀之后的最后一段，其中不能再有斜杠。
- **消费方：** `parse_revocation_event`，由订阅在读取快照和 Watch 变更时调用。

| 字段 | 类型、必填与默认值 | 约束 | 语义 |
| --- | --- | --- | --- |
| `schema_version` | 整数，必填 | 必须等于 1 | 通知格式的版本 |
| `event_id` | 字符串，必填 | 必须与键的事件 ID 相同 | 通知的标识 |
| `user_id` | 字符串，必填 | 1 到 128 个字符，不含空白和控制字符 | 被删除账户的 IAM 用户 ID |
| `event_type` | 字符串，必填 | 必须是 `USER_DELETED` | 事件的类型 |
| `occurred_at` | 字符串，可选，缺省为空 | 无 | 首次禁用的时间，只用于审计 |

| 错误 / 边界条件 | 判定位置与时机 | 对外结果 | 状态与副作用 |
| --- | --- | --- | --- |
| 键不在本认证域的前缀内，或事件 ID 不是单段路径 | 解析时 | 抛出 `RevocationEventError` | 不产生任何标记 |
| 值不是 JSON 对象，或任一字段不符合上表 | 解析时 | 抛出 `RevocationEventError` | 不产生任何标记 |
| 值里有本规约没有列出的字段 | 解析时 | 正常返回 | 忽略多余的字段 |

事件 ID 的允许范围是 1 到 128 个字符，首位为字母或数字，其余为字母、数字、`.`、`_` 或 `-`。

### 4.2 订阅 `RevocationSubscription`

- **构造：** `RevocationSubscription(*, auth_domain, store, on_revoke=None, calibrate=None, on_state_change=None, progress_interval_seconds=5.0, progress_timeout_seconds=15.0, reconnect_delays=(0.5, 1.0, 2.0, 5.0, 10.0), mark_retention_seconds=1800.0, clock=time.monotonic)`。`progress_interval_seconds` 必须为正且小于 `progress_timeout_seconds`，`reconnect_delays` 不能为空，否则抛出 `ValueError`。
- **调用方与前置条件：** 所有方法和属性都在创建它的事件循环上调用。`store` 提供 4.3 的两个操作。

| 方法 / 属性 | 调用条件 | 结果 | 副作用与异常 |
| --- | --- | --- | --- |
| `await start()` | 无正在运行的后台任务 | 立即返回，订阅在后台开始第一轮 | 正在运行时再次调用不产生第二个后台任务 |
| `await stop()` | 任意 | 订阅进入 `paused`，原因为 `stopped` | 先同步关闸，再最多等待后台任务 5 秒；超过后记录一条告警并返回，任务尚未结束期间 `start` 不会再启动一轮。可以重复调用 |
| `await wait_until_ready(timeout=None)` | 任意 | 就绪时返回 `True`；超过 `timeout` 秒仍未就绪返回 `False` | 每次事件唤醒后复核状态，就绪后停止的时序不会返回 `True` |
| `is_ready`、`state`、`reason`、`epoch`、`applied_revision`、`unready_since` | 任意 | 见第 2 章的字段表 | 无 |
| `is_revoked(user_id)` | 任意 | 该账户是否有失效标记；只有通知命名的账户才会有失效标记 | 无 |
| `retain_user(user_id)` | 任意 | 无 | 该账户的引用数加一。用于握手或连接开始时 |
| `release_user(user_id)` | 任意 | 无 | 该账户的引用数减一；减到零时按 I-3 检查是否删除标记。没有引用时调用不产生错误 |
| `on_revoke(event)` | 由订阅调用，每个账户一次 | 返回后订阅才处理下一条消息 | 抛出异常时当前这一轮失败，订阅进入暂停。该账户的失效标记已经生效。长时间不返回同样使这一轮失败 |
| `calibrate(epoch)` | 由订阅在每轮就绪之前调用 | 返回表示校准完成，订阅继续请求进度 | 抛出异常时当前这一轮失败，订阅进入暂停。它的执行时间不受订阅限制 |
| `on_state_change(state, epoch, reason)` | 由订阅在每次状态变化之后调用 | 可以是普通函数或协程 | 抛出异常或长时间不返回时只记录日志，不影响状态转移和停止 |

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
| 端点不可达、返回的状态码不是 200、超过 10 秒没有收到状态码 | 打开失败，抛出 `EtcdError`，换下一个端点重试 | 每个端点都失败时抛出最后一个错误 |
| 流上有无法解析的内容 | 抛出 `EtcdError` | 流不能再使用 |

etcd 只在订阅已经跟上存储时才回答进度请求，否则不回答。

## 5. 状态与生命周期

| 当前状态 | 输入 / 条件与转移主体 | 下一状态 | 写入 / 事件顺序 | 非法或重复操作 |
| --- | --- | --- | --- | --- |
| `paused`（未启动） | 调用 `start` | `syncing` | 代次加一，通知状态变化 | 正在运行时重复的 `start` 不做任何事 |
| `syncing` | 快照已读取并应用、订阅已确认、进度确认已处理 | `ready` | 先进入状态、打开闸门，状态变化的通知随后发出 | — |
| `syncing` | 任何一步失败，或 15 秒内没有收到带修订号的消息 | `paused` | 记录原因，通知状态变化 | 等待重连间隔后自动开始下一轮 |
| `ready` | 流断开、取消、压缩、静默，已到达的消息超过 15 秒未被应用，或通知无法处理 | `paused` | 同上 | 同上 |
| `paused`（重连间隔结束） | 订阅自身 | `syncing` | 代次加一 | — |
| 任意 | 调用 `stop` | `paused`，原因为 `stopped` | 先同步进入 `paused` 关闸，再取消后台任务、释放流 | 重复的 `stop` 不做任何事 |

未列出的转移不会发生。`ready` 只能从 `syncing` 进入，也只能回到 `paused`。

每一轮的步骤：

1. 读取快照。用快照核对已有的失效标记：快照里已经没有的通知，视为已经离开 etcd。
2. 应用快照里的全部通知，然后从快照修订号加一开始订阅。
3. 等待 etcd 确认订阅。这期间到达的通知照常处理。
4. 调用 `calibrate`（如果有）。这期间到达的通知照常处理。
5. 请求进度，等进度确认被处理。
6. 进入 `ready`。之后每隔 `progress_interval_seconds` 请求一次进度。

重连间隔从 0.5 秒开始逐次加长：第一个没有达到 `ready` 的轮已经等待最短间隔，之后每个未服务的轮取下一个更长的值，最长为 `reconnect_delays` 的最后一个值。一轮曾经达到 `ready` 时，下一轮从最短的间隔开始。

## 6. 适用限制与兼容性

- **当前限制：订阅尚未影响任何现有行为。** 订阅组件没有被装配进 Gateway 进程，以下能力都是待实现：
  - 订阅不就绪时拒绝新请求、停止存量连接的派发和投递；
  - 按账户登记连接和流，并在账户失效时关闭它们；
  - 恢复时对存量凭据做一次校准；
  - 暂停超过 30 秒后关闭存量连接；
  - 认证域的配置项和启动时的校验。
- **进度确认的前提：** etcd 没有跟上存储时不回答进度请求，订阅会在 15 秒后暂停并重新开始一轮。
- **停止与卡死的回调：** `stop` 同步关闸。`on_revoke` 长时间不返回（已到达的消息超过 15 秒未被应用）同样使这一轮失败并关闸；`on_state_change` 与 `calibrate` 卡住只被记录，不阻止关闸。
- **校准的时限：** `calibrate` 的执行时间不受订阅限制。它如果不结束，闸门会一直关闭。
- **兼容边界：** 通知格式只支持 `schema_version` 为 1。遇到其他版本时订阅暂停，直到该通知离开 etcd。
- **对 etcd 的要求：** Watch 需要在一个 HTTP 请求上同时写入和读取。请求或响应经过会缓存整个请求体的中间件时，这种用法不能工作。

## 7. 关联规约与验证索引

### 7.1 关联规约

无。管理面发布通知的行为由管理面负责，本仓库没有对应的规约。

### 7.2 验证索引

- 4.1 通知的格式与校验：`tests/unit_tests/extensions/test_agentos_auth_revocation_event.py`。
- 4.3 etcd 访问、流上的消息和错误：`tests/unit_tests/extensions/test_agentos_auth_revocation_watch.py`。
- 3 的不变量、4.2 的接口和第 5 章的状态转移：`tests/unit_tests/extensions/test_agentos_auth_revocation_service.py`。
- 4.3 在真实 HTTP 栈上的行为：`tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py`。它面对的是回环服务器上的替身，不是真实的 etcd。
