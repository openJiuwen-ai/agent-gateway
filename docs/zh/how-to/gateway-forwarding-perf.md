# 运行 Gateway 转发压测

`scripts/perf.py` 使用独立的施压器、真实 Gateway 和下游 Mock 进程。只监听本机回环地址，使用临时工作区和测试数据，退出时清理。本工具不调用模型、不连接部署环境，也不修改 Gateway 的生产启动配置。先在仓库目录运行 `uv sync --locked`。

| 场景 | 北向 | 南向及边界 |
| --- | --- | --- |
| `personal` | `/ws` WebSocket | 固定目标 WebSocket |
| `enterprise` | `POST /api/v1/chat/completions`，原响应读取 SSE | 真实 Runtime 路由和 HTTP/SSE；保留 Gateway 的身份验证、实例准入、Agent 准入。使用本机身份/Runtime 替身与 SQLite，不经过 Nginx 或 user-backend。 |
| `agentos` | `/ws` WebSocket | 真实 ADX 托管路由；预置并预热至少两个用户的不同 WS 目标。测量中重连目标或触发新建环境不会计作有效热基线。 |

## 先验链路，再选负载

```bash
uv run --locked python scripts/perf.py run --scenario personal --profile quick
uv run --locked python scripts/perf.py run --scenario enterprise --profile quick
uv run --locked python scripts/perf.py run --scenario agentos --profile quick
```

`quick` 先发单流，再验证重叠流、目标、分片和成功终态。企业的 `chat.final` 不是成功终态；工具还等待本请求的非 idle `chat.processing_status`（`is_processing=false`），并确认 SSE 正常结束。

```bash
# 固定到达率（默认模式），HTTP 连接池与会话池独立设置
uv run --locked python scripts/perf.py run --scenario enterprise --profile baseline --rate 30 --max-in-flight 8 --http-max-connections 8 --sessions 16 --users 2 --output baseline.json
# 固定并发；16 条连接中最多 8 条请求同时在途
uv run --locked python scripts/perf.py run --scenario personal --profile baseline --concurrency 8 --connections 16 --output closed.json
# 阶梯升压；此处数值仅示例，不是产品 SLO
uv run --locked python scripts/perf.py run --scenario agentos --profile capacity --rates 20 40 80 --max-in-flight 16 --max-p95-ms 200 --output capacity.json
uv run --locked python scripts/perf.py compare baseline.json candidate.json
```

- 开环不会补发因并发上限跳过的到达。`load` 分开记录 `in_flight_limit`、`injector_lag` 与 `no_session`；调度迟到超过计划量的 1% 时本轮无效。闭环维持目标并发，失败会话隔离后只用剩余会话补位。
- `baseline` 和每个 `capacity` 档默认预热 15 秒、测量 60 秒。容量档要求显式完成时延 P95 上限，默认零失败、至少 1,000 个成功样本，并检查拖尾和积压。最高档仍通过时只报告已知下界。
- 默认请求文本为 1 KiB，回包为 8 段 × 256 B。`--interval-ms 0` 改为突发回包；`--first-delay-ms` 校验去 Mock 等待时延。载荷、节奏、连接数、负载和场景不同的结果不能直接比较。

## 读指标与建立正式基线

- `completed_req_s` 是在测量窗口发出且完成真实终态的成功请求速率，不包含预热与收尾。`drained` 是测量窗口发出、收尾才完成的成功请求。有效文本带宽按应用字节数，不是网卡字节数。
- `latency_ms` 分别报告入站请求转发 `forward`、首段回转 `first_return`、首段文本 `first_text`、扣除 Mock 首段等待 `first_text_net` 和流式完成 `completion` 的 P50/P95/P99。这些时延包含本机邻接传输开销，不等同于 Gateway 函数耗时。
- `resources` 给出测量窗口内的 CPU 秒数和窗口末尾 RSS。比较只接受有效、配置一致且两侧工作区都干净的 `baseline` 报告，配置不一致时列出差异键，基线吞吐不是正有限数判为不可比；`dirty_worktree` 统计已跟踪文件的改动和未跟踪的 `.py` 文件，报告等未跟踪产物不算。分位门槛至少需要双方各有 1,000 个成功样本。无门槛时只列变化；可选 `--throughput-drop-pct`、`--latency-growth-pct`、`--latency-growth-ms` 和 `--max-failure-ratio` 启用判定。
- 退出码：`0` 通过，`1` 有效运行未达到门槛，`2` 无效或不可比。正式看护应在固定、独占 runner 上先校验施压器和 Mock 的余量，再逐场景重复多轮；本机短跑不是容量承诺。
