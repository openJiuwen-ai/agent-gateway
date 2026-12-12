---
id: F_20261210_1117_gateway_forwarding_perf
title: Gateway 转发压测工具实施记录
type: F
author: Yoggaboomin
author_email: yutao131@huawei.com
modules: [scripts/gateway_perf]
files:
  - scripts/perf.py
  - scripts/gateway_perf/cli.py
  - scripts/gateway_perf/local.py
  - scripts/gateway_perf/measure.py
  - scripts/gateway_perf/mock.py
  - scripts/gateway_perf/runner.py
  - scripts/gateway_perf/wire.py
  - tests/unit_tests/gateway_perf/test_gateway_perf.py
  - tests/integration/gateway/test_gateway_perf.py
designs: [D-20261210-0927-gateway-forwarding-perf]
---

# Gateway 转发压测工具实施记录

- 设计：[D-20261210-0927-gateway-forwarding-perf](../designs/active/D-20261210-0927-gateway-forwarding-perf/design.md)。
- 使用入口：[运行 Gateway 转发压测](../../../docs/zh/how-to/gateway-forwarding-perf.md)。未修改生产启动、Web 和 E2A 契约，无新增依赖。

## 实施决策

- 本机回环上的独立施压器、真实 Gateway 与独立 Mock 共享单调时钟。通过请求标记关联两个观测面；只按校验后交付计成功。窗口外确认的成功归入原发送批次但不算窗口吞吐。
- 企业用真实 Runtime 路由、AgentServer HTTP/SSE transport 和 Gateway 用户面鉴权。SQLite 按生产表定义准备集群身份和 Agent 授权，另外提供 Manager 实例授权与本地身份中心。Pod 的推送流先发 `gateway.push_ready`，聊天流含非终态 `chat.final` 及真正终态。Pod 独立回记用户和会话。
- AgentOS 使用真实 ADX 托管路由，Mock 只提供已运行的 ADX 环境和各用户独立的 WS 地址；预检检查目标归属，窗口内重连或试图创建环境不计作有效热基线。
- 容量用固定窗口内的失败比例、完成 P95、最少样本数、收尾和边界在途增长判定。边界在途数只是积压的近似，不观察 Gateway 内部队列。CPU 用窗口前后进程读数，RSS 记窗口末尾；有效带宽按文本字节而不是线速。

## 验证证据（2026-12-10）

环境：`develop` `488c7030b` 加本次工作区改动，macOS arm64，仓库锁定依赖。以下均为本机验证参数，不是生产 SLO。

| 验证 | 方法 | 实测 |
| --- | --- | --- |
| 定向测试 | 新工具 UT、三个独立进程集成用例及现有 `test_southbound_transport.py` | 26 通过 |
| 三场景开环 | 每场景 `--profile baseline --rate 30 --max-in-flight 8 --warmup 1 --seconds 3` | 分别 90/90 成功；企业最后一条在收尾完成，因此其窗口吞吐为 89/3 req/s |
| 固定并发 | 个人版 `--concurrency 4 --connections 8 --warmup 1 --seconds 2` | 窗口峰值 4，平均约 3.99，无交付错误 |
| 阶梯过载 | AgentOS `--rates 10 70 --max-in-flight 2 --max-p95-ms 500 --min-successes 20 --first-delay-ms 40 --warmup 1 --seconds 3` | 10 req/s 档通过，70 req/s 档有 131 次上限丢发、零施压器漏发，未计作可持续容量 |
| 计时边界 | 个人版分别注入 0 / 40 ms Mock 首段等待 | 原始首段 P50 增约 42.3 ms，去等待首段增约 1.1 ms，入站转发增约 0.9 ms |
| 基准对比 | 同配置比较、个人与企业交叉比较 | 同配置出差值；跨场景退出码 2 |

### 五轮重复运行

在同一台 macOS arm64 主机上串行运行个人版、企业版和 AgentOS，各 5 轮；每轮预热 5 秒、测量 35 秒、固定 30 req/s、在途上限 8。15 次运行全部有效，累计 15,750/15,750 成功，`injector_lag`、`in_flight_limit`、`no_session` 均为 0。

| 场景 | 成功吞吐（各轮范围） | 请求转发 P95（各轮范围） | 首段回转 P95（各轮范围） | 完成 P95（各轮范围） |
| --- | ---: | ---: | ---: | ---: |
| 个人版 | 30.00 req/s（30.00–30.00） | 4.79–6.20 ms | 1.14–1.27 ms | 23.05–26.93 ms |
| 企业 HTTP/SSE | 30.00 req/s（30.00–30.00） | 9.87–11.34 ms | 1.24–1.40 ms | 29.86–31.59 ms |
| AgentOS | 30.00 req/s（30.00–30.00） | 5.33–6.02 ms | 1.16–1.29 ms | 23.60–24.75 ms |

完成 P99 在本机短跑中出现较大波动，暂不据此设置硬门槛。原始报告保留在验证机，未纳入版本库。

### 对齐上游后的复验

基于 `origin/develop` `0dd120a6a` 重跑定向验证：26 项通过，包括三场景真实 Gateway 冒烟。完整单元测试为 7667 通过、17 跳过、3 失败；两个 AgentOS 用例仍引用迁移前的 `managed_router` 模块，另一个钉钉用例在 SDK 启动失败后读到 `RUNNING` 而非 `FAILED`。这三项在干净的同基线工作树复现，本 PR 不修改它们。

## 遗留与边界

未在独占 runner 重复运行，也未单独直压 Mock 来确定最大处理余量。高档若施压器迟到超过计划量的 1%，结果明确无效；低于该阈值不证明 Mock 尚未饱和。正式看护前先做余量校准和重复采样，独立定三场景的日常率和告警门槛。未执行全量集成测试、生产依赖集成或冷路径容量测试。

## 检视后修订（2026-12-10）

rebase 到 `origin/develop` `61b756017` 后按检视意见修订。索引冲突不手工合并，重跑 `sync_documents.py` 重新生成。

- 畸形响应只记一条失败样本，不再中断整轮：非 200 错误体、SSE `data` 载荷、WS 帧或事件载荷不是对象时归类 `protocol_error`；429 直接判 `busy`，不再解析错误体。事件载荷为 `[]`、`""`、`0`、`false`、`null`，响应无法按 `Content-Encoding` 解码，或 JSON 嵌套过深时同样归类 `protocol_error`。
- `compare` 要求两侧 `dirty_worktree` 为 `false`，输出并列两侧 `revision`；配置不一致时列出差异键，含只有一侧声明的键；基线 `completed_req_s` 不是正有限数判不可比。`dirty_worktree` 统计已跟踪文件的改动和未跟踪的 `.py` 文件，写在仓库内的报告文件不算。
- `missing_downstream` 与 `incomplete_downstream` 计入 `integrity_errors`，触发 `stream_integrity` 门。
- 夹具子进程放进独立进程组，收尾对整个进程组发 SIGTERM，直接子进程退出后仍对残留成员补 SIGKILL；非 POSIX 平台回退到 terminate/kill。集成用例超时先杀整棵进程树再失败。perf.py 自身被 SIGKILL 时仍会留下临时目录。
- 端口在探测与绑定之间被抢占时重试，最多 3 次。Mock 和 Gateway 的监听套接字已带 `SO_REUSEADDR`，在探测套接字上设置它不起作用。
- Mock 记录改写独立 `records.jsonl`，stdout 只留日志。
- Mock 聊天端点改用 `.get()` 读取 `x-request-id` 请求头与请求体 `session_id`，任一缺失返回 400 JSON 错误体，不再抛 `KeyError` 变成 500 并向 `mock.err` 打完整 traceback。
- `fixture_sha256` 覆盖入口 `scripts/perf.py`；`offered_req_s` 更名 `injected_req_s`。
- 单测迁到 `tests/unit_tests/gateway_perf/`，并补 `wire`、完整性、比较与端口重试用例。

本机复验（worktree `.venv`，Python 3.12.14，macOS arm64）：新工具 UT 52 项、三场景真实进程冒烟 3 项通过；`git merge-tree origin/develop HEAD` 无冲突。
