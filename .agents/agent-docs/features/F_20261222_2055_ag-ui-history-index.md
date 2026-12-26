---
id: F_20261222_2055_ag-ui-history-index
title: AG-UI 续聊按角色和标识核对宿主历史
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/protocol/ag_ui]
files:
  - agent_gateway/channel_manager/protocol/ag_ui/http.py
  - tests/unit_tests/gateway/test_ag_ui.py
designs: []
design_note: 单模块内调整历史匹配算法，沿用现有 HTTP 错误、消息引用和会话存储约定。
---

# AG-UI 续聊按角色和标识核对宿主历史

2026-12-22，Refs #121。本次单独记录续聊时的宿主校验，不改变[入口挂载](F_20261207_1141_ag_ui_default_access.md)、
[HTTP 入口规约](../specs/ag_ui/S_01_http_ingress.md) 和 [AG-UI 接入指南](../../../docs/zh/AG-UI.md) 中的客户端历史顺序要求。

## 决策

`POST /api/ag-ui/run` 取完宿主历史后，原先为每条非本地消息重新扫描记录。现在按角色和标识建立请求内索引，
再按已保存的消息顺序检查存在性。用户和助手可能共享执行 ID，不能只按 ID 匹配；助手仍只认 `chat.final`、
`chat.tool_call`、`chat.client_tool_request`，工具只认非空值（非 `None`）的 `tool_call_id`。

字符串标识下，M 条引用与 N 条宿主记录的平均核对成本由 O(M×N) 降为 O(M+N)，代价是 O(N) 临时空间。
不跨请求缓存，以便发现宿主侧的删除。非字符串 JSON 标识单独按值匹配，避免列表、对象导致哈希异常；
此兼容路径仍可能线性查找每个标识。保留宿主没有任何字典记录时直接判定不匹配的行为。

## 验证

- Windows、Python 3.14.0，使用与基线 `f9bc4f63f` 相同 `uv.lock` 的虚拟环境。
  `python -m pytest --no-cov -q -o log_cli=false tests/unit_tests/channel/test_web_channel_dual_protocol.py tests/unit_tests/gateway/test_web_http_edition_mount.py tests/unit_tests/gateway/test_ag_ui.py tests/unit_tests/gateway/test_ag_ui_normalize_boundary.py tests/unit_tests/gateway/test_ag_ui_store.py`：
  基线 179 项、候选 181 项通过。新增用例经 HTTP 和 SQLite 核实错误助手事件、重复用户记录不满足历史，
  HTTP 409 后不派发、不推进历史并释放线程，补齐有效记录后可继续。覆盖字符串和模拟列表 ID。
- 本地对照基线与候选的 `_verify_history`：19,024 组单条组合及 10,000 组混合样本（随机种子 121）中，
  正常返回、异常类型、错误码、状态和消息均一致。样本含本地消息、缺字段、未识别角色和不可哈希值。
- 同进程 HTTPX ASGITransport 交替请求两版，模拟宿主和内存存储，每轮一条用户及一条助手消息，宿主记录逆序。
  各预热 2 对，计时 9 对，SSE 字节与每次存储写入相同。5 / 100 / 500 轮的请求中位耗时分别为
  1.04 → 1.03、5.99 → 3.62、59.35 → 16.31 ms；500 轮单独校验为 45.48 → 0.33 ms。
  不含真实 AgentServer、网络和 SQLite 开销。历史字段或筛选规则变化后需重新对照。

## 2026-12-26：共享线程存储接入后的复验

在 `0aca99c8d` 上核对了[共享线程存储](F_20261218_1455_ag-ui-shared-thread-store.md)接入后的路径。
入口在绑定完成后，仍只核对当前占用快照和所选会话的宿主历史，不改变分页、身份解析或执行权。
校验失败走原有清理分支；新增 HTTP 用例回读 SQLite，确认未派发、快照不变、占用解除，
原 `runId` 仍拒绝重复提交，补齐有效的助手事件并换用新 `runId` 后续聊成功。

- Windows、Python 3.14.0，`uv sync --frozen --extra test --extra enterprise`。
  `python -m pytest --no-cov -q -o log_cli=false tests/unit_tests/gateway/test_ag_ui*.py tests/unit_tests/channel/test_web_channel_dual_protocol.py tests/unit_tests/gateway/test_web_http_edition_mount.py tests/integration/gateway/test_ag_ui_shared_store.py`：
  基线首次运行在第三方 `pysbd` 首次导入时触发转义告警，单独导入该包后，基线 324 项、候选 327 项通过。
  新增的字符串、列表、对象三组用例在改动前后均通过。两版各跳过 28 项，未配置 MariaDB 和 PostgreSQL 测试库。
- 按上文相同样本复验，29,024 组结果一致。模拟存储改用异步 `Claim` 接口，仍逐次对比 SSE 字节及快照与释放标记。
  5 / 100 / 500 轮请求中位耗时分别为 1.02 → 1.00、4.66 → 2.88、52.33 → 10.67 ms；
  500 轮单独校验为 42.04 → 0.28 ms。本地数据不代表真实 AgentServer 或跨副本端到端耗时。
