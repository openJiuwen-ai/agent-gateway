---
id: F_20261222_2157_acp-prompt-copies
title: ACP 派发 prompt 时复用已隔离的参数和内容块
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/protocol/acp]
files:
  - agent_gateway/channel_manager/protocol/acp/acp_connect.py
  - tests/unit_tests/channel/test_acp_business_boundaries.py
designs: []
design_note: 仅优化 ACP 桥接器内部的请求组装，不改变协议、身份、会话绑定或消息字段。
---

# ACP 派发 prompt 时复用已隔离的参数和内容块

2026-12-22，Refs #121。`ProtocolRuntime` 的 `AcpGatewayBridge` 接收 `session/prompt` 时，
`extract_prompt_content` 已经独立复制了每个受支持的非文本内容块。绑定成功后仍深拷贝一份完整参数，
在该副本上合并原有附件和提取出的内容块，补全派发字段后直接交给 `Message`。省去再次复制内容块
和带附件的整份参数。派发身份只解析一次。方法路由、授权与绑定过程中原有的隔离措施不变。

## 验证

- Windows，Python 3.14，`python -m pytest --no-cov -q -rs -o log_cli=false`，指定
  `tests/unit_tests/channel/test_acp*.py` 和 `tests/unit_tests/gateway/` 的 `test_app_gateway_acp.py`、
  `test_acp_forward_unknown_methods.py`、`test_message_normalize_boundary.py`。基线 `bf6309cd7` 加扩展断言
  与候选各 214 通过、2 失败。ACP 用例全通过，包括扩展开关两种状态下修改附件、prompt 和嵌套元数据。
  失败均为 Web 的 `test_dispatched_normalization_defers_request_trace_completion` 两个流式参数，
  基线单独复测 `pending_deliveries` 也是 2 而非 1。此前用 `-k` 从整个 channel 目录筛选时，
  基线另有 4 个非 ACP 测试文件因 `dingtalk_stream/stream.py:195` 在 finally 中 return 而收集失败。
- 同进程比较基线与候选 `handle_jsonrpc_request`，使用内存回调和模拟连接，核对派发参数、用户、
  元数据、请求上下文和原始输入。纯文本、2 个和 80 个嵌套图片块分别每批 40、20、3 次；
  后两组另带一个已有附件。每组预热 2 对、交替计时 16 对，按每批平均单次耗时取中位数。

| 业务事件 | 纯文本（微秒，基线 → 候选） | 2 块 | 80 块 |
|---|---:|---:|---:|
| 关闭 | 53.12 → 42.80 | 137.09 → 80.53 | 2377.82 → 1010.85 |
| 开启 | 451.04 → 456.96 | 604.11 → 598.07 | 4303.00 → 2707.85 |

开启业务事件后，小请求无明显收益。计时含桥接器上下文清理，不含网络或 AgentServer，未做真实 IDE 联调。
内容提取的复制策略、派发字段或绑定流程变化后需重验。

## 2026-12-26 主仓复核

基于 `0aca99c8d`，在原有扩展关闭和默认业务路由之外，增加扩展改写会话与返回参数的组合。
分别修改派发后的附件、原 prompt 和嵌套 `_meta`，检查原请求、路由返回值和独立内容块未受影响。
不移除路由输入、扩展输出或派发前的独立副本；只复用提取器已经隔离的内容块和本次派发独占的参数。

- Windows Python 3.14，`PYTHONUTF8=1`，上述 pytest 范围加 `test_protocol_runtime_business_boundaries.py`
  与 `test_protocol_runtime_import_contract.py`。原基线 263 通过、2 失败，候选 267 通过、2 失败；
  均为同一组 Web 流式追踪断言。扩充后的 `test_acp_business_boundaries.py` 在改动前后均 66 通过。
- 重新在同进程交替调用两个版本的 `handle_jsonrpc_request`，内存连接和消息回调，
  复用会话、每次清理请求上下文，核对参数、身份、元数据、上下文和原始请求。沿用上述批量与计时口径，
  以包含 URL、标签列表和嵌套 ID 的图片块测量，单位为微秒。不同负载和机器间的绝对值不可直接比较。

| 业务事件 | 纯文本 | 2 块 | 80 块 |
|---|---:|---:|---:|
| 关闭 | 36.61 → 31.48 | 63.46 → 44.53 | 894.38 → 370.25 |
| 开启 | 191.63 → 181.57 | 267.17 → 226.42 | 1643.73 → 1083.97 |
