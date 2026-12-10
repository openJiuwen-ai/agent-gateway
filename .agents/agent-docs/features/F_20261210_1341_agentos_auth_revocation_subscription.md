---
id: F_20261210_1341_agentos_auth_revocation_subscription
title: AgentOS 账户吊销订阅实施与决策归档
type: F
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [extensions/agentos]
files: [agent_gateway/extensions/agentos/auth_revocation/__init__.py, agent_gateway/extensions/agentos/auth_revocation/event.py, agent_gateway/extensions/agentos/auth_revocation/watch.py, agent_gateway/extensions/agentos/auth_revocation/service.py, tests/unit_tests/extensions/test_agentos_auth_revocation_event.py, tests/unit_tests/extensions/test_agentos_auth_revocation_watch.py, tests/unit_tests/extensions/test_agentos_auth_revocation_service.py, tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py]
designs: [D-20261210-1341-agentos-auth-revocation]
design_note: null
---

# AgentOS 账户吊销订阅实施与决策归档

## 关联依据

- 设计：[D-20261210-1341-agentos-auth-revocation](../designs/active/D-20261210-1341-agentos-auth-revocation/design.md)。
- spec：[S_02_auth_revocation_subscription](../specs/agentos/S_02_auth_revocation_subscription.md)，适用于订阅组件被创建并启动之后的行为。
- 日期：2026-12-10。
- 实际实施范围：设计 6.1 的第一批（I-01 订阅基础），即 `agent_gateway/extensions/agentos/auth_revocation/` 包：通知解析、快照读取与 Watch 流、订阅状态机。第二批（连接登记与吊销屏障）和第三批（恢复校准与应用装配）尚未实施，订阅目前没有接入任何生产入口。

## 决策归属与关系

本记录是该设计的首次实施记录，没有需要续写或替代的既有 feature。后两批在同一记录中续写。设计与实施有一处偏差，见“与设计的偏差”第 1 项。

## 上下文与跨边界影响

以下事实均已核实，是本批实现的依据：

- **etcd 的 JSON 网关把一条双向 Watch 流放在一个 HTTP 请求上。** etcd v3.5.21 和 v3.6.17 的 `etcdserverpb/gw/rpc.pb.gw.go`（`request_Watch_Watch_0`）用一个解码器持续读取请求体，把每一条 `WatchRequest` 发送到同一个 gRPC 流，再把应答逐条写回响应体。结论来自阅读源码，没有在真实 etcd 上运行。
- **进度请求的应答规则。** v3.5.21 的服务端收到 `progress_request` 后调用 `RequestProgressAll`；只有该流上的订阅都已跟上存储时才发送进度通知，否则不发送（`mvcc/watchable_store.go` 的 `progressIfSync`）。
- **进度通知没有专门的标记。** 服务端不设置 `is_progress_notify`。官方 Go 客户端（v3.5.21 `client/v3/watch.go` 的 `IsProgressNotify`）把没有事件、不是订阅确认也不是取消、没有压缩修订号并且带有修订号的应答认定为进度通知。
- **需要能同时收发的 HTTP 客户端。** aiohttp 3.14.5 在后台任务里写请求体，在请求体写完之前就能返回响应；用一个回环服务器做的探针确认了可以在读响应的同时继续写请求体。httpx 0.28.1 在读完请求体之后才读取响应，做不到这一点。
- **Python 3.11 的 `asyncio.wait_for` 可能吞掉取消。** 等待方被取消时，如果被等待的对象已经完成，`wait_for` 返回它的结果，不抛出 `CancelledError`（3.11.14 的 `asyncio/tasks.py`）。3.12 起 `wait_for` 改为基于 `asyncio.timeout` 实现，没有这个行为。

跨边界：管理面是通知的生产者，本仓库没有它的实现；通知的键和值格式以 spec 4.1 为准。etcd 是通知的存储，本仓库只读。

## 实际实现与开发决策

**沿用设计的部分**：通知的键前缀和值结构；订阅的三个状态和每一轮的步骤（快照、从下一修订号订阅、订阅确认、校准、进度确认、就绪）；进度请求间隔 5 秒、静默超时 15 秒、通知保留期 1800 秒；按认证域和 IAM 用户 ID 匹配；失效不可逆；遇到无法理解的通知时暂停。

**开发中作出的选择**：

1. **Watch 用 aiohttp，快照沿用现有客户端。** 范围读取继续使用 `EtcdJsonClient`，保留它的端点轮换和 TLS 设置。只有 Watch 流改用 aiohttp，因为现有客户端不能在读响应的同时写请求。没有新增依赖，aiohttp 已经是 Gateway 的直接依赖。
2. **流的打开方式可以注入。** `EtcdWatchStream` 通过一个可替换的打开函数获得 HTTP 响应。默认实现使用 aiohttp；测试用它在不建立套接字的情况下检查流写出和读到的内容。
3. **进度通知按官方客户端的规则识别。** 见上文。显式带有 `is_progress_notify` 的应答同样不带事件，因此也按进度处理。
4. **活性由看门狗单独计时，以消息到达的时刻为准。** 请求进度、判断流是否静默在一个独立任务里进行。消息从流上读到时记为一次活性证据，不等到它被处理。这样调用方关闭连接较慢时，流不会被误判为静默；调用方关闭连接较慢时，流的静默也照样能被发现。
5. **看门狗是唯一的计时者。** 等待订阅确认、等待校准、等待进度确认这三步自己不设超时，都由看门狗判定是否超时。这样暂停的原因只有一种来源，不会因两个计时器先后不同而变化。
6. **进度确认由按顺序处理消息的一方发起。** 进度屏障的请求写进消息队列，由处理消息的任务在轮到自己时发出。它之前到达的消息已经全部处理完，之后到达的进度确认才作为放行的依据。
7. **订阅确认之前不请求进度。** etcd 只为已经创建的订阅回答进度请求，更早的请求得不到回答。
8. **失效标记的保留。** 标记在通知已经不在 etcd 中、没有该账户的引用、并且从首次标记起已满保留期时才删除。握手和连接通过 `retain_user` 与 `release_user` 持有引用，供第二批使用。通知是否还在 etcd 中，由流上的删除事件和每一轮开始时的快照判断。
9. **打开 Watch 的总时限为 10 秒。** 连接和等待状态行合计超过 10 秒即视为失败，换下一个端点。响应流本身不设读取超时，流是否静默交给看门狗判断。
10. **应用消息的任务里不使用 `asyncio.wait_for`。** 第一版用它定时清理失效标记。在 Python 3.11 上，任务被取消时如果队列里恰好有消息，`wait_for` 会返回这个消息而不抛出 `CancelledError`，任务因此察觉不到取消，订阅无法停止。改为直接等待队列之后问题消失。清理失效标记改由看门狗的定时节拍执行。
11. **停止订阅最多等待 5 秒。** 调用方的校准或回调如果不响应取消，停止订阅不再无限期等待，而是记录告警后返回。
12. **校准期间继续处理通知。** 校准由调用方提供，订阅在它执行期间照常应用到达的通知，不会因为校准耗时而积压。
13. **通知格式的校验从严。** 认证域限定为 1 到 63 个小写字母、数字或中间的连字符；用户 ID 要求 1 到 128 个非空白可打印字符，不要求必须是 UUID 的形式，以免账户标识的格式变化导致整个认证域暂停。
14. **停止时同步关闸。** `stop` 先把状态置为 `paused` 再等待后台任务。调用方的校准或回调不响应取消时，闸门不会因此保持打开；后台任务超过 5 秒未结束记录告警，任务尚未结束期间 `start` 不会再启动一轮。
15. **状态观察者协程在后台运行。** 进入某状态时不等待 `on_state_change` 的协程返回，观察者卡住或抛错只记录日志，不影响状态转移和停止。
16. **已到达但未被处理的消息同样受超时约束。** 看门狗除流静默外还检查最早已到达未应用消息的等待时长，超过超时即暂停一轮：`on_revoke` 卡住时流本身是活的，但被点名的账户不能一直可用。
17. **重连间隔从最短值开始。** 第一个未服务的轮即等待 `reconnect_delays` 的第一个值（0.5 秒），逐次取更长。
18. **`wait_until_ready` 每次唤醒后复核状态。** 先就绪后停止的时序里，唤醒不能代替状态本身。

## 与设计的偏差

| # | 设计 | 实际做法 | 原因与影响 |
| --- | --- | --- | --- |
| 1 | I-01 的验证要求在真实 etcd 上验证进度请求和修订号的顺序 | 阅读两版 etcd 的源码核对行为，并在回环服务器的替身上验证线的用法；真实 etcd 上没有运行 | 开发环境没有 etcd 和容器运行时，官方二进制的下载地址不可达。进度请求在同一条请求上发出、修订号按顺序处理这两点由替身测试覆盖；与真实 etcd 的差异只能由实际运行发现，列为遗留 |

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-10 / 新增用例 | 分支 `feature/user-revocation-subscription`，基于 develop `c34250de2`（提交前自 `0dd120a6a` 变基，纳入修复 `managed_router` 导入的上游提交）；Python 3.11.14、aiohttp 3.14.5、httpx 0.28.1；etcd 为替身 | `.venv/bin/python -m pytest tests/unit_tests/extensions/test_agentos_auth_revocation_event.py tests/unit_tests/extensions/test_agentos_auth_revocation_watch.py tests/unit_tests/extensions/test_agentos_auth_revocation_service.py tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py --no-cov` | 通过 125 项：通知解析 52 项，Watch 流 30 项，订阅 37 项，回环 HTTP 6 项 | 真实 etcd 未执行 |
| 2026-12-10 / 稳定性 | 同上 | 同一条命令连续运行 20 轮；自检修复后对订阅、Watch 与回环用例再连跑 10 轮 | 每轮通过，没有挂起 | 无 |
| 2026-12-10 / 全量单元测试 | 同上 | `.venv/bin/python -m pytest tests/unit_tests tests/auth tests/unit -q --no-cov -p no:cacheprovider` | 变基后通过 8381 项，跳过 17 项，失败 0 项。变基前在 `0dd120a6a` 上失败 2 项（`tests/unit_tests/extensions/test_agentos_router.py` 按 `managed_router` 旧路径导入），属基线既有失败，已由上游提交修复 | 无 |
| 2026-12-10 / 契约 ST | 同上 | `.venv/bin/python -m pytest st_test/testcases_gateway --no-cov -q -p no:cacheprovider` | 通过 296 项 | 无 |
| 2026-12-10 / 自检修复的回归 | 同上，检视对象为 develop 基线到工作树的差异 | 修复停止时关闸、观察者后台调度、消息积压检测、重连间隔取值和就绪等待复核后，复跑新增用例、全量单元测试与契约 ST | 结果与上三行相同，无新增失败 | 无 |
| 2026-12-10 / etcd 网关的行为 | etcd 源码 v3.5.21 与 v3.6.17，从 Go 模块代理取得的源码包 | 阅读 `request_Watch_Watch_0`、`recvLoop`、`progressIfSync` 和官方 Go 客户端的 `IsProgressNotify` | 两版网关的行为一致，实现按此编写 | 属于源码核对，不是运行验证 |
| 2026-12-10 / aiohttp 的双工能力 | aiohttp 3.14.5，回环服务器 | 在请求体保持打开时先后写入两条消息，同时读取响应 | 两条消息都到达服务器，响应可以同时读取 | 探针是一次性的脚本，没有留在仓库里 |

### 可见行为、副作用与证据有效范围

本批没有改变 Gateway 的任何对外行为：订阅组件没有被装配，进程里没有启动它的代码。可以被观察到的是组件本身：启动订阅后它读取快照、建立 Watch，报告状态、代次、已处理的修订号和已失效的账户。

- 模型和用户可见结果：无。
- 真实入口：无。组件的入口是 `RevocationSubscription` 的公开方法，测试直接调用它们。
- 独立副作用：Gateway 对 etcd 只读。测试没有写入任何外部系统。

以上证据对应当前提交。以下情况需要重新验证：换用真实 etcd；更换 aiohttp 或 Python 的小版本；第二批、第三批接入后。

## 验证结论

- 已证明范围：通知格式的校验；Watch 流对订阅确认、变更、进度、取消和压缩的识别，以及无法解析的内容被拒绝；订阅的状态转移、代次、活性检测、暂停和恢复；失效标记的保留和引用；在真实的 HTTP 栈上进度请求与订阅请求位于同一个请求。
- 未覆盖或未通过的承诺：没有在真实 etcd 上运行。设计第 7 章里属于第二批和第三批的场景（V-10、V-11、V-12、V-13、V-14、V-15，以及 V-16 的联调部分）还没有实现，也没有验证。
- 可支持的交付判断：第一批的范围（I-01）已经实现并经过替身验证，可以作为后两批的基础。它不改变现有行为。

### 覆盖与资料同步

- 已盘点：与通知订阅相关的现有代码，包括 `common/etcd/client.py`、registry watcher、config updater、Web 和 TUI 的握手入口。
- 已理解：etcd JSON 网关的 Watch 用法和进度请求的规则，依据是两版源码。
- 已检视：本批新增的四个源文件和四个测试文件。
- 已验证：见“实际执行与证据”。没有在真实 etcd 上验证。
- 已更新的资料：新增 spec `S_02_auth_revocation_subscription`。用户文档没有变化，因为本批没有改变对外行为。
- 明确排除：连接登记、请求派发和写出的检查、存量凭据的校准、认证域配置的装配。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 没有在真实 etcd 上运行 | 开发环境没有 etcd | 与真实 etcd 的差异只能由实际运行发现 | 在有 etcd 的环境执行设计第 7 章的 V-04、V-06、V-08 |
| 第二批：连接登记与吊销屏障 | 尚未实现 | 通知到达后没有连接被关闭，请求也不会被阻断 | 设计 I-02。接入 Web、TUI、Git、代理和 HTTP 流，验证 V-10、V-13、V-16 |
| 第三批：恢复校准与应用装配 | 尚未实现 | 订阅没有启动，闸门没有接到任何入口，暂停后不会关闭连接 | 设计 I-03。确定认证域配置和启用条件，与管理面及客户端联调 V-11、V-12、V-14、V-15 |
| 请求或响应经过会缓存整个请求体的中间件时，Watch 无法工作 | 已知限制 | 这类部署下订阅无法建立，会一直处于暂停 | 部署时确认 Gateway 到 etcd 之间没有这样的中间件 |
