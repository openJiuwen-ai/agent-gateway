---
id: D-20261210-0927-gateway-forwarding-perf
title: Gateway 转发性能基线设计
slug: gateway-forwarding-perf
status: in-development
stage: active
approved-date: 2026-12-10
author: Yoggaboomin
author_email: yutao131@huawei.com
reviewers: []
created: 2026-12-10
updated: 2026-12-10
domain: tooling
modules: [channel_manager, message_handler, routing, southbound]
tags: [performance, forwarding, baseline]
scope: 个人版、企业 runtime 和 AgentOS 的 Web 流式转发性能看护（WebSocket 或 HTTP/SSE）
related: []
type: D
files: []
---

# Gateway 转发性能基线设计

## 1. 测量对象

测客户端发起一次流式聊天后，Gateway 多快能把完整请求送到下游、把下游的流式文本送回正确的客户端，以及在延迟和交付达标时每秒能完成多少请求。个人版和本方案选定的 AgentOS 用 WebSocket `/ws` 发 `chat.send`；企业 runtime 用 HTTP `POST /api/v1/chat/completions` 发请求、在同一个响应中读 SSE，Gateway 内部同样映射成 `chat.send`。三个场景共用业务载荷与计量规则，各自保存和比较基线。

测量覆盖真实 Gateway 进程的 Web 入口、包解析与投影、身份和会话绑定、消息排队、南向路由与编解码、回包关联和 WS/SSE 出站发送。连接和连接池在测量前预热；登录、容器创建和模型推理不计。企业 HTTP 每次请求仍须通过 Gateway 内的用户面鉴权和实例准入，计入时延；请求期间实际发生的路由和连接池等待也保留。这些外部依赖使用受控服务。IM、ACP、A2A、AG-UI、文件转发、重连和长时间资源泄漏先不纳入这个基线。

## 2. 当前代码与测点依据

以下链路以 `develop` 的 `0dd120a6a` 为阅读基线。

| 环节 | 已核实的实现 | 对压测的影响 |
| --- | --- | --- |
| WebSocket 接入 | [WebSocket 入口](../../../../../agent_gateway/channel_manager/web/web_channel_app.py#L191) 握手后使用 `StarletteWsAdapter`；[WebChannel](../../../../../agent_gateway/channel_manager/web/web_connect.py#L3149) 解析请求、用显式会话更新连接路由、把连接身份和 `ws_id` 放进消息。 | 个人版和 AgentOS 使用真实 `/ws`；准备阶段建立连接及身份；测量阶段验证请求和响应绑定到正确连接。 |
| 企业 HTTP/SSE 接入 | [企业版路由挂载](../../../../../agent_gateway/channel_manager/web/web_channel_app.py#L173) 包含 [chat/completions](../../../../../agent_gateway/channel_manager/web/web_http_routes.py#L480)；[`_stream`](../../../../../agent_gateway/channel_manager/web/web_http_routes.py#L982) 先做用户面门禁，再通过 HTTP 分发将 `chat.send` 注入 Gateway，并输出请求级 SSE。 | 施压器直接调用 Gateway 的 `/api/v1/chat/completions`，发送 `Accept: text/event-stream`、测试会话凭据和所需身份。每次 POST 的解析、门禁与出站均计时。 |
| 入站与本地 ACK | [Web 分发](../../../../../agent_gateway/channel_manager/web/invoke.py#L136) 调用已装配的入站回调；[Web 装配](../../../../../agent_gateway/application/web.py#L163) 接入 `MessagePreprocessor`；[预处理](../../../../../agent_gateway/application/inbound.py#L270) 将消息投给 MessageHandler。[`chat.send` handler](../../../../../agent_gateway/channel_manager/web/app_web_handlers.py#L4199) 本地应答 `accepted: true`。 | ACK 可作诊断，不能用来计成功吞吐或推断下游已收到请求。 |
| 南向 | [MessageHandler 转发循环](../../../../../agent_gateway/message_handler/message_handler.py#L5955) 消费用户消息，其[流式消费](../../../../../agent_gateway/message_handler/message_handler.py#L6621) 迭代 `agent_client.send_request_stream`。真正的请求和响应旅程随装配的客户端变化。 | 在下游协议 Mock 收到完整请求时做入站测点。只替换外部依赖，保留真实南向客户端。 |
| 返回客户端 | [流式分片发布](../../../../../agent_gateway/message_handler/message_handler.py#L5050) 将可投递的 E2A 分片转为消息；[ChannelManager](../../../../../agent_gateway/channel_manager/channel_manager.py#L978) 消费并投递；[Web 出站](../../../../../agent_gateway/channel_manager/web/web_connect.py#L626) 分流，WS 由 [writer](../../../../../agent_gateway/routing/base_ws_channel.py#L444) 写出，HTTP 进入 [请求级 SSE 队列](../../../../../agent_gateway/channel_manager/web/outbound.py#L339)，不走 WS writer。 | 内容分片以客户端实际收到的文本计数，不以 WS 帧数或 SSE 事件数代替。Gateway 可能合并文本、过滤 keepalive 或补发 `processing=false`。 |

另核对了本地 JiuwenSwarm `7908d2234`：前端 `utils/env.ts::getWebTransport` 在没有显式覆盖时为企业选 `http`、为个人版选 `websocket`；`services/webHttpClient.ts` 将 `chat.send` 映射为 SSE `POST /chat/completions`。企业同源部署通常经 user-backend 用 `/gateway-api/v1/chat/completions`，`enterprise_backend.py::gateway_proxy` 将前缀改写为 `/api` 后转发。为只测 Gateway，本基线从 Gateway 的 `/api/v1/chat/completions` 开始，不把 user-backend 或 Nginx 纳入计时。企业也支持 `/ws`，但它不是此企业 Web 主路径的替代测试；如有显式启用 WS 的部署，另建基线。

三套南向必须能在准备阶段证明装配正确，否则结束该次运行：

| 场景 | 测量阶段必须跑到的生产代码 | 测试夹具 |
| --- | --- | --- |
| `personal` | [静态 WebSocket 南向客户端](../../../../../agent_gateway/southbound/orchestration/static/client.py)，复用固定的下游连接并按请求关联流。 | 回环 WS Mock 发送就绪帧，接收 E2A 请求并交错推送多个流。复用当前示例的编解码；示例逐请求处理和打印的循环不能原样用于压测。 |
| `enterprise` | `JIUWENSWARM_EDITION=enterprise` + `GATEWAY_AGENT_CLIENT_MODE=runtime`。[DelegatedAgentClient](../../../../../agent_gateway/southbound/orchestration/delegated/client.py) 执行请求鉴权、目标解析和租约维护；[HTTP/SSE 南向](../../../../../agent_gateway/southbound/data/http_sse.py) 真实组包与读流。 | 使用已准入用户、受控身份和准入数据以及确定性的 Runtime 控制面响应；目标 Pod 由回环 HTTP/SSE Mock 代替。平台认证、Manager 数据和控制面替身的布置以真实装配要求为准。 |
| `agentos` | `JIUWENSWARM_RUNTIME_PROFILE=agentos`，`gateway.agent_client.type=agentos_router`。 [ManagedAgentClient](../../../../../agent_gateway/southbound/orchestration/managed/client.py) 按请求选择并获取已就绪 runtime、查找 WS 客户端、转发并释放引用。 | 控制面提供预置的 Ready runtime 和稳定归属，至少两个可独立验证的 WS 目标。跑多个用户，记录每次请求实际到达的目标；目标与用户映射不符则失败。 |

企业 runtime 是本设计选中的企业基线；若以后需要企业 WebSocket 南向，另建 profile，不能拿企业 edition 下回退到固定 WS 的结果替代 runtime。AgentOS 多用户基线也不能通过把默认 WS 替身直连给 Gateway 得到。

## 3. 计量与成功条件

### 3.1 外部测量点

定量看护在同一台 runner 上的独立进程中运行 Gateway、施压器和下游 Mock。使用回环连接及同一宿主的单调时钟；准备阶段验证时钟域和采集粒度。加载远程目标时只给出同进程能可靠计时的区间，不产生跨主机相减的转发指标。时标写入侧录缓冲，测量窗口内不逐条打印，也不增加协议里的时间戳字段。用可关联的请求、会话与测试序号在收尾时合并两端记录；无法建立一对一关系的样本明确报错。

```mermaid
sequenceDiagram
    participant L as 施压器
    participant G as 真实 Gateway
    participant A as 协议下游 Mock
    L->>G: T0 发起聊天（WS 帧或 HTTP POST）
    G-->>L: TA 本地 accepted（若收到，仅诊断）
    G->>A: T1 Mock 收到完整请求
    Note over A: 固定回包节奏
    A-->>G: T2[i] Mock 提交第 i 段文本给传输层
    G-->>L: T3[i] 客户端收到第 i 段完整文本
    A-->>G: T4 Mock 提交协议终态
    G-->>L: T5 客户端确认完整交付与成功终态
```

| 指标 | 计算和解释 |
| --- | --- |
| 请求转发时延 | `T1 − T0`。覆盖客户端发送、Gateway 入站与南向调度、Mock 收到完整请求前的固定传输开销。若企业每请求要向控制面查询，等待会体现在这里。 |
| 下游文本回转时延 | `T3[i] − T2[i]`。`T2[i]` 在编码后交给发送接口前记录，计入传输和写入背压；`T3[i]` 在客户端完成这一内容段的接收时记录。首段回转为主指标，所有分片的回转做补充，并给出每请求最慢分片的分布。 |
| 首段文本时延 | `T3[1] − T0`。报告原始值和 `T3[1] − T0 − (T2[1] − T1)` 的去 Mock 等待值。先逐请求算差再聚合；固定的 loopback、端点协议栈和编码开销仍保留。 |
| 流式完成时延 | `T5 − T0`。对相同固定回包节奏作同场景比较。单独记录 Mock 首包等待、下游总生产耗时及终态相关时点辅助解释。不把 `T5 − T4` 固定解释为终态回转时延：各协议终止哨兵和客户端完成事件未必一一对应；也不减去整段生产耗时，收发、生成节奏和背压可能重叠。 |
| 成功吞吐与有效带宽 | 主指标：稳定窗口中确认的成功终态数 / 窗口秒数，预热与收尾都不进分子；完整样本还按发送窗口归属，包含收尾阶段收到的同批终态，用来算成功率及延迟，另报拖尾与积压。辅助指标：新到请求数、Mock 收到请求数、客户端确认的逻辑文本段数和有效文本 bytes，均报告每秒值。时间窗口、单位与采样口径写入结果。 |
| 延迟分位数和资源 | 各延迟指标报告 P50/P95/P99 和样本数。建议首版 P95 至少有 1,000 个成功请求样本才参与判定，P99 只观察，积累足够尾部样本并实测稳定性后再设门槛。资源记录 Gateway CPU、RSS、CPU 秒/千成功请求。施压器和 Mock 资源、调度落后也记录，用于识别工具自身饱和。 |

这些外部指标描述 Gateway 加邻接传输边界的可见转发成本。第一版不在生产路径新埋点。出现回退时可在另一次诊断运行中启用已有 [Gateway Trace](../../../../../agent_gateway/telemetry.py#L180)，看 Gateway 入站及客户端发送队列、等待写出等阶段；诊断采样运行和无采样的正式基线分开。

### 3.2 判成功与失败

- 每条北向请求有唯一请求标识。两种北向都保持每个会话最多一条在途请求；普通 `chat.send` 在同一 session 重叠时有取消旧流的行为。WS 场景用连接绑定的会话，HTTP 场景用独立测试会话池与请求级 SSE 出站。显式记录连接池或连接规模、会话数和用户数。
- Mock 发带确定性内容标记、有顺序的文本段，并按各南向协议发正常完成信息。段标记用于在文本合并后仍可验证完整性；不能要求 `1` 个下游分片恰好对应 `1` 个前端帧。每次请求只允许一次下游请求接收，协议终态和客户端帧依据实际线级契约通过预检校准。
- 成功要求：唯一且已到应到的 Mock 目标、完整且按序的文本段、正确 WS 连接或请求级 SSE 上可识别的成功终态、无错误。确认 `T5` 取最后必需信号到达的时刻。企业 SSE 同时要求成功状态码和 `text/event-stream`；[`chat.final` 只结束回复段](../../../../../agent_gateway/channel_manager/web/outbound.py#L98)，正常结束依据当前请求的非 idle `chat.processing_status`（`is_processing=false`，`request_id` 若有则必须匹配）。不能只看 HTTP 200、ACK、`chat.final`、`processing=false` 或 EOF。
- 分开记 `busy`/拒绝、Gateway 断连、Mock/协议错误、请求超时、内容丢失/重复/乱序、跨连接/跨用户投递、工具漏发。跨用户/跨连接和已成功请求的内容不一致为硬失败；其他业务失败与超时作为 Gateway 结果，压测工具无法提供规定负载时把该轮标为无效。不得通过自动重试隐藏失败。超时不进成功分位数，但必须进失败率，且总数能与计划发送量对账。

## 4. 压测用例与初始参数

使用普通 `chat.send`，无附件和工具调用。建议首版默认固定约 1 KiB 的请求应用载荷、8 段各 256 B 的 ASCII 业务文本；容量比较统一序列化、压缩和日志配置，实际编码后的字节另行记录。数字是起跑参数，不是实测结果或对外 SLO。两类流形状各自独立建基线：零人为等待的突发流用于施压，两端即刻收发；固定 2 ms 段间隔的交错流用于日常看护。Mock 采用有上限的任务和可观测的发送队列，避免自身串行把结果封顶。默认先跑轻型 payload，不把大包和混合业务流量纳入首版。

| 用例 | 做法 | 输出 |
| --- | --- | --- |
| `quick` | 三场景各跑低负载探针。先单连接单流，再至少两条重叠的流；企业和 AgentOS 使用两个不同身份，AgentOS 还要命中不同目标。用固定标记和受控延迟校对时点与归属。 | 证明线协议、真实装配、时点和完成判定可用。无计时门槛。 |
| `baseline` | 预热所有连接、授权、目标和 SSE 连接池。固定到达率，按单调计划发起；没有可用连接时分别记录施压器跟不上和 Gateway 完成滞后占满连接池，避免静默降速。建议每档预热约 15 秒，测量至少 60 秒并满足样本量，再到预定截止时间收尾。 | 记录固定负载下请求转发 P95、首段回转 P95、首段文本 P95、完成 P95、成功吞吐和失败率。 |
| `capacity` | 同一流形状下逐档增加计划到达率，固定连接和用户配额。以有效的阶梯点判断；跑阶值、测量时长、P95 目标和错误预算随 profile 记录。 | 报告满足 P95、失败率、成功率与积压不增长条件的最高有效到达率和实际成功 req/s；若最高档仍未饱和，报告可证实下界。 |

建议先跑 `quick`，再根据阶梯结果给每场景选一档约为稳定容量 60%–70% 的日常负载。负载率一经入基线即固定，容量变化不自动改档。连接数不足会把运行限制在客户端并发上限，应通过校准区分：如果 Gateway 请求完成延迟已回退，以不能稳定消化负载记录结果；如果施压器事件循环在空载对照中也跟不上，则归为工具问题。CPU、RSS 和吞吐曲线可以用于容量诊断；初期只对可信的主指标设门槛。

### 4.1 控制并发、连接数与发起速率

并发指客户端已发出、尚未确认成功终态或失败的聊天请求数；仅收到 ACK 或响应头时不释放槽位。WS 场景的 `--connections` 是预建连接数，每条连接对应一个独立会话。企业场景用 `--http-max-connections` 固定客户端 HTTP/1.1 池上限，复用已预热的连接，每个在途 HTTP 请求持有一条连接；测试会话池独立于连接池。企业和 AgentOS 可独立设置 `--users`。比较基线时记录并固定协议、连接池、会话和用户配置。

| 负载模式 | 参数 | 行为与用途 |
| --- | --- | --- |
| 固定并发 `closed` | `--concurrency N` | 持续补位，目标是同时有 N 条在途请求。每条到达终态或失败后才补下一条。可分别跑 1、8、32、64 并发，观察吞吐与时延怎样变化。吞吐是结果；Gateway 变慢时，实际发起速率也会下降。 |
| 固定到达率 `open`（默认） | `--rate R --max-in-flight N` | 每秒计划发 R 个请求，N 是在途上限。达到上限时记录 `in_flight_limit` 并跳过该次计划发起，后续仍按原节奏；单独记录施压器调度迟到。用于日常回归和请求速率阶梯升压。 |

两种模式可用的独立会话数和 WS 连接数（或 HTTP/1.1 池上限）都必须不少于配置的在途目标或上限。`--concurrency` 与 `--rate`、`--max-in-flight` 不混用。某会话超时后不能立即在旧会话补位，避免误触发取消或和晚到事件混淆；需要隔离旧流并使用空闲会话。两种模式都报告实测在途数的时间加权均值、峰值及上限命中次数；在途数描述客户端观察到的请求，超时不证明下游已停止。

## 5. 命令接口、输出与回归

首版采用仓库内独立入口 `scripts/perf.py`，复用现有 Python/WS/HTTP 依赖；命令子进程准备隔离工作目录和测试端口，退出时只清理本次启动的进程。稳定后再考虑注册 `gateway-perf` 控制台命令，生产启动命令无需变化。

```bash
uv run python scripts/perf.py run --scenario personal --profile quick
uv run python scripts/perf.py run --scenario personal --profile baseline --load-model closed --concurrency 32 --connections 64
uv run python scripts/perf.py run --scenario enterprise --profile baseline --rate 100 --max-in-flight 64 --http-max-connections 64 --users 8 --output candidate.json
uv run python scripts/perf.py run --scenario agentos --profile capacity --rates 20 40 80 --max-p95-ms 200 --output capacity.json
uv run python scripts/perf.py compare baseline.json candidate.json
```

机器可读 JSON 保存 `schema_version`、Git commit 和 dirty 状态、场景及实际南向、测量边界、协议/Mock/profile 版本、压缩/TLS/trace 和日志配置、测量与预热窗口、时钟域、主机/资源配额、连接和用户数量、下游目标数、负载模式、目标并发或在途上限、实测在途数、计划/实际到达率、请求/分片/错误计数、分位数与样本数，以及运行有效性。认证数据只记录是否启用及夹具配置摘要，不保存 token 或请求明文。用原始计数和按指标的直方图或等效摘要支持对账；不要平均多个 P95 来假装是合并后的全局 P95。

`compare` 按场景、实际北向及南向、profile/Mock 版本、负载、主要配置和 runner 规格判断可比性。结果 JSON 必须记录实际北向协议和入口。报告成功 req/s 的下降百分比、P95 的绝对及相对增长、失败率的百分点变化，并列出不具统计意义或无效的比较。不自动用候选覆盖已批准基准。建议先在固定 runner 对同一基准提交做至少 5 轮配对或重复运行、测清波动；开始时只记录趋势。后续设置「绝对增量与相对增幅同时越界」的时延门槛，以及成功吞吐下限和失败率预算。告警在同资源条件下交替复跑基准与候选，持续越界再判回归。基准尚未建立前不给固定毫秒数或 req/s 承诺。

建议退出语义：`0` 运行有效且通过启用的门槛，`1` 有效运行中的交付错误或确认回归，`2` 配置或运行无效、结果不可比较。未启用门槛时保持正确性检查，普通指标只列差值；各场景分开维护基线。

## 6. 备选与边界

| 方案 | 取舍 |
| --- | --- |
| 只从客户端收 ACK 或测 echo | 简单，但 ACK 可能在南向到达之前产生，也绕过流式、关联和出站拥塞；只保留为诊断。 |
| 用真实模型和真实调度做基线 | 更贴近用户体验，但把推理、冷启动、外部网络和调度抖动带进首片和吞吐，难归因给 Gateway；留作独立端到端观测。 |
| 直接压 Python 转发函数 | 可在发现热点后做小范围微基准，却绕开真实入口、后台队列、连接池和 writer；不用于场景基线。 |
| 真实 Gateway + 受控下游和控制面 | 选用。能保留生产转发和路由逻辑；代价是要维护三种夹具与线协议一致，固定的外部替身不代表生产网络、数据库或集群规模。 |

## 7. 实施交接与验证计划

1. 先做个人版闭环：`quick` 验证交错流和终态；给 Mock 注入一段只影响首包的固定等待，验证原始首段时延上升、去等待首段时延及入站转发不随它等量上升；再做 `baseline`、报告和 `compare`。单独直压 Mock 检查计划负载下的处理余量，记录与 Gateway 同机时资源争用。
2. 接企业 runtime：用真实 Gateway 验证北向 `POST /api/v1/chat/completions` 的鉴权和请求级 SSE，也验证南向真实 HTTP/SSE transport；确认两条重叠的 HTTP 流内容不串，`chat.final` 后仍等待正确终态，且通知或失败帧不能判成功。固定身份和准入夹具，核实 Manager 数据、会话路由、目标租约、TLS 和 SSE 协议在独立进程下的最小布置。Mock 模式下的绝对值只对应这一配置。
3. 接 AgentOS 热路由：预置 Ready 目标并校对用户→目标关系，所有测量请求保留真实路由路径。测量中出现动态创建、迁移或额外初始化时，记为 profile 失配或报告单独异常，不能把冷路径混进热基线。
4. 验证工具自己的误差与判定：合并两个文本帧仍算两段；丢段、重复、乱序、串连接、只有 ACK/无终态均不能计成功；有意延迟 writer 或 Mock 时，能在对应区间看到变化；改变场景、负载或 Mock 版本的 JSON 比较应被拒绝。

可复用线协议证据：[本地 WS Mock](../../../../../examples/mock-agent-server/mock_agent_server.py#L16)、[流生产与出站 writer 测试](../../../../../tests/integration/gateway/test_gateway_message_trace.py#L303)、[南向 transport 测试](../../../../../tests/unit_tests/gateway/test_southbound_transport.py#L61)。现有测试用于核对协议与路由语义，不作为吞吐基准。

开发前待实测两件事：三场景真实进程启动所需的最小夹具组合，以及跑在固定 runner 时 Mock 和施压器的性能上限。找到测试设施后再定阶段到达率、统计所需样本数和告警门槛。不改变公共 Web/E2A 契约。

## 8. 评审记录

- 2026-12-10：依据 `488c7030b` 的转发链路形成草案，企业采用 runtime 南向；待确认日常基线的固定负载档位。
- 2026-12-10：根据北向协议检视，核对企业 Web 前端默认选择 HTTP，并将企业基线改为北向 HTTP/SSE、南向 runtime HTTP/SSE。同步调整企业鉴权计时、SSE 终态和客户端连接池口径。设计仍为草案。
- 2026-12-10：用户审查压测架构和方法后确认开始实施。
