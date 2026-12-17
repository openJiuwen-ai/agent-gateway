---
id: F_20261210_1341_agentos_auth_revocation_subscription
title: AgentOS 账户吊销订阅实施与决策归档
type: F
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [extensions/agentos]
files: [agent_gateway/extensions/agentos/auth_revocation/__init__.py, agent_gateway/extensions/agentos/auth_revocation/event.py, agent_gateway/extensions/agentos/auth_revocation/watch.py, agent_gateway/extensions/agentos/auth_revocation/service.py, agent_gateway/extensions/agentos/auth_revocation/connections.py, agent_gateway/channel_manager/web/web_connect.py, agent_gateway/channel_manager/web/invoke.py, tests/unit_tests/extensions/test_agentos_auth_revocation_event.py, tests/unit_tests/extensions/test_agentos_auth_revocation_watch.py, tests/unit_tests/extensions/test_agentos_auth_revocation_service.py, tests/unit_tests/extensions/test_agentos_auth_revocation_connections.py, tests/unit_tests/channel/test_web_revocation_gate.py, tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py]
designs: [D-20261210-1341-agentos-auth-revocation]
design_note: null
---

# AgentOS 账户吊销订阅实施与决策归档

## 关联依据

- 设计：[D-20261210-1341-agentos-auth-revocation](../designs/active/D-20261210-1341-agentos-auth-revocation/design.md)。
- spec：[S_02_auth_revocation_subscription](../specs/agentos/S_02_auth_revocation_subscription.md)，适用于订阅组件被创建并启动之后的行为。
- 日期：2026-12-10 初版；2026-12-15 按新版方案修订通知契约后重写。
- 实际实施范围：PR1（订阅基础，已合入 develop，squash `10e21cd86`）、PR2（连接索引，已合入 develop）与 PR3（Web 入口接线，本批）共九个小 MR 中的前三个。PR3 把 `ConnectionIndex` 接到 Web 入口：`WebChannel` 构造新增 `revocation_gate` 参数（None 即未启用），握手拿到 IAM UUID 后登记（失效账户 1008 拒绝），`dispatch_web_request` 入口复核失效即 FORBIDDEN 拒答，断开时摘除。后六个 MR（写出屏障与 TUI、web_proxy、关闭动作、定时任务清理、实例停止、应用装配）尚未实施。
- 契约来源：`2026-12-09 方案文档《用户删除后的登录态吊销与连接注销设计》`（第 5.3 节定义标记结构）。12-15 修订：初版按 `/mindagent/{认证域}/auth/revocations/{事件 ID}` JSON 通知实现；新版方案把标记改为 `/agentos/manager/deleted-user/{username}`，值为纯 UUID，lease 86400 秒，按 username 键、按 UUID 匹配。本文件描述修订后的现状。

## 决策归属与关系

本记录是该设计的首次实施记录，没有需要续写或替代的既有 feature。后两批在同一记录中续写。设计与实施的偏差见“与设计的偏差”。

## 上下文与跨边界影响

以下事实均已核实，是本批实现的依据：

- **etcd 的 JSON 网关把一条双向 Watch 流放在一个 HTTP 请求上。** etcd v3.5.21 和 v3.6.17 的 `etcdserverpb/gw/rpc.pb.gw.go`（`request_Watch_Watch_0`）用一个解码器持续读取请求体，把每一条 `WatchRequest` 发送到同一个 gRPC 流，再把应答逐条写回响应体。结论来自阅读源码，没有在真实 etcd 上运行。
- **进度请求的应答规则。** v3.5.21 的服务端收到 `progress_request` 后调用 `RequestProgressAll`；只有该流上的订阅都已跟上存储时才发送进度通知，否则不发送（`mvcc/watchable_store.go` 的 `progressIfSync`）。
- **进度通知没有专门的标记。** 服务端不设置 `is_progress_notify`。官方 Go 客户端（v3.5.21 `client/v3/watch.go` 的 `IsProgressNotify`）把没有事件、不是订阅确认也不是取消、没有压缩修订号并且带有修订号的应答认定为进度通知。
- **需要能同时收发的 HTTP 客户端。** aiohttp 3.14.5 在后台任务里写请求体，在请求体写完之前就能返回响应；用一个回环服务器做的探针确认了可以在读响应的同时继续写请求体。httpx 0.28.1 在读完请求体之后才读取响应，做不到这一点。
- **Python 3.11 的 `asyncio.wait_for` 可能吞掉取消。** 等待方被取消时，如果被等待的对象已经完成，`wait_for` 返回它的结果，不抛出 `CancelledError`（3.11.14 的 `asyncio/tasks.py`）。3.12 起 `wait_for` 改为基于 `asyncio.timeout` 实现，没有这个行为。

跨边界：管理面（Manager）是通知的生产者，本仓库没有它的实现；标记的键和值格式以方案文档 5.3 为准。etcd 是通知的存储，本仓库只读。

## 实际实现与开发决策

**沿用设计的部分**：标记的键前缀 `/agentos/manager/deleted-user/` 和纯 UUID 值；标记保留 86400 秒；按 IAM 用户 UUID 匹配；失效不可逆；遇到无法理解的标记时暂停；订阅的三个状态和每一轮的步骤（快照、从下一修订号订阅、订阅确认、进度确认、就绪）；进度请求间隔 5 秒、静默超时 15 秒。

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
15. **重连间隔从最短值开始。** 第一个未服务的轮即等待 `reconnect_delays` 的第一个值（0.5 秒），逐次取更长。
16. **`wait_until_ready` 每次唤醒后复核状态。** 先就绪后停止的时序里，唤醒不能代替状态本身。
17. **UUID 大小写归一。** 标记值里的 UUID 统一转小写后作为匹配键，`is_revoked` 按小写比较；username 只作审计与同名隔离，不参与匹配。
18. **`EtcdRevocationStore` 传入 `kv_client` 时校验端点一致。** 两参数指向不同集群时立即抛 `ValueError`，而不是静默忽略 `endpoints`（检视意见）。
19. **非 200 应答读错误体失败也按 `EtcdError` 处理。** 读错误体的传输异常被转换进错误消息，响应照常关闭、换下一个端点，不再泄漏 session（检视意见）。
20. **UUID 大小写在所有查询入口归一。** `is_revoked`/`retain_user`/`release_user` 统一经小写归一后进入失效标记表，与 `parse_deleted_user_mark` 的存储形式一致，避免大写入参漏判或引用计数残留（12-15 检视意见）。
21. **快照应用阶段也受看门狗约束。** 快照标记的搬移应用挪进 applier worker（`_apply_snapshot_then_loop`），快照条目带到达时间戳，`on_revoke` 卡住时同样触发消息等待超时（12-15 检视意见）。
22. **本轮失败先同步关闸再清理。** `_subscribe` 的收尾先 `_enter(PAUSED, "round ended")`，随后有界（5 秒）取消并收集 workers；回调吞掉取消不再保持 READY（12-15 检视意见，fail-open 修复）。
23. **消息等待按“最老未应用”计。** `_pending_arrivals` 为每条到达消息记一个时间戳，应用一条弹一条，看门狗只看最老未应用的等待，持续忙的队列不会被误判停滞（12-15 检视意见）。
24. **`stop` 的 reason 不被迟到的收尾覆盖。** 停止超时路径最后再以 `stopped` 记一次原因；`_run` 的 finally 在任务已被 `stop` 接管时不再覆盖。

## 与设计的偏差

| # | 设计 | 实际做法 | 原因与影响 |
| --- | --- | --- | --- |
| 1 | 方案文档 5.2 要求“发现 Watch 断线或订阅失败时关闭相关存量连接，使用 1013” | 订阅只进入暂停并关闸；关闭连接属于第二批清理接线 | 本批未接入任何入口，没有可关闭的存量连接。闸门状态已可供第二批使用 |
| 2 | 方案文档 5.2 恢复时“对存量凭据做一次校准” | 校准钩子已按 12-10 版实现，12-15 按新版方案移除 | 新版方案 5.2 的恢复策略是“新连接重新经过 Manager 鉴权，不保存 token 做批量复核”，不需要校准钩子 |
| 3 | I-01 的验证要求在真实 etcd 上验证进度请求和修订号的顺序 | 阅读两版 etcd 的源码核对行为，并在回环服务器的替身上验证线的用法；真实 etcd 上没有运行 | 开发环境没有 etcd 和容器运行时。与真实 etcd 的差异只能由实际运行发现，列为遗留 |

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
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

前两批没有改变 Gateway 的任何对外行为（订阅组件与连接索引没有被装配）。PR3 引入 Web 入口的接线点，但 `revocation_gate` 默认 None：未装配（PR9 之前）时握手与派发路径逐分支旁路，对外行为不变。可以被观察到的是接线本身：构造传入 gate 后，握手登记、失效拒绝 1008、派发 FORBIDDEN 拒答、断开摘除都可通过替身验证。

- 模型和用户可见结果：无（默认关闭）。
- 真实入口：WebChannel 构造参数；测试直接构造并驱动 `handle_connection`。
- 独立副作用：无。gate 为替身时不触任何外部系统。

以上证据对应当前提交。以下情况需要重新验证：换用真实 etcd；更换 aiohttp 或 Python 的小版本；清理接线合入后。

## 验证结论

- 已证明范围：删除标记（键前缀、单段 username、UUID 值）的校验；Watch 流对订阅确认、变更、进度、取消和压缩的识别，以及无法解析的内容被拒绝；订阅的状态转移、代次、活性检测、暂停和恢复；失效标记的保留和引用；在真实的 HTTP 栈上进度请求与订阅请求位于同一个请求；非 200 应答读错误体失败时不泄漏连接并换端点重试；`kv_client` 与 `endpoints` 不一致时立即报错；Web 入口的握手登记、1008 拒绝、派发阻断与默认关闭旁路。
- 未覆盖或未通过的承诺：没有在真实 etcd 上运行。写出屏障、web_proxy、连接关闭、实例停止和定时任务移除（后续批次）没有实现，也没有验证。
- 可支持的交付判断：前三批的范围（I-01 与 Web 入口接线）已经实现并经过替身验证，可以作为写出屏障与清理接线的基础。默认关闭下不改变现有行为。

### 覆盖与资料同步

- 已盘点：与通知订阅相关的现有代码，包括 `common/etcd/client.py`、registry watcher、config updater、Web 和 TUI 的握手入口。
- 已理解：etcd JSON 网关的 Watch 用法和进度请求的规则，依据是两版源码。
- 已检视：本批新增的四个源文件和四个测试文件；12-15 复核了检视意见两条（session 泄漏与端点一致性）并修复。
- 已更新：spec `S_02_auth_revocation_subscription` 随契约修订同步。
- 明确排除：连接登记、请求派发和写出的检查、按 UUID 停止实例、按归属移除定时任务。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 没有在真实 etcd 上运行 | 开发环境没有 etcd | 与真实 etcd 的差异只能由实际运行发现 | 在有 etcd 的环境验证进度请求与修订号顺序 |
| PR2 连接索引 | 已实现并合入：`ConnectionIndex`（register/unregister/connections/user_ids），登记时 retain、摘除时 release，失效账户拒绝登记且不留引用 | 已由 PR3 接入 Web 入口 | 已闭合 |
| PR3 Web 入口接线 | 已实现：`WebChannel` 构造注入 `revocation_gate`（None 旁路），握手登记/1008 拒绝，`dispatch_web_request` 复核 FORBIDDEN，断开摘除；UUID 存连接属性，路由身份不变 | `revocation_gate` 尚无生产装配方（PR9 前默认 None，行为与未引入一致）；失效连接不会被主动关闭（PR6） | PR4 起接入写出屏障；PR6 关闭动作 |
| PR4 写出屏障与 TUI / PR5 web_proxy | 尚未实现 | 通知到达后存量连接不被关闭，在途写出不被丢弃 | 设计 6.1。按原 UUID 失效连接、停止派发与投递 |
| PR6 关闭动作 | 尚未实现 | `on_revoke` 仍为空操作 | 设计 6.1。1008 关闭、幂等合并 |
| PR7 定时任务清理 | 尚未实现 | 定时任务不被清理 | 设计 6.1。按归属删除 + 取消在途 |
| PR8 实例停止 | 尚未实现 | 托管实例不被停止 | 设计 6.1。强制停止（绕过 idle 守卫）、3 次重试后告警 |
| PR9 应用装配 | 尚未实现 | 订阅没有启动，闸门没有接到任何入口 | 设计 6.1。装配与启用条件、暂停 30 秒后 1013/503 |
| 请求或响应经过会缓存整个请求体的中间件时，Watch 无法工作 | 已知限制 | 这类部署下订阅无法建立，会一直处于暂停 | 部署时确认 Gateway 到 etcd 之间没有这样的中间件 |
| 标记只支持纯 UUID 值 | 契约即如此 | 其他值形态（JSON 封装等）使订阅暂停 | 方案变更时同步 5.3 契约与本组件 |
