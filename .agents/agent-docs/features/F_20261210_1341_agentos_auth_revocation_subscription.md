---
id: F_20261210_1341_agentos_auth_revocation_subscription
title: AgentOS 账户吊销订阅实施与决策归档
type: F
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [extensions/agentos]
files: [agent_gateway/extensions/agentos/auth_revocation/__init__.py, agent_gateway/extensions/agentos/auth_revocation/assembly.py, agent_gateway/extensions/agentos/auth_revocation/event.py, agent_gateway/extensions/agentos/auth_revocation/watch.py, agent_gateway/extensions/agentos/auth_revocation/service.py, agent_gateway/extensions/agentos/auth_revocation/connections.py, agent_gateway/channel_manager/web/web_connect.py, agent_gateway/channel_manager/web/invoke.py, agent_gateway/application/services.py, agent_gateway/application/single.py, agent_gateway/application/web.py, tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py, tests/unit_tests/gateway/test_application_assembly_contract.py, tests/unit_tests/extensions/test_agentos_auth_revocation_event.py, tests/unit_tests/extensions/test_agentos_auth_revocation_watch.py, tests/unit_tests/extensions/test_agentos_auth_revocation_service.py, tests/unit_tests/extensions/test_agentos_auth_revocation_connections.py, tests/unit_tests/channel/test_web_revocation_gate.py, tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py, agent_gateway/channel_manager/protocol/web_proxy/web_proxy_connect.py, agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py, tests/unit_tests/channel/test_web_proxy_revocation_gate.py, docs/zh/reference/gateway-web-api.md]
designs: [D-20261210-1341-agentos-auth-revocation]
design_note: null
---

# AgentOS 账户吊销订阅实施与决策归档

## 关联依据

- 设计：[D-20261210-1341-agentos-auth-revocation](../designs/active/D-20261210-1341-agentos-auth-revocation/design.md)。
- spec：[S_02_auth_revocation_subscription](../specs/agentos/S_02_auth_revocation_subscription.md)，适用于订阅组件被创建并启动之后的行为，以及它在进程里的装配。
- 日期：2026-12-10 初版；2026-12-15 按新版方案修订通知契约后重写；2026-12-21 记录契约定稿后再次修订，同日把键方案改为每次删除一个键；同日增加 PR5 与 PR6；2026-12-22 记录 PR5、PR6 的检视修复和 PR4 的关闭，并增加 PR7；2026-12-23 记录 PR7 两轮检视修复和删除会话请求重建沙箱的缺口；2026-12-24 增加 PR9（装配）和订阅暂停期间的入口行为。
- 日期：2026-12-10 初版；2026-12-15 按新版方案修订通知契约后重写；2026-12-21 记录契约定稿后再次修订，同日把键方案改为每次删除一个键；同日增加 PR5。
- 实际实施范围：十个 MR 中的八个。PR1（订阅基础，已合入 develop，squash `10e21cd86`）、PR2（连接索引，已合入）、PR3（Web 入口接线，已合入，squash `43493115f`）、记录契约修订（已合入 develop）、PR5（web_proxy 接线，已合入 develop）与 PR6（关闭动作，已合入 develop）。PR3 把 `ConnectionIndex` 接到 Web 入口：`WebChannel` 构造新增 `revocation_gate` 参数（None 即未启用），握手拿到 IAM UUID 后登记（失效账户 1008 拒绝），`dispatch_web_request` 入口复核失效即 FORBIDDEN 拒答，断开时摘除。记录契约修订把已合入的解析和订阅改为定稿契约：四字段记录，删用户的写在 `/agentos/manager/delete/{user_id}`，删实例的写在 `/agentos/manager/delete/{user_id}/{inst_id}`，按 `scope` 分派到 `on_revoke` 与新增的 `on_sandbox_delete`，不合法的记录跳过并告警，`sandbox` 记录按键去重。PR5 把 web_proxy 入口接到同一个 gate：被代理的请求和隧道在鉴权后登记，已删除账户的请求不转发（HTTP 403、隧道 1008）；等上游应答、流式写出、隧道转发期间账户被删除时，内容不再交给客户端。PR6 提供关闭连接的执行器（本批：`auth_revocation/close.py` 与 `jobs.py`）：按索引以 1008 关闭已删除账户的连接，关闭在后台执行，订阅的回调只登记任务。PR4（写出屏障与 TUI）已于 12-22 关闭，不再实施。PR7 提供定时任务清理的执行器（本批：`auth_revocation/cron_cleanup.py`），同样在后台执行。停止实例的处理器、分发器和路由器方法已随 !951 合入 develop，订阅的 Watch 传输同时改为 gRPC 优先；原计划的 PR8 不再单独提交。PR9 把以上各部分装配到一起（本批：`auth_revocation/assembly.py`，以及 `application/services.py`、`single.py`、`web.py` 里的接线）：只在一体机运行时下装配，进程读完删除记录之后才开始监听，收到记录后关闭连接、清理定时任务、停止实例。订阅离开就绪状态超过 30 秒时，进程停止处理请求：已登记的连接以 1013 关闭，新请求回 503；订阅重新就绪后恢复。
- 契约来源：`2026-12-09 方案文档《用户删除后的登录态吊销与连接注销设计》`（第 5.3 节定义标记结构）。12-15 修订：初版按 `/mindagent/{认证域}/auth/revocations/{事件 ID}` JSON 通知实现；新版方案把标记改为 `/agentos/manager/deleted-user/{username}`，值为纯 UUID，lease 86400 秒，按 username 键、按 UUID 匹配。12-21 定稿：管理面把删用户的记录写在 `/agentos/manager/delete/{user_id}`，删实例的记录写在 `/agentos/manager/delete/{user_id}/{inst_id}`，值为四字段 JSON（`user_id`、`user_name`、`scope`、`agent_type`），`user` 记录租约 86400 秒、`sandbox` 记录租约 600 秒，删除之间互不覆盖；不合法的记录跳过并告警；停止实例不核对归属。同日的第一稿是所有删除共用一个固定键 `/agentos/manager/deletion`，评估并发后果后排除，改为用键的层数区分两种删除（见决策 30）。本文件描述定稿后的现状。

## 决策归属与关系

本记录是该设计的首次实施记录，没有需要续写或替代的既有 feature。后续批次在同一记录中续写。设计与实施的偏差见“与设计的偏差”。

2026-12-29 补充：[订阅轮次隔离](F_20261229_1435_revocation-round-isolation.md) 单独记录工作任务超时后如何阻止旧轮继续推进；原有的账户保留、去重和后台清理决策仍有效。

2026-12-29：[快照客户端生命周期](F_20261229_1810_revocation-store-lifecycle.md)补充 PR9 的装配和回滚职责。终止后需重新装配的是自建存储的运行时，不是独立的订阅组件。

## 上下文与跨边界影响

以下事实均已核实，是本批实现的依据：

- **etcd 的 JSON 网关把一条双向 Watch 流放在一个 HTTP 请求上。** etcd v3.5.21 和 v3.6.17 的 `etcdserverpb/gw/rpc.pb.gw.go`（`request_Watch_Watch_0`）用一个解码器持续读取请求体，把每一条 `WatchRequest` 发送到同一个 gRPC 流，再把应答逐条写回响应体。结论来自阅读源码，没有在真实 etcd 上运行。
- **进度请求的应答规则。** v3.5.21 的服务端收到 `progress_request` 后调用 `RequestProgressAll`；只有该流上的订阅都已跟上存储时才发送进度通知，否则不发送（`mvcc/watchable_store.go` 的 `progressIfSync`）。
- **进度通知没有专门的标记。** 服务端不设置 `is_progress_notify`。官方 Go 客户端（v3.5.21 `client/v3/watch.go` 的 `IsProgressNotify`）把没有事件、不是订阅确认也不是取消、没有压缩修订号并且带有修订号的应答认定为进度通知。
- **需要能同时收发的 HTTP 客户端。** aiohttp 3.14.5 在后台任务里写请求体，在请求体写完之前就能返回响应；用一个回环服务器做的探针确认了可以在读响应的同时继续写请求体。httpx 0.28.1 在读完请求体之后才读取响应，做不到这一点。
- **Python 3.11 的 `asyncio.wait_for` 可能吞掉取消。** 等待方被取消时，如果被等待的对象已经完成，`wait_for` 返回它的结果，不抛出 `CancelledError`（3.11.14 的 `asyncio/tasks.py`）。3.12 起 `wait_for` 改为基于 `asyncio.timeout` 实现，没有这个行为。

跨边界：管理面（Manager）是通知的生产者，本仓库没有它的实现；记录的键和值格式以设计 5.2 为准。etcd 是通知的存储，本仓库只读。

## 实际实现与开发决策

**沿用设计的部分**：按记录里的 IAM 用户 UUID 匹配；失效不可逆；失效标记保留 86400 秒；订阅的三个状态和每一轮的步骤（快照、从下一修订号订阅、订阅确认、进度确认、就绪）；进度请求间隔 5 秒、静默超时 15 秒。

**开发中作出的选择**：

1. **Watch 用 aiohttp，快照沿用现有客户端。** 范围读取继续使用 `EtcdJsonClient`，保留它的端点轮换和 TLS 设置。只有 Watch 流改用 aiohttp，因为现有客户端不能在读响应的同时写请求。没有新增依赖，aiohttp 已经是 Gateway 的直接依赖。
2. **流的打开方式可以注入。** `EtcdWatchStream` 通过一个可替换的打开函数获得 HTTP 响应。默认实现使用 aiohttp；测试用它在不建立套接字的情况下检查流写出和读到的内容。
3. **进度通知按官方客户端的规则识别。** 见上文。显式带有 `is_progress_notify` 的应答同样不带事件，因此也按进度处理。
4. **活性由看门狗单独计时，以消息到达的时刻为准。** 请求进度、判断流是否静默在一个独立任务里进行。消息从流上读到时记为一次活性证据，不等到它被处理。
5. **看门狗是唯一的计时者。** 等待订阅确认、等待进度确认这两步自己不设超时，都由看门狗判定是否超时。
6. **进度确认由按顺序处理消息的一方发起。** 进度屏障的请求写进消息队列，由处理消息的任务在轮到自己时发出。它之前到达的消息已经全部处理完，之后到达的进度确认才作为放行的依据。
7. **订阅确认之前不请求进度。** etcd 只为已经创建的订阅回答进度请求，更早的请求得不到回答。
8. **失效标记的保留。** 标记在通知已经不在 etcd 中、没有该账户的引用、并且从首次标记起已满保留期（86400 秒）时才删除。握手和连接通过 `retain_user` 与 `release_user` 持有引用，供第二批使用。通知是否还在 etcd 中，由流上的删除事件和每一轮开始时的快照判断。
9. **打开 Watch 的总时限为 10 秒。** 连接和等待状态行合计超过 10 秒即视为失败，换下一个端点。响应流本身不设读取超时，流是否静默交给看门狗判断。
10. **应用消息的任务里不使用 `asyncio.wait_for`。** Python 3.11 上任务被取消时如果队列里恰好有消息，`wait_for` 会返回这个消息而不抛出 `CancelledError`，订阅无法停止。改为直接等待队列之后问题消失。清理失效标记改由看门狗的定时节拍执行。
11. **停止订阅最多等待 5 秒。** 调用方的回调如果不响应取消，停止订阅不再无限期等待，而是记录告警后返回。
12. **停止时同步关闸。** `stop` 先把状态置为 `paused` 再等待后台任务。调用方的回调不响应取消时，闸门不会因此保持打开；后台任务尚未结束期间 `start` 不会再启动一轮。
13. **状态观察者协程在后台运行。** 进入某状态时不等待 `on_state_change` 的协程返回，观察者卡住或抛错只记录日志，不影响状态转移和停止。
14. **已到达但未被处理的消息同样受超时约束。** 看门狗除流静默外还检查最早已到达未应用消息的等待时长，超过超时即暂停一轮：`on_revoke` 卡住时流本身是活的，但被点名的账户不能一直可用。
15. **重连间隔从最短值开始。** 第一个未服务的轮即等待 `reconnect_delays` 的第一个值（0.5 秒），逐次取更长。已服务轮结束后的重置见下文“2026-12-29 服务后断流的退避档位”。
16. **`wait_until_ready` 每次唤醒后复核状态。** 先就绪后停止的时序里，唤醒不能代替状态本身。
17. **UUID 大小写归一。** 记录里的 `user_id` 统一转小写后作为匹配键，`is_revoked` 按小写比较；`user_name` 供日志和停止实例使用，不参与账户匹配。
18. **`EtcdRevocationStore` 传入 `kv_client` 时校验端点一致。** 两参数指向不同集群时立即抛 `ValueError`，而不是静默忽略 `endpoints`（检视意见）。
19. **非 200 应答读错误体失败也按 `EtcdError` 处理。** 读错误体的传输异常被转换进错误消息，响应照常关闭、换下一个端点，不再泄漏 session（检视意见）。
20. **UUID 大小写在所有查询入口归一。** `is_revoked`/`retain_user`/`release_user` 统一经小写归一后进入失效标记表，与 `parse_deletion_mark` 的存储形式一致，避免大写入参漏判或引用计数残留（12-15 检视意见）。
21. **快照应用阶段也受看门狗约束。** 快照标记的搬移应用挪进 applier worker（`_apply_snapshot_then_loop`），快照条目带到达时间戳，`on_revoke` 卡住时同样触发消息等待超时（12-15 检视意见）。
22. **本轮失败先同步关闸再清理。** `_subscribe` 的收尾先 `_enter(PAUSED, "round ended")`，随后有界（5 秒）取消并收集 workers；回调吞掉取消不再保持 READY（12-15 检视意见，fail-open 修复）。
23. **消息等待按“最老未应用”计。** `_pending_arrivals` 为每条到达消息记一个时间戳，应用一条弹一条，看门狗只看最老未应用的等待，持续忙的队列不会被误判停滞（12-15 检视意见）。
24. **`stop` 的 reason 不被迟到的收尾覆盖。** 停止超时路径最后再以 `stopped` 记一次原因；`_run` 的 finally 在任务已被 `stop` 接管时不再覆盖。
25. **只认记录键。** 订阅按前缀 `/agentos/manager/delete` 读取和 Watch，键不是 `/agentos/manager/delete/{user_id}` 或 `/agentos/manager/delete/{user_id}/{inst_id}` 的变更直接忽略、不告警：前缀 Watch 也会带来 `/agentos/manager/delete-…` 这类相邻键（12-21，记录契约修订）。
26. **不合法的记录跳过，不再暂停。** 读不懂的记录无法判断针对哪个账户；一条写错的记录不应让其他删除停止生效，也不应让整个服务暂停。订阅记录 `revocation.record_skipped` 警告后继续（12-21，设计 D-06）。
27. **`sandbox` 记录按键去重。** 每条记录有自己的键。订阅记住本进程已应用的 `sandbox` 记录（键及其修订号）：重连后快照里的同一条记录不再触发 `on_sandbox_delete`，不同键的记录各触发一次。保留修订号是为了在同一条记录被再次写入时不漏掉：例如管理面重试后修订号变了，订阅会再执行一次，重复停止同一个沙箱无害。记录的键离开 etcd 后（收到删除事件，或新一轮的快照不再列出它）就从记忆中去掉，所占内存不随删除次数增长。去重不跨进程重启，由 600 秒的租约限制重复的窗口（12-21）。
28. **`user` 记录的 `agent_type` 被丢弃。** 解析结果中为空字符串，表示覆盖用户的全部 agent 类型（12-21）。
29. **`on_sandbox_delete` 与 `on_revoke` 并列。** 两条回调都在应用消息的任务里按顺序执行，都受看门狗的消息等待超时约束；`sandbox` 记录不产生失效标记（12-21）。
30. **删用户和删实例的记录分在两层的键上（12-21，用户提出）。** 第一稿让所有删除共用一个固定键，后写覆盖前写：进程离线或订阅暂停期间的旧记录会被新删除替换，读不到就丢失；键上只有一个租约，`user` 记录会被随后写入的 `sandbox` 记录提前带走过期；处理过慢时排队中的记录也不再补读。改为删用户的记录写 `/agentos/manager/delete/{user_id}`、删实例的记录写 `/agentos/manager/delete/{user_id}/{inst_id}`。这样不同的删除各有自己的键，两类记录也不可能互相替换；管理面不需要为每次删除生成标识，重试自然落在同一个键上。只按用户分键（只有一层 `/delete/{user_id}`）不够：同一用户先后删除两种沙箱仍然互相覆盖。中间一稿给每次删除生成 `record_id`，因为多出“重试时复用”的要求、键上也看不出删的是哪一类而被取代。`inst_id` 是被删除沙箱的 ID，也就是注册表实例行里的 `instance_id`（12-21 用户决定）。每个沙箱的 ID 各不相同，沙箱重建后也会变，Gateway 因此可以核对要停止的是不是被删除的那个沙箱（见 PR8），重建出来的新实例不会被误停。曾考虑用注册表的 `service_id`（由用户名和类型算出，随时可得），但它区分不了重建前后的沙箱；!951 也是按沙箱 ID 实现的。代价是沙箱创建完成之前没有 ID，这时管理面写不出删沙箱的记录。同一个键被再次写入只会发生在管理面重试时，订阅按键和修订号去重，重复停止同一个沙箱无害。
31. **键与值必须一致。** 键里的账户与值里的 `user_id` 不是同一个账户，或者键的层数（是否带 `inst_id`）与值里的 `scope` 不一致时，记录被跳过并告警：无法判断该信任键还是值，不能据此关闭任何一个账户的连接，也不能判断删的是哪一类（12-21）。
32. **快照里的记录处理完一条就销掉一条到达时间戳。** 此前快照阶段应用的记录不销时间戳。单键时快照最多一条，问题没有暴露；改为多条记录后，残留的时间戳被看门狗当作“已到达却未被应用的消息”，快照里的记录达到四条时，订阅在就绪约 15 秒后误判为处理过慢，暂停后重开一轮，如此反复。用 20 条记录的快照复现了这个问题（间隔 0.1 秒、超时 1.5 秒时 3 秒内重开一轮）；修正后同一场景保持就绪（12-21）。
33. **web_proxy 用自己的鉴权结果拿到 IAM UUID。** 每个被代理的请求都单独经过 IAM 鉴权，`_authenticate_web_proxy` 因此多返回一项 token 对应的 IAM UUID；路由与沙箱仍按 username，不改变工作区布局（12-21，PR5）。
34. **登记保持到这次代理结束。** HTTP 请求登记的是 `Request`，隧道登记的是浏览器的 `WebSocket`。流式响应在处理函数返回后才开始写数据，所以它的摘除放在流的收尾里，与沙箱持有的释放同一处；转发前的任何提前返回都会摘除（12-21，PR5）。
35. **流式写出和隧道转发逐块复核。** 账户在流或隧道存续期间被删除时，不再把之后的内容交给客户端，流或隧道随之结束；不另发拒绝应答，因为 HTTP 应答头已经发出（12-21，PR5）。
36. **流式应答在开始之前也复核一次。** 等上游应答期间账户被删除时，流式应答与非流式应答一致：不把 200 的应答头和流交给客户端，改回 403。此前只在流里逐块复核，客户端会先收到 200，再得到一个中途停止的流（12-22，PR5，机器检视意见）。
37. **认证成功却没有 UUID 的请求，在装配了吊销时被拒绝。** 吊销只能按 IAM UUID 判断，这样的请求无法判断账户是否已删除，此前会被放行且没有日志。现在与 Web 入口一致回 401 并记录警告；没有装配吊销（gate 为 None）时保持原来的行为（12-22，PR5，机器检视意见）。
38. **关闭连接是一个独立的执行器，不放进连接索引。** 索引只记录连接属于哪个账户，不执行动作；`close.py` 按索引取出连接后逐个关闭，每个连接最多等 5 秒，失败或超时只记警告，不影响其余连接，也不改变已经生效的失效标记。回调交给订阅的时机在装配批（12-21，PR6）。
39. **关闭连接在后台执行，回调只登记任务。** 第一稿让订阅的 `on_revoke` 回调自己执行关闭循环，并用“每个连接最多 5 秒，远小于订阅 15 秒的消息等待超时”说明它不会拖住订阅。这只对一个连接成立：一个账户有多个连接都卡住时，总耗时是连接数乘以 5 秒，会超过看门狗的超时，订阅因此暂停并重新开始一轮，这个账户剩下的连接不再关闭；其他账户的记录也要等它关完才被处理。关闭要等待网络，不应放在订阅串行应用记录的位置。现在 `ConnectionCloser(index)` 的 `on_revoke` 只把记录里的账户交给 `BackgroundJobs` 并立即返回，关闭在该账户的后台任务里进行（12-22，PR6，检视意见）。
40. **后台任务按键合并并限制并发。** 新增 `jobs.py` 的 `BackgroundJobs(work, concurrency=4)`，各清理动作各用一个实例。同一个键同时只运行一个任务，运行期间再次登记这个键，只在它结束后再执行一次：重复到达的记录不会让任务堆积，运行期间到达的请求也不会丢失。同时运行的任务不超过 4 个，超出的按登记顺序等待；一个任务失败只记录错误日志。任务由装配方持有：`drain()` 等待它们结束，`aclose()` 放弃尚未结束的任务。订阅暂停或重连不取消已登记的任务（12-22，PR6，检视意见）。
41. **“关闭的连接数”指关闭方法正常返回的连接数。** 它不等于客户端实际收到的关闭帧数：Web 入口登记的适配器在连接已经关闭、或发送关闭帧失败时也正常返回。日志 `revocation.closed` 的字段因此由 `closed` 改名为 `close_returned`，函数说明写明了这一点（12-22，PR6，检视意见）。
42. **定时任务按记录里的 username 查找。** 定时任务记录的是请求身份里的 `user_id`，也就是 username，没有 IAM UUID。设计 6.1 写的是“按归属删除”；`delete_account_jobs` 用记录的 `user_name` 查找任务，同时用 `user_id` 再查一次，以覆盖把 UUID 记进任务的部署，结果按任务 ID 去重。删除时不核对归属，与停止实例一致。代价是 username 被新账户复用后，仍在租约内的旧记录会删掉新账户的定时任务（12-21，PR7）。
43. **清理定时任务没有整体预算，在后台执行。** 第一稿给整个清理设了 10 秒的预算，理由是一次 `delete_job` 自己最多就可能等 10 秒，而订阅在已到达的消息等待 15 秒后暂停；预算用尽后不再开始新的删除，剩余的任务只写进告警。实际上一次删除可以合理地等得更久：控制器等正在执行的任务停止最多 10 秒，请求 AgentServer 删除会话最长 120 秒，10 秒的预算会打断正常的删除。清理移到后台后订阅不再等待它，也就不需要预算：`CronCleaner(controller)` 的 `on_revoke` 只把账户登记到 `BackgroundJobs`（决策 40），删除在该账户的后台任务里进行，每一次删除都做完控制器自己的等待。它与关闭连接各用一个 `BackgroundJobs` 实例，删除一个账户的定时任务不等待另一个账户的连接关闭（12-22，PR7，依据 PR6 的检视意见）。
44. **新增 `CronController.jobs_of_user`，不复用 `list_jobs`。** `list_jobs` 面向业务查询：企业版要求同时给出群和机器人身份，并且做项目准入。系统清理只需要按用户列出，不做准入；身份为空时返回空列表，避免把没有身份的任务当成某个账户的（12-21，PR7）。
45. **系统清理使用专门的删除方法 `CronController.purge_job`，企业版也停止运行、删除会话。** 面向用户的 `delete_job` 在企业版只删除任务记录。这是从母仓同步来的既有行为，有用例固定，保持不变。清理被删除账户的任务时，正在执行的任务和会话同样要停止和删除，所以控制器新增 `purge_job(job_id)`：不核对归属，不保留“主动推荐”任务，哪个版本都先停用任务并重载调度器、停止正在执行的任务、删除会话，最后删除任务记录。停止运行或删除会话没有完成时，任务记录保留，留给下一遍清理（12-23，PR7，依据检视意见）。
46. **读取失败和删除失败都会重试，不当作清理完成，并且不放弃。** etcd 存储和文件存储的 `list_jobs` 在读失败时返回空列表，原先的 `jobs_of_user` 会把读失败当成“该账户没有任务”。现在 `jobs_of_user` 用不吞掉读失败的方式读取，读不到就抛出异常；`delete_account_jobs` 对每个身份的查询和每个任务的删除分别隔离，能删的照常删，有遗漏时抛出 `CronCleanupIncomplete`。`CronCleaner` 随后再清理一遍。第一稿重试 5 遍之后放弃；检视意见指出，存储或 AgentServer 的故障如果比重试窗口长，残留的任务在这个进程里就再也不会被清理，并且会继续执行。现在重试没有尽头：间隔从 1 秒增长到 5 分钟后保持不变，直到清理完为止。等待用定时器实现，等待中的账户不占用后台任务的并发名额；`aclose()` 取消等待中的重试，进程重启后仍在租约内的记录会重新触发清理；`retry_now()` 让所有还在清理中的账户立即再清理一遍，装配时在订阅重新开始一轮后调用。一直没有清理完的账户，前 5 遍逐遍告警，之后每 12 遍告警一次。检视意见建议把记录放回待处理位置；只放回不会带来新的运行，等待中的重试才会（12-23，PR7，依据检视意见）。
47. **账户查空之后再确认一遍。** 账户失效之前已经通过入口检查的请求，可能还在处理中，并可能在清理列出任务之后才把任务写入存储；这时任务列表里已经没有剩余项，不会触发重试。检视意见给了两种办法：在创建任务的路径上用失效标记做原子校验或写前复核，或者在清理返回成功之前再次列出并清理，直到连续的快照为空。失效标记以 IAM UUID 为键，入口已经据此拒绝新的请求；定时任务以 username 为键，创建任务有三个入口，写入前的复核属于装配批的接线。所以本批采用第二种：账户被查空之后 30 秒再查一遍（`CONFIRM_DELAY_SECONDS`），查到任务就删除并重新开始确认，连续两遍为空才结束（12-23，PR7，依据检视意见）。
48. **删除会话的请求不会为没有实例的用户重建沙箱（已修复）。** 定时任务的会话保存在用户沙箱的 AgentServer 里，`purge_job` 通过 `delete_cron_sessions` 向它发请求。AgentOS 路由器对一般请求是“没有就绪的实例就创建一个”，只对取消对话和连接关闭通知两种请求例外，代码注释写明这类清理请求不得冷启动新沙箱，而 `cron.sessions.delete` 不在例外之内。处理 PR7 的第二轮检视意见时发现了这一点：用户被删除时实例停止和定时任务清理同时进行，沙箱先被释放时，清理发出的删除会话请求会给已删除的用户重建一个沙箱；工作目录已随用户删除时，请求报错，清理无法完成。修复把删除会话的请求并入路由器现有的“只清理已有实例”分支：没有就绪的实例时直接返回成功（没有会话、没有失败），实例就绪时照常转发。修复前用替身运行，请求进入创建沙箱的路径；修复后同一请求直接返回，创建接口没有被调用。普通用户在没有沙箱时删除定时任务，也不再只为删除会话而创建沙箱（12-23）。PR9 装配不再有这一项前置条件。检视意见指出，清理分支原有的 `except ValueError` 对删除会话的请求是一条新引入的成功路径：信封里没有用户，或者实例按会话划分而这个请求不带会话时，查找实例会抛出 `ValueError`，原先被当成“没有会话可删”而返回成功，任务记录随之被删除，沙箱里的会话却还在。现在只有“没有就绪的实例”才返回成功；查找实例失败时返回路由错误，调度器保留任务记录并重试。连接关闭通知在同样情况下仍直接成功，与改动之前一致。
49. **按部署形态启用，不设单独的开关。** 设计 5.3 把启用条件留到装配时确定，6.1 的 PR9 一栏写的是“启用开关（默认关）”。一体机功能目前没有生产环境，不做过渡阶段，所以不设开关：运行时是一体机（`JIUWENSWARM_RUNTIME_PROFILE=agentos`）、不是企业版，并且配置了 etcd 端点（`gateway.cron.etcd_endpoints`）时装配；其他部署不装配，行为与引入之前一致。端点复用定时任务存储的配置项，不新增地址。一体机运行时没有配置端点时不装配，记录一次警告后照常启动：这是部署问题，不以此拒绝启动（12-24，PR9，按用户“不做过渡阶段”的要求）。
50. **进程读完删除记录之后才开始监听，读不到就不启动。** 启动流程在装配 Web 通道之前等待订阅的第一轮完成，最多 30 秒；超时则停止订阅和执行器，启动失败并记录原因。没有采用“先启动、在后台同步”：同步完成之前进程不知道哪些账户已删除，这段时间里接入的连接和处理的请求都得不到复核。订阅自己会在后台一直重试，这里的时限只约束启动流程（12-24，PR9）。
51. **关停时先停订阅，等待手头的清理，等待有上限。** 订阅先停，之后不再登记新的清理；清理用到的定时任务控制器和 AgentServer 客户端此时都还在。随后等待正在进行的关闭连接和清理定时任务，最多 5 秒；超过后不再等待，取消还在进行的实例停止尝试，释放两个执行器。没有完成的清理不在这次关停里继续：记录仍在 etcd 里，下次启动读到后重新执行，重复执行无害。不加这个上限时，一次卡住的删除会让进程退不出来；定时任务的一次删除本身可能长达两分多钟（等运行停止最多 10 秒，请求删除会话最长 120 秒）。吊销的停止抛出异常时只记录日志，其余服务照常停止（12-24，PR9）。
52. **新一轮就绪时，定时任务清理器立即重试。** 订阅每进入一次 `ready`，装配方调用一次 `CronCleaner.retry_now()`：上一轮暂停期间没能清理完的账户立即再清理一遍，不等各自的重试间隔（12-24，PR9）。
53. **`grpcio` 声明为直接依赖。** Watch 自 12-22 起优先走 gRPC，此前 `grpcio` 只由 OpenTelemetry 的 gRPC 上报器和 pymilvus 间接带入，这两个依赖一旦变化，Watch 会悄悄回退到 HTTP。现在直接声明。没有安装它时仍然回退，订阅照常工作（12-24，PR9）。
54. **暂停超过 30 秒才停止处理请求，30 秒之内照常处理。** 设计 2.2 和 5.6 里同时有“断线发现后关闭存量连接”和“暂停超过 30 秒才关闭”两种说法，5.3 把 30 秒定为“暂停后关闭存量连接的时限”。按后者实现：短暂的中断（重连、修订号被压缩）对客户端无感，暂停超过 30 秒才关闭连接并回 503。计时从订阅第一次离开就绪状态开始，中间的重试不重新计时。代价是这 30 秒里发生的删除要到订阅恢复之后才生效（12-24）。
55. **“不可用”是连接索引的一个状态，由装配方设置。** 两个入口已经持有连接索引，并经它复核账户是否失效，所以把“本进程对账户有效性的认识是否够新”也放在索引上（`is_available`），没有另造一个对象交给入口。索引只记录这个事实，不因此关闭或拒绝任何连接：关闭由装配方调用 `close_all_connections` 在后台执行，规则与关闭已删除账户的连接相同；拒绝由各入口按自己的协议回 503、1013 或 `SERVICE_UNAVAILABLE`（12-24）。
56. **WebSocket 的握手在被接受之前回 503。** 经 FastAPI 入口进来的握手可以在 accept 之前结束，客户端拿到的是 HTTP 503，而不是先接受再关闭；直接把已接受的连接交给入口的调用方得到 1013。1013 和 503 都表示稍后重试，客户端保留凭据；1008 则要求客户端清除凭据（12-24）。
57. **已经交给下游的请求不召回。** 设计 5.7 里的“取消尚未交给下游的请求”没有单独实现：进程停止处理请求或账户失效之后，尚未交给下游的请求在入口被拒绝，连接随后关闭；在此之前已经交给下游的请求照常执行完毕。这与 12-22 对写出前检查的处理相同（12-24）。
58. **web_proxy 的新隧道在被接受之前同样回 503，不用 1013。** 被接受之前调用 `websocket.close`，uvicorn 会按 ASGI 规范回 HTTP 403，客户端会把它当成终局（甚至清凭据），与“稍后重试”相反。改用拒绝应答（`send_denial_response`）回 503，与 Web 入口一致（12-25 检视意见；决策 56 里“隧道已接受、以 1013 关闭”的说法只适用于进行中的隧道）。既有的 1008 拒绝路径同样在 accept 之前 close，客户端拿到的同样是 403；语义上 1008 本来就是终局（客户端清凭据），403 造成的差别只有状态码，不在本 MR 里改动。
59. **计时只在进程开始服务之后武装，关停时最先解除。** 启动阶段的第一轮不算暂停：启动超时与暂停时限同为 30 秒，第一轮失败时两条错误会同时出现且含义冲突，现在只有 `revocation.start_timeout`。`stop()` 先清 `_serving` 再取消计时、最后才停订阅：订阅停止时同步通知的最后一次暂停不会武装新计时，已在走的计时也不会在等待订阅停止的期间到期（12-25 检视意见）。

### 2026-12-29 等待后台任务的完成回调

补充决定 40 和[订阅规约](../specs/agentos/S_02_auth_revocation_subscription.md) 4.2f：
`BackgroundJobs.drain` 发现登记中的任务都已结束时让出事件循环，再检查同键补跑。
移除登记和决定补跑仍只由 `_finished` 执行。保留在途任务的等待、取消、并发上限和关闭后拒绝登记行为。
连接关闭与 Cron 清理共用此路径；不影响记录订阅和正常请求。原因和超时栈见[故障记录](../bugfix/agentos/B_20261229_1057_revocation-job-drain.md)。

Windows、Python 3.14.0、pytest 9.1.1，`c958d3aaa` 加本次变更。隔离字节码时基线和候选
均因未修改的 `service.py:374` 在严格模式下收集失败。仅对诊断命令加
`-W "ignore:'return' in a 'finally' block:SyntaxWarning"`，未改仓库设置：

- `python -m pytest --no-cov` 运行 `tests/unit_tests/extensions/test_agentos_auth_revocation_*.py`、
  `tests/unit_tests/channel/` 的 `test_web_revocation_gate.py`、`test_web_proxy_revocation_gate.py` 和
  `tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py`，289 项通过，含两条新增用例。
  其中后台任务文件和重复关闭用例独立复跑 14 项通过。回环 HTTP 不是实际 etcd。
- 用 `runpy.run_path` 单独加载只依赖标准库的 `jobs.py`，Python 3.11.18 和 3.14.0 各在 `-Werror` 下运行 100 轮。
  每轮 8 个键各连续提交 3 次，两名等待者同时等待，核对按序执行两遍、关闭后不再接收任务及登记表清空。
  这不是 Python 3.11 的整包回归。反向导入守卫含测试两侧均为既有 6 处。

变基到 `cbbb61efe` 后，主仓已修正上述 `service.py` 告警。同一平台和 Python 版本下隔离字节码，
按仓库严格告警配置重跑上述 pytest 范围，290 项全部通过，无排除、无告警豁免。含测试的反向导入守卫
与新基线相同，仍报 6 处。复用环境中的 agent-core `4b98e7482`、security-mask `ea2aea1b2`
不同于当前锁定的 `386ec4188`、`40cc6de26`；未做全仓或真实 etcd、AgentServer 联调。

## 与设计的偏差

| # | 设计 | 实际做法 | 原因与影响 |
| --- | --- | --- | --- |
| 1 | 方案文档 5.2 要求“发现 Watch 断线或订阅失败时关闭相关存量连接，使用 1013”；5.6 要求暂停超过 30 秒时关闭存量连接、新请求返回 503 | 订阅离开就绪状态超过 30 秒时，已登记的连接以 1013 关闭，新请求回 503；30 秒之内照常处理（决策 54） | 两处说法不一致，按 5.3 的“时限 30 秒”实现，设计 2.2 和 5.6 已对齐。30 秒之内的暂停里发生的删除要到订阅恢复之后才生效 |
| 2 | 方案文档 5.2 恢复时“对存量凭据做一次校准” | 校准钩子已按 12-10 版实现，12-15 按新版方案移除 | 新版方案 5.2 的恢复策略是“新连接重新经过 Manager 鉴权，不保存 token 做批量复核”，不需要校准钩子 |
| 3 | I-01 的验证要求在真实 etcd 上验证进度请求和修订号的顺序 | 阅读两版 etcd 的源码核对行为，并在回环服务器的替身上验证线的用法；真实 etcd 上没有运行 | 开发环境没有 etcd 和容器运行时。与真实 etcd 的差异只能由实际运行发现，列为遗留 |
| 4 | 方案要求清理被删除账户的定时任务时删除它的会话 | `purge_job` 通过 `delete_cron_sessions` 向用户沙箱发请求；路由器原先对没有就绪实例的用户会创建实例 | 已修复：路由器把删除会话的请求按“没有就绪的实例时直接成功”处理，与取消对话、连接关闭通知相同。在替身上验证，没有在真实部署上运行 |按会话划分实例（`agent_key_fields` 含 `session_id`）的部署里，删除会话的请求不带会话，定位不到实例，清理会一直重试并告警；这类部署里的会话清理需要另行设计。
| 5 | 设计 6.1 的 PR9 一栏：启用开关（默认关） | 按部署形态启用，不设开关（决策 49） | 一体机功能没有生产环境，不做过渡阶段。不在启用范围内的部署不装配，行为不变 |
| 6 | 设计 6.1 的 PR9 一栏包含“暂停超 30 秒 1013/503”和用户文档 | 已实现，与装配分在两个 MR 里 | 装配已单独合入（!1296），暂停期间的入口行为在本 MR 单独评审 |

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 检视意见修复后的聚焦用例 | 分支 `feature/user-revocation-pause-behaviour`，基于 develop `c16b21f2e`；连接、上游、IAM 为替身，装配测试里的订阅是真实对象 | `.venv/bin/python -m pytest tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py tests/unit_tests/channel/test_web_proxy_revocation_gate.py --no-cov -q -p no:cacheprovider` | 通过 43 项（在原 82 项的文件里改 1 项、新增 2 项后，这两个受影响的文件全绿）。隧道拒绝改为握手被接受之前的 503 拒绝应答；暂停在订阅停止的等待期间不到期（`stop()` 先解除计时）；启动阶段的第一轮不是暂停，只报 `start_timeout` 不报 `paused_too_long` | 其余三个文件（连接、关闭、Web 入口）不受这批修复影响；没有和管理面、客户端联调 |
| 2026-12-24 / 订阅暂停期间的入口行为的聚焦用例 | 分支 `feature/user-revocation-pause-behaviour`，基于 develop `c16b21f2e`（!1296 合入后）；连接、上游、IAM 为替身，装配测试里的订阅是真实对象 | `.venv/bin/python -m pytest tests/unit_tests/channel/test_web_revocation_gate.py tests/unit_tests/channel/test_web_proxy_revocation_gate.py tests/unit_tests/extensions/test_agentos_auth_revocation_connections.py tests/unit_tests/extensions/test_agentos_auth_revocation_close.py tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py --no-cov -q -p no:cacheprovider` | 五个文件通过 82 项，其中新增 21 项。连接索引 2 项：`all_connections()` 按账户、按登记顺序列出全部连接；索引默认可用，由装配方改写。关闭连接 3 项：关闭全部已登记连接时使用 1013，没有 `close` 的对象跳过；连接在关闭时把自己摘除不影响其余连接；关闭失败或卡住不影响其余连接并记录警告。装配 6 项：暂停在时限内结束时没有任何变化；超过时限后索引标为不可用、全部已登记连接以 1013 关闭并记录暂停开始时的原因；订阅重新就绪后恢复可用；计时从第一次暂停开始，不因重试而重新开始；暂停持续时不重复关闭；进程停止时取消计时。Web 入口 4 项：握手在被接受之前回 503；直接交给入口的连接以 1013 关闭且不登记；连接上的请求回 `SERVICE_UNAVAILABLE`，不论是否带有身份；HTTP 入口的请求同样处理。web_proxy 入口 6 项：HTTP 请求回 503 且不解析沙箱；等待上游应答时变为不可用则回 503；流式应答开始前变为不可用则回 503；流式应答进行中变为不可用则停止交付；新隧道以 1013 关闭（后按检视意见改为 503 拒绝应答，见上）；隧道进行中变为不可用则停止转发 | 只用替身验证；没有和管理面、客户端联调 |
| 2026-12-24 / 订阅暂停期间的入口行为的全量单元测试 | 同上 | `.venv/bin/python -m pytest tests/unit_tests tests/auth -q --no-cov -p no:cacheprovider` | 通过 11454 项，跳过 21 项，失败 7 项 | 7 项失败都在 `tests/unit_tests/channel/test_web_proxy_channel.py`，用例要绑定 `127.0.0.2`，开发机的回环接口只有 `127.0.0.1`，与本次改动无关 |
| 2026-12-24 / 订阅暂停期间的入口行为的 ST | 同上 | `.venv/bin/python -m pytest st_test/testcases_gateway --no-cov -q -p no:cacheprovider` | 通过 298 项，失败 1 项 | 失败的是 `test_gateway_tls.py::test_gateway_serves_wss_on_web_and_ws_on_protocol[127.0.0.2]`，原因同上一行 |
| 2026-12-24 / PR9 装配的聚焦用例 | 分支 `feature/user-revocation-assembly`，基于 develop `4bde13a30`；订阅是真实对象，etcd、定时任务控制器和路由器是替身 | `.venv/bin/python -m pytest tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py tests/unit_tests/gateway/test_application_assembly_contract.py tests/unit_tests/gateway/test_optional_channels_lifecycle.py --no-cov -q -p no:cacheprovider` | 三个文件通过 153 项。装配 14 项：一体机之外、没有 etcd 端点、企业版都不装配，没有端点时记录警告；端点取自定时任务存储的配置；删除账户后它的连接以 1008 关闭、定时任务按两个身份各读一次后被删除、实例被停止；删除沙箱只停止那一个实例，连接和定时任务不受影响；订阅重新进入 `ready` 时清理器重试；启动时等待第一轮完成；读不到记录时启动失败并记录原因，之后不再清理；关停时先停订阅并等待手头的清理；清理没有结束时放弃等待并记录警告；关停之后不再清理；`GatewayServices.stop()` 先停吊销，吊销停止出错时其余服务照常停止。接线契约新增 2 个测试（4 个用例）：个人版的服务装配得到 `None`；Web 通道拿到装配对象的连接索引，没有装配时为 `None`；进程读完删除记录之后才装配 Web 通道并监听，读不到时不监听、启动失败 | 没有在真实 etcd 上运行；停止实例用替身路由器验证 |
| 2026-12-24 / PR9 的全量单元测试 | 同上 | `.venv/bin/python -m pytest tests/unit_tests tests/auth -q --no-cov -p no:cacheprovider` | 通过 11414 项，跳过 21 项，失败 7 项 | 7 项失败都在 `tests/unit_tests/channel/test_web_proxy_channel.py`，用例要绑定 `127.0.0.2`，开发机的回环接口只有 `127.0.0.1`，与本次改动无关 |
| 2026-12-24 / PR9 的 ST | 同上 | `.venv/bin/python -m pytest st_test/testcases_gateway --no-cov -q -p no:cacheprovider` | 通过 298 项，失败 1 项 | 失败的是 `test_gateway_tls.py::test_gateway_serves_wss_on_web_and_ws_on_protocol[127.0.0.2]`，原因同上一行 |
| 2026-12-22 / PR6 检视修复（关闭改为后台执行） | 分支 `feature/user-revocation-close`，变基到 develop `e02d2b4a7`（PR5 合入后）；连接与订阅为替身 | `.venv/bin/python -m pytest tests/unit_tests/extensions/test_agentos_auth_revocation_close.py tests/unit_tests/extensions/test_agentos_auth_revocation_jobs.py --no-cov -q -p no:cacheprovider` | 通过 24 项：关闭执行器 13 项，后台任务 11 项。关闭执行器新增 7 项：回调在慢连接关闭之前返回、连接由后台任务关闭、运行期间再次到达的记录让该账户再关闭一次、`drain` 等待慢连接直到它的超时、`aclose` 不等超时就放弃、再次运行时关闭仍登记着的连接、用真实的订阅和关闭执行器复现检视意见里的场景（一个账户的 5 条连接各用 0.4 秒关闭，另一个账户的记录紧随其后：后者的连接在 1 秒内关闭，订阅保持就绪，前者的 5 条连接全部关闭；把关闭放回回调里执行时该用例失败）；去掉 2 项：“关闭时限小于订阅的等待上限”（关闭已不在回调里执行，这个比较不再有意义）和“重复关闭无害”（由“再次运行时关闭仍登记着的连接”取代）。后台任务 11 项：登记后立即返回、等待全部结束、同一个键同时只运行一个任务、多次再次登记只再执行一次、任务结束后再次登记会开始新任务、不同键互不等待、并发上限为 2 时同时运行的不超过 2 个、默认并发数为正、并发数必须为正、失败被记录且不影响其他任务、关闭后不再接受任务 | 没有经过真实入口的连接对象；关闭没有总时限，一个账户的连接很多且都卡住时，该账户的任务会持续较久 |
| 2026-12-23 / PR7 的全量单元测试（两轮检视修复后重跑） | 分支 `feature/user-revocation-cron-cleanup`，基于 develop `082c95795`（PR6 合入后） | `.venv/bin/python -m pytest tests/unit_tests tests/auth -q --no-cov -p no:cacheprovider` | 通过 10814 项，跳过 21 项，失败 7 项 | 7 项失败都在 `tests/unit_tests/channel/test_web_proxy_channel.py`，用例要绑定 `127.0.0.2`，开发机的回环接口只有 `127.0.0.1`，与本次改动无关 |
| 2026-12-23 / PR7 的 ST | 同上 | `.venv/bin/python -m pytest st_test/testcases_gateway --no-cov -q -p no:cacheprovider` | 通过 298 项，失败 1 项 | 失败的是 `test_gateway_tls.py::test_gateway_serves_wss_on_web_and_ws_on_protocol[127.0.0.2]`，原因同上一行 |
| 2026-12-23 / PR7 的检视修复（两轮） | 同上 | `.venv/bin/python -m pytest tests/unit_tests/extensions/test_agentos_auth_revocation_cron_cleanup.py --no-cov -q -p no:cacheprovider` | 通过 39 项：按 username 和 UUID 删除该账户的全部任务且不重复；其他用户不受影响；真实的 `CronController.purge_job` 在个人版和企业版都先停用任务、停止运行、删除会话，再删除任务记录，存储里没有的任务不做任何操作，会话删除失败时任务记录保留；从删除记录到调度器的整条路径在企业版下停止运行并删除会话；一个身份查询失败时另一个身份的任务照常删除；单个任务删除失败或存储里已没有该任务时，其余任务照常删除，并按没有清理完处理；警告带失败原因；没有任务时不调用删除；清理失败的账户再次清理，读取失败一次后重试成功；重试间隔从 1 秒增长到 5 分钟后保持不变，一直没有清理完的账户在 6 遍失败后仍被关注，并按 1、2、3、6 遍报告；清理失败的原因不是遗漏时同样重试；`retry_now()` 让等待中的账户立即再清理；`drain()` 不等待处于重试间隔中的账户；`aclose()` 取消只做了调度的清理；间隔期间到达的记录立即开始下一遍并按最新的记录清理；账户查空后再查一遍才结束；第一遍查空之后写入的任务被下一遍删除；回调在删除完成之前返回；`drain` 等待正在进行的删除，`aclose` 不等它完成；`jobs_of_user` 优先用不吞掉读失败的方式读取，读失败时抛出异常，按归一后的身份过滤，身份为空时不读取 | 存储和调度器为替身，没有在真实的任务存储上运行；回调要到装配批才交给订阅；删除会话的请求在路由器上的行为没有运行验证 |
| 2026-12-23 / 删除会话的请求不重建沙箱 | 分支 `fix/cron-sessions-delete-no-cold-start`，基于 develop `883143df0`（PR7 合入后）；ADX 控制面为替身 | `.venv/bin/python -m pytest tests/unit_tests/extensions/test_agentos_router.py -k "cron_sessions_delete or connection_closed or chat_interrupt" --no-cov -q -p no:cacheprovider` | 通过 13 项：删除会话的请求在用户没有实例时直接成功，创建接口没有被调用；实例就绪时照常转发，不额外创建；实例创建中或已失败时直接成功；信封里没有用户，或者实例按会话划分而这个请求不带会话时，返回路由错误，不创建实例也不转发；连接关闭通知在信封里没有用户时仍直接成功。取消对话和连接关闭通知的原有 6 项用例不受影响。全量单元测试通过 11019 项、跳过 21 项、失败 7 项（本机无法绑定 `127.0.0.2`），ST 通过 298 项、失败 1 项（同一原因） | 没有在真实部署上运行；没有验证按会话划分实例的真实部署 |
| 2026-12-22 / PR7 定时任务清理（后台执行） | 分支 `feature/user-revocation-cron-cleanup`，基于 develop `082c95795`（PR6 合入后）；控制器为替身 | `.venv/bin/python -m pytest tests/unit_tests/extensions/test_agentos_auth_revocation_cron_cleanup.py --no-cov -q -p no:cacheprovider` | 通过 15 项：按 username 删除该账户的全部任务，并带 `force`、`skip_ownership`、`delete_sessions`；其他用户不受影响；按 UUID 记录的任务也删除且不重复；单个任务失败不影响其余，警告带失败原因；没有任务时不调用删除；回调在删除完成之前返回；任务由后台任务删除；运行期间再次到达的记录让删除失败的账户再清理一次；`drain` 等待未完成的删除；`aclose` 不等它完成；`jobs_of_user` 按归一后的身份过滤，身份为空时返回空列表 | 真实的任务存储和调度器未执行；回调要到装配批才交给订阅 |
| 2026-12-21 / PR6 关闭执行器 | 分支 `feature/user-revocation-close`，基于记录契约修订分支；连接与订阅为替身 | `.venv/bin/python -m pytest tests/unit_tests/extensions/test_agentos_auth_revocation_close.py --no-cov -q -p no:cacheprovider` | 通过 9 项：全部连接以 1008 关闭、其他账户不受影响、UUID 大小写无关、没有关闭方法的登记对象被跳过、关闭失败与关闭卡住都不影响其余连接、重复关闭无害、回调按记录里的账户关闭、超时上限小于订阅的等待上限。吊销相关单测合计 140 项通过 | 没有经过真实入口的连接对象；装配后的端到端行为在装配批验证 |
| 2026-12-21 / 记录改为两层键 | 分支 `feature/user-revocation-mark-contract`，基于 develop `40f23a8a8`；etcd 为替身 | 对吊销相关的六个测试文件逐个运行 `.venv/bin/python -m pytest <文件> --no-cov -q -p no:cacheprovider` | 通过 168 项：记录解析 61 项，订阅 49 项，连接索引 10 项，Watch 流 33 项，回环 HTTP 6 项，Web 入口 9 项。覆盖键的两种形态、键与值在账户和 scope 上一致、多条记录的快照、`sandbox` 记录按键去重与遗忘、同一个键再次写入时重新应用，以及快照记录很多时订阅不再误判停滞（去掉修正后该用例失败） | 真实 etcd 未执行 |
| 2026-12-21 / 记录改为两层键的全量单元测试 | 同上 | `.venv/bin/python -m pytest tests/unit_tests tests/auth -q --no-cov -p no:cacheprovider` | 通过 10009 项，跳过 18 项，失败 7 项 | 7 项失败都在 `tests/unit_tests/channel/test_web_proxy_channel.py`，用例要绑定 `127.0.0.2`，开发机的回环接口只有 `127.0.0.1`。该文件和被测代码与 develop 一致（在不含本批改动的另一个工作区里单独运行同样失败），与本批改动无关 |
| 2026-12-21 / 记录改为两层键的 ST | 同上 | `.venv/bin/python -m pytest st_test/testcases_gateway --no-cov -q -p no:cacheprovider` | 通过 297 项，失败 1 项 | 失败的是 `test_gateway_tls.py::test_gateway_serves_wss_on_web_and_ws_on_protocol[127.0.0.2]`，原因同上一行 |
| 2026-12-22 / PR5 检视修复 | 分支 `feature/user-revocation-web-proxy`，基于 develop `4bb8e7053`；IAM 客户端、上游、gate 为替身 | `.venv/bin/python -m pytest tests/unit_tests/channel/test_web_proxy_revocation_gate.py --no-cov -q -p no:cacheprovider` | 通过 15 项，其中新增 3 项：流式应答开始前账户被删除时回 403 并关闭上游连接；认证成功但没有 UUID 的请求在装配吊销后被拒绝；没有装配吊销时照常放行。前两项在修复前失败 | 无 |
| 2026-12-21 / PR5 web_proxy 接线 | 分支 `feature/user-revocation-web-proxy`，基于 develop `40f23a8a8`（PR3 合入后）；IAM 客户端、上游、gate 与 WebSocket 均为替身，不监听端口 | `.venv/bin/python -m pytest tests/unit_tests/channel/test_web_proxy_revocation_gate.py tests/unit_tests/channel/test_web_proxy_refresh_lock_release.py --no-cov -q -p no:cacheprovider` | 新增 12 项全部通过：IAM 开启时认证返回 UUID、关闭时为空；已删除账户的 HTTP 请求回 403 且不解析沙箱，隧道以 1008 关闭且不建立；未失效请求与隧道在结束后释放登记；等待上游应答期间失效时不交付应答；流与隧道在失效后停止；流式响应在流结束时才释放登记。刷新锁用例 3 项通过 | 真实 IAM、真实上游未执行；真实 etcd 未执行 |
| 2026-12-21 / PR5 全量单元测试 | 同上 | `.venv/bin/python -m pytest tests/unit_tests tests/auth -q --no-cov -p no:cacheprovider` | 通过 9987 项，跳过 18 项，失败 7 项 | 7 项失败都在 `tests/unit_tests/channel/test_web_proxy_channel.py`：用例要绑定 `127.0.0.2`，开发机的回环接口只有 `127.0.0.1`（`Errno 49`）。其中认证函数完整返回值的 3 处断言已随返回值的变化更新 |
| 2026-12-21 / PR5 的 ST | 同上 | `.venv/bin/python -m pytest st_test/testcases_gateway --no-cov -q -p no:cacheprovider` | 通过 297 项，失败 1 项 | `test_gateway_tls.py::test_gateway_serves_wss_on_web_and_ws_on_protocol[127.0.0.2]`，原因同上一行 |
| 2026-12-21 / 记录契约修订的第一稿（所有删除共用一个键，已被上面「记录改为两层键」的各行取代） | 分支 `feature/user-revocation-mark-contract`，基于 develop `40f23a8a8`（PR3 合入后）；etcd 为替身 | 对吊销相关的六个测试文件逐个运行 `.venv/bin/python -m pytest <文件> --no-cov -q -p no:cacheprovider` | 通过 146 项：记录解析 44 项，订阅 44 项，连接索引 10 项，Watch 流 33 项，回环 HTTP 6 项，Web 入口 9 项。覆盖固定键与四个字段的校验、不合法的记录跳过后订阅保持就绪、`sandbox` 记录不吊销账户、同一修订号只应用一次、更新的记录再次应用。ruff 在同一范围内由 166 项降到 154 项，没有新增 | 真实 etcd 未执行 |
| 2026-12-21 / 记录契约修订的全量单元测试 | 同上 | `.venv/bin/python -m pytest tests/unit_tests tests/auth tests/unit -q --no-cov -p no:cacheprovider` | 通过 9987 项，跳过 18 项，失败 7 项 | 7 项失败都在 `tests/unit_tests/channel/test_web_proxy_channel.py`：用例要绑定 `127.0.0.2`，开发机的回环接口只有 `127.0.0.1`（`Errno 49`）。该文件和被测代码与 develop 一致，与本批改动无关 |
| 2026-12-21 / 记录契约修订的 ST | 同上 | `.venv/bin/python -m pytest st_test/testcases_gateway --no-cov -q -p no:cacheprovider` | 通过 297 项，失败 1 项 | 失败的是 `test_gateway_tls.py::test_gateway_serves_wss_on_web_and_ws_on_protocol[127.0.0.2]`，原因同上一行（无法绑定 `127.0.0.2`） |
| 2026-12-15 / 契约修订后的用例 | 分支 `feature/user-revocation-subscription`，基于 develop `3208ebb8c`；Python 3.11.14、aiohttp 3.14.5、httpx 0.28.1；etcd 为替身 | `.venv/bin/python -m pytest tests/unit_tests/extensions/test_agentos_auth_revocation_event.py tests/unit_tests/extensions/test_agentos_auth_revocation_watch.py tests/unit_tests/extensions/test_agentos_auth_revocation_service.py tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py --no-cov` | 通过 111 项：标记解析 27 项，Watch 流 35 项，订阅 43 项，回环 HTTP 6 项 | 真实 etcd 未执行 |
| 2026-12-15 / 检视修复回归 | 同上，检视对象为 12-15 17:31–17:33 的四条行内意见（UUID 大小写、快照阶段看门狗、收尾 fail-open、忙队列误判） | 修复后复跑同一命令；稳定性以 service+watch 两文件连跑 8 轮 | 通过 115 项（新增 4 项：大小写一致性、快照卡住、失败先关闸、忙队列不误判）；8 轮 72 项全部通过，无挂起 | 无 |
| 2026-12-16 / PR2 连接索引 | 分支 `feature/user-revocation-connection-index`，基于 develop `5af0aa489`（PR1 已合入后） | `.venv/bin/python -m pytest tests/unit_tests/extensions/test_agentos_auth_revocation_connections.py --no-cov`，另跑全部五个吊销测试文件 | 新增 10 项全过（登记/摘除/重复登记幂等/未登记摘除无副作用/失效拒绝且不留引用/引用钉住标记到最后连接/大小写一致/列表排序）；五文件合计 125 项通过；connections 6 轮复跑零 flake | 无 |
| 2026-12-16 / PR2 检视修复 | 检视对象为 !922 的机器检视（重复登记引用泄漏 P2 + 幂等用例假覆盖 P3） | 修复后复跑 connections 与全部五个吊销测试文件 | 成员检查前移到 retain 之前（重复登记不再取第二次引用）；幂等用例补引用侧断言（一次 unregister 后标记不被引用钉住）；10 项与 125 项全部通过 | 无 |
| 2026-12-17 / PR3 Web 入口接线 | 分支 `feature/user-revocation-web-wiring`，基于 develop `ca55ec5ac`（PR2 合入后） | `python -m pytest tests/unit_tests/channel/test_web_revocation_gate.py --no-cov`；另跑五个吊销测试文件、整个 channel 目录与全量 UT/ST | 新增 6 项全过（握手按 UUID 登记并在断开时摘除；失效账户 1008 拒绝且不留引用；未认证连接不登记；连接中途失效后下一条请求 FORBIDDEN 拒答、FORBIDDEN 前无执行；活跃账户请求照常；无 gate 时握手与派发旁路）；吊销五文件 125 项、channel 目录 958+1 项通过 | 真实 etcd 未执行；gate 为替身（RecordingGate），与 ConnectionIndex 的组装在 PR9 装配批验证 |
| 2026-12-17 / PR3 检视修复 | 检视对象为 !952 的机器检视（3×P2：扩展拦截绕过、gateway.connect 拒绝路径引用泄漏、is_revoked 契约缺口） | 修复后复跑 test_web_revocation_gate.py、五个吊销测试文件与整个 channel 目录 | ①吊销复核前移到 `_handle_request_message` 的扩展拦截之前（与企业门禁同位）；②登记挪到 gateway.connect 放行之后，被拒绝的连接不再泄漏引用；③`ConnectionIndex` 公开 `is_revoked`（转查订阅）并写入 spec 4.2a，新增真实索引构造 WebChannel 的用例。新增 3 项用例（拒绝不留登记、扩展拦截前阻断、真实索引派发复核不抛 AttributeError 且引用释放）；9 项与 1080+1 项全部通过 | 无 |
| 2026-12-10 / 初版用例（旧 JSON 契约） | 基于 develop `c34250de2` | 同一条命令 | 通过 125 项（52/30/37/6），契约修订后缩减重写 | 旧契约的用例随契约一并替换 |
| 2026-12-10 / 稳定性 | 初版 | 同一条命令连续运行 20 轮；自检修复后对订阅、Watch 与回环用例再连跑 10 轮 | 每轮通过，没有挂起 | 无 |
| 2026-12-10 / 全量单元测试 | 初版，基于 develop `c34250de2` | `.venv/bin/python -m pytest tests/unit_tests tests/auth tests/unit -q --no-cov -p no:cacheprovider` | 变基后通过 8381 项，跳过 17 项，失败 0 项 | 无 |
| 2026-12-15 / 契约 ST | 契约修订后，基于 develop `3208ebb8c` | `.venv/bin/python -m pytest st_test/testcases_gateway --no-cov -q -p no:cacheprovider` | 通过 296 项 | 无 |
| 2026-12-10 / etcd 网关的行为 | etcd 源码 v3.5.21 与 v3.6.17 | 阅读 `request_Watch_Watch_0`、`recvLoop`、`progressIfSync` 和官方 Go 客户端的 `IsProgressNotify` | 两版网关的行为一致，实现按此编写 | 属于源码核对，不是运行验证 |
| 2026-12-10 / aiohttp 的双工能力 | aiohttp 3.14.5，回环服务器 | 在请求体保持打开时先后写入两条消息，同时读取响应 | 两条消息都到达服务器，响应可以同时读取 | 探针是一次性的脚本，没有留在仓库里 |

### 可见行为、副作用与证据有效范围

PR1–PR7 没有改变 Gateway 的对外行为（订阅组件与连接索引没有被装配）。PR9 起，在一体机运行时下（配置了 etcd 端点、不是企业版）对外行为有了变化：启动时最多等待 30 秒读完删除记录，读不到时进程不启动；已删除账户的新连接被拒绝（WebSocket 1008，被代理的 HTTP 请求 403），它的存量连接被关闭，定时任务被删除，实例被停止；删除沙箱后，对应的实例被停止。个人版、企业版和没有配置 etcd 端点的一体机运行时不装配，对外行为不变。

- 模型和用户可见结果：已删除账户的连接以 1008 `account revoked` 关闭，它的定时任务被删除、实例被停止；删除沙箱后该实例被停止。
- 真实入口：装配后的行为用真实的订阅加替身的 etcd、定时任务控制器和路由器验证。两个入口拿到连接索引、进程读完删除记录之后才监听，由启动流程的契约测试验证。
- 独立副作用：装配后，进程在运行期间读取 etcd，向路由器发出停止实例的请求，删除定时任务。订阅暂停期间，访问 etcd 的请求会一直重试。

以上证据对应当前提交。以下情况需要重新验证：换用真实 etcd；更换 aiohttp、grpcio 或 Python 的小版本。

## 验证结论

- 已证明范围：删除记录（键的两种形态、键与值在账户和 scope 上一致、四个字段、UUID 与 scope 取值）的校验，不合法记录的跳过，`user` 与 `sandbox` 两种记录的分派、多条记录的快照和 `sandbox` 记录的按键去重；Watch 流对订阅确认、变更、进度、取消和压缩的识别，以及无法解析的内容被拒绝；订阅的状态转移、代次、活性检测、暂停和恢复；失效标记的保留和引用；在真实的 HTTP 栈上进度请求与订阅请求位于同一个请求；非 200 应答读错误体失败时不泄漏连接并换端点重试；`kv_client` 与 `endpoints` 不一致时立即报错；Web 入口的握手登记、1008 拒绝、派发阻断与默认关闭旁路；web_proxy 入口的鉴权后登记、转发前拒绝、HTTP 应答与流式复核、隧道转发复核与摘除；关闭执行器按索引以 1008 关闭已删除账户的连接，失败与超时不影响其余连接；路由器对删除会话的请求在没有就绪实例时不创建沙箱；定时任务清理执行器的查找范围、企业版下的停止运行与删除会话、读取失败不当作没有任务、没有清理完时一直重试、账户查空后再确认一遍、失败隔离，以及回调先返回而删除在后台进行；装配的启用条件与端点来源；装配之后删除账户时关闭连接、清理定时任务、停止实例，删除沙箱时只停止那一个实例；启动时等待第一轮完成，超时后不启动；关停的顺序、等待上限和关停后不再清理；服务装配、Web 通道和启动流程三处接线。
- 未覆盖或未通过的承诺：没有在真实 etcd 上运行，gRPC 与 JSON 网关两种传输都只在替身和回环服务器上验证过。停止实例在装配测试里用替身路由器验证，没有在真实环境运行。暂停超过 30 秒后的 1013/503 只用替身验证，没有和管理面、客户端联调。写出前检查与 TUI 接线（原 PR4）已关闭，不再实施；“取消尚未交给下游的请求”由关闭连接代替。按会话划分实例的部署里，删除会话的请求定位不到实例，被删除账户的定时任务会一直重试并告警，尚未设计解决办法；
- 可支持的交付判断：九个 MR 的范围（I-01、Web 入口与 web_proxy 入口接线、关闭连接与清理定时任务的执行器、装配、订阅暂停期间的入口行为）已经实现并经过替身验证。装配只在一体机运行时下生效，其他部署的行为不变。真实 etcd 上的验证，以及和管理面、客户端的联调，是仍需完成的两项。

### 覆盖与资料同步

- 已盘点：与通知订阅相关的现有代码，包括 `common/etcd/client.py`、registry watcher、config updater、Web 和 TUI 的握手入口。
- 已理解：etcd JSON 网关的 Watch 用法和进度请求的规则，依据是两版源码。
- 已检视：本批新增的四个源文件和四个测试文件；12-15 复核了检视意见两条（session 泄漏与端点一致性）并修复。
- 已更新：spec `S_02_auth_revocation_subscription` 随 12-15 与 12-21 两次契约修订同步；设计文档 5.2、6.1 与验证表同步到定稿契约和两层键方案；PR5 增加 4.2e（web_proxy 入口接线）；PR6 增加 4.2f（关闭执行器与后台任务）；PR7 增加 4.2g（定时任务清理）；PR9 增加 4.2h（装配），并在 1.3 和 4.3 补上 gRPC 优先的传输选择（12-22 起这样实现，此前规格只写了 JSON 网关）；订阅暂停期间的入口行为增加 4.2i，并在 4.2a、4.2b、4.2e 补上不可用期间的接口与行为。
- 明确排除：按记录停止实例已随 !951 合入。写出屏障与 TUI 入口的检查（原 PR4）已关闭，不再实施；“取消尚未交给下游的请求”由关闭连接代替。

### 2026-12-29 订阅主任务的停止与再启动

沿用[订阅规约](../specs/agentos/S_02_auth_revocation_subscription.md) I-7 和 4.2。`_run` 结束时用同一条
任务身份判断清空槽位并发布停止状态，避免在 `finally` 中提前返回。`stop` 仍负责同步关闸，
未开始执行就被取消的任务仍由 `stop` 回收。未改超时、重连、记录处理或装配条件。
Python 3.14 的冷导入复现及原因见[故障记录](../bugfix/agentos/B_20261229_1050_revocation-task-finalization.md)。

Windows、Python 3.14.0、pytest 9.1.1，`c958d3aaa` 与本次候选，隔离字节码缓存。
`python -m pytest --no-cov` 选择 `tests/unit_tests/extensions/test_agentos_auth_revocation_*.py`、
渠道的 `test_web_revocation_gate.py`、`test_web_proxy_revocation_gate.py` 和集成的
`test_agentos_auth_revocation_watch_wire.py`。基线仅放宽上述 `SyntaxWarning` 后 275 项通过，
候选按仓库严格策略 276 项通过；另跑 `test_application_assembly_contract.py -k revocation`，候选 2 项通过。
新增测试用事件控制旧任务延迟结束，核对停止、取消结果和新一轮就绪。回环 HTTP 不等于真实 etcd。

两侧均从上述计数中排除 `test_agentos_auth_revocation_jobs.py` 及
`test_a_record_that_arrives_again_closes_the_account_once_more`，合计 12 项。
后者两侧单独运行 8 秒后栈均停在 `BackgroundJobs.drain`；后台任务的完成回调调度不由本次订阅收尾修改。
反向导入守卫含测试两侧同报 6 处，新增 0 处。

### 2026-12-29 服务后断流的退避档位

按 [S_02 第 5 章](../specs/agentos/S_02_auth_revocation_subscription.md) 和决策 15 校正选档。
已服务轮结束时失败数归零，下一次尝试使用首档。失败数仍由 `_run` 管理，
`_reconnect_delay` 只把它换算到首档至末档之间；不把已服务轮计为一次失败，否则下一次快照失败会提前加长等待。
不改配置、暂停容忍期或入口行为。见[故障与对照](../bugfix/agentos/B_20261229_1442_revocation-reconnect-step.md)。

Windows、Python 3.14.0、pytest 9.1.1，基线 `cbbb61efe` 与本分支，使用相同的 Gateway 虚拟环境。
`python -m pytest --no-cov -q -o log_cli=false` 选择 `tests/unit_tests/extensions/` 下的
`test_agentos_auth_revocation_` 系列 `service`、`assembly`、`connections`、`watch` 四个文件和
`tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py`，127 项通过。
另选 `tests/unit_tests/channel/` 的 `test_web_revocation_gate.py`、`test_web_proxy_revocation_gate.py`
及 `tests/unit_tests/gateway/test_application_assembly_contract.py`，`-k revocation`，36 项通过。
含测试的反向导入守卫与基线相同，仍报 6 处。本地 agent-core `4b98e7482`、security-mask `ea2aea1b2`
与锁定版本不同。未验证真实 etcd 或全仓；更改退避策略或装配参数后需重验。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 没有在真实 etcd 上运行 | 开发环境没有 etcd | 与真实 etcd 的差异只能由实际运行发现；gRPC 与 JSON 网关两种传输的首次就绪、重连和压缩都没有在真实 etcd 上运行过 | 在有 etcd 的环境验证进度请求与修订号的顺序，以及两种传输 |
| PR2 连接索引 | 已实现并合入：`ConnectionIndex`（register/unregister/connections/user_ids），登记时 retain、摘除时 release，失效账户拒绝登记且不留引用 | 已由 PR3 接入 Web 入口，由 PR9 装配 | 已闭合 |
| PR3 Web 入口接线 | 已实现：`WebChannel` 构造注入 `revocation_gate`（None 旁路），握手登记/1008 拒绝，`dispatch_web_request` 复核 FORBIDDEN，断开摘除；UUID 存连接属性，路由身份不变 | 已由 PR9 装配：一体机运行时下 `WebChannel` 拿到装配对象的连接索引，失效连接由 PR6 的执行器关闭；其他部署仍为 None | 已闭合 |
| PR4 写出屏障与 TUI | 已关闭（12-22），不再实施：一体机不向用户提供 TUI 和 ACP 入口；WebSocket 连接在账户失效后由 PR6 关闭，关闭之后不再有写出 | Web 入口没有写出前的检查：账户失效之后、连接关闭之前，已在执行的请求产生的流仍会写出 | 已闭合。如需拦住这段写出，在 `base_ws_channel.py` 写出前复核失效 |
| PR5 web_proxy | 已实现：鉴权后登记、转发前复核、HTTP 应答与流式复核、隧道转发复核与摘除；`revocation_gate` 默认 None 即旁路 | 已由 PR9 装配：与 WebSocket 入口共用同一个通道对象，因此共用同一个连接索引。已删除账户在删除前建立的流和隧道会被结束，但不会收到明确的关闭码 | 已闭合 |
| PR6 关闭动作 | 已实现：`close.py` 按索引以 1008 关闭已删除账户的连接，失败与超时不影响其余连接；`ConnectionCloser` 把关闭交给 `BackgroundJobs` 在后台执行，回调立即返回 | 已由 PR9 装配：`on_revoke` 交给订阅；关停时先等待手头的关闭（最多 5 秒），再 `aclose()` | 已闭合 |
| PR7 定时任务清理 | 已实现：`cron_cleanup.py` 按记录里的 `user_name`（以及 `user_id`）删除该账户的全部定时任务，不做归属检查，连同会话和正在执行的任务一起处理（企业版相同）；存储读不到或有任务没能删除时重试，仍没有清理完时告警；`CronCleaner` 把删除交给 `BackgroundJobs` 在后台执行，回调立即返回 | 已由 PR9 装配：`on_revoke` 交给订阅，订阅每进入一次 `ready` 就调用一次 `retry_now()`。中断正在执行的任务是尽力而为 | 在真实的任务存储上验证 |
| 实例停止（原 PR8） | 已由 !951 提供：`auth_revocation/instance_stop.py` 的处理器和分发器，`ManagedRouter.stop_instance`、`stop_user_instances`。已由 PR9 装配：`on_revoke` 和 `on_sandbox_delete` 都接到分发器 | 关停时还在进行的停止尝试被取消，它们的记录在下次启动时重读 | 在真实环境验证 |
| PR9 应用装配 | 已合入（MR !1296）：`assembly.py` 的 `assemble_revocation` 和 `RevocationRuntime`，以及服务装配、Web 通道、启动流程三处接线 | 暂停超过 30 秒后的入口行为见下一行 | 与管理面、客户端联调 |
| 订阅暂停期间的入口行为 | 已实现（基于 !1296 合入后的 develop）：连接索引的可用状态、装配对象的 30 秒暂停计时、以 1013 关闭全部已登记连接；两个入口在不可用期间回 503、1013、`SERVICE_UNAVAILABLE`，流和隧道停止交付；用户文档已补充关闭码的含义 | 只用替身验证；没有登记身份的连接不会被关闭，它们上面的请求同样被拒绝 | 与管理面、客户端联调：1008 之后客户端清凭据，1013 和 503 之后客户端保留凭据、退避重连 |
| 请求或响应经过会缓存整个请求体的中间件时，Watch 无法工作 | 已知限制 | 这类部署下订阅无法建立，会一直处于暂停 | 部署时确认 Gateway 到 etcd 之间没有这样的中间件 |
| 所有删除共用一个键 | 已闭合：12-21 改为删用户和删实例的记录分在两层的键上（决策 30） | 新的删除不再替换别的删除的记录 | 已闭合 |
| 键的租约随最后一次写入变化 | 已闭合：每条记录自带租约，互不影响 | 无 | 已闭合 |
| 进程离线超过记录的租期 | 记录带租约，etcd 不长期保留 | 离线或订阅暂停超过租期（`user` 记录 24 小时、`sandbox` 记录 10 分钟）时，这段时间的记录已经过期，恢复后读不到；被删除用户的定时任务和实例可能残留 | 契约由管理面与 Gateway 双方约定；需要更长的窗口时调整租约 |
| 记录串行处理，被打断的那一条不会补做 | 订阅以快照为准恢复；失效标记一旦生效，同一账户的 `on_revoke` 不再触发 | 回调超过 15 秒时订阅暂停并从新的快照开始；排在后面的记录仍会被应用，但被打断的这一条里，回调尚未登记的部分在这个进程里不再执行。账户保持失效，写出仍被拦住。PR6 起回调只登记后台任务并立即返回，已登记的任务不随订阅暂停而取消 | 如需补做，要为未完成的清理增加有次数上限的重试：无条件重试会让一直失败的清理反复执行。PR6–PR8 把耗时的操作放到后台执行，并用告警报告结果 |
