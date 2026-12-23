---
id: F_20261223_0007_web-http-outbound-release
title: Web HTTP 处理函数共用请求 Outbound 释放
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/outbound.py
  - agent_gateway/channel_manager/web/web_http_routes.py
  - agent_gateway/channel_manager/web/http_routes/workspace.py
  - tests/unit_tests/test_web_http.py
  - tests/unit_tests/enterprise/workspace/test_workspace_web_handlers.py
designs: []
design_note: 重复的 finally 释放块收敛为共享助手，响应、释放序列与日志逐项不变、无公开契约变化，按 jw-coding-flow 评估无需独立设计。
---

# Web HTTP 处理函数共用请求 Outbound 释放

2026-12-23，Refs #121。Web HTTP 入口有 4 处相同的释放逻辑：`web_http_routes` 的 `_history_json`、
`_unary`、`_stream` 的 `gen()`，以及 `http_routes/workspace` 的 `workspace_download_response`。
每处都是 `dispatch_http_request` 绑定请求级 outbound 之后，在 `finally` 里判空、释放、把失败降级成一条
DEBUG 日志。调整日志文案或判空规则时，需要同步修改两个文件中的 4 处代码。

按 !1226 检视意见，复用已有的 `outbound.py`，4 处 `finally` 各调用一次
`await release_request_outbound(channel, outbound, caller_logger=logger)`。回归用例并入现有路由和工作区测试，
不新增 Python 文件。相对 PR 共同祖先 `3efd9ce15`，生产代码 +18/−20，测试 +64/−7。

## 保留的差异（显式未统一）

| 位置 | 规则 | 说明 |
| --- | --- | --- |
| `web_http_routes._session_live`（约 1003 行） | 自建 `HttpSseOutbound` + `channel.register_request_outbound`，`finally` 里直接 `await channel.unregister_request_outbound(outbound)`，日志文案 `[WebHTTP] session live unregister failed`，没有 None 守卫 | 语义与文案都不同，保留原样 |
| `share_snapshot.py:42` / `:128` | 释放不包 try/except，失败向上抛 | 故意让失败可见，保留原样 |
| `web_connect.py:920`（定义）/ `:927`（内部调用） | 通道自身的实现 | 不属于 handler 侧，保留原样 |
| `web_http_dispatch.dispatch_http_request` 文档串 | 仍写 “Caller must ``unregister_request_outbound``” | 本轮保持 dispatch 模块零改动 |

## 决策

- **复用 `outbound.py`**：该模块已定义 `Outbound` 和请求级 HTTP 出站对象，路由与工作区都可直接导入，
  不依赖彼此。检视前的独立实现和测试文件已删除。`app_with_mock` 将已加载的真实 `outbound_mod`
  注册到模块路径，路由测试仍覆盖实际释放逻辑，版型挂载测试无需改动。
- **`caller_logger` 用关键字参数传入**：保持 handler 自己的 logger 名，record 的 `name` / 级别 / 文案 /
  `exc_info` 与基线一致；差异只在 `pathname` / `lineno` / `funcName` 指向助手模块。
- **只吞 `Exception`**：取消（`BaseException`）仍向上传播，与基线一致；差分里 4 个 `release-cancelled`
  场景两边都抛 `CancelledError`。
- **None 守卫收进助手**：4 个调用点不再各写一遍；`_session_live` 本来就没有该守卫，不受影响。

## 拒绝的方案

- **助手放 `web_http_dispatch`**：`test_web_http.py` 和 `test_web_http_edition_mount.py` 的夹具用桩替代
  该模块，导入时找不到新符号；若在两个夹具里各抄一份释放逻辑，路由用例就不再覆盖真实助手。
- **助手放 `web_http_routes.py`**：`workspace.py` 已经在延迟导入 routes 的私有助手，再把释放助手放进去会加重
  这层耦合，而且 routes 模块本身较重。
- **顺手统一 `_session_live` / `share_snapshot`**：前者自建 outbound 且日志文案不同，后者故意让失败上抛，
  强行统一会改行为。
- **把 None 守卫下放到调用点**：等于把 4 处重复再留一半。
- **让助手吞掉 `BaseException`**：会改变取消传播；差分敏感度自检里会暴露 4 处差异。

## 检视修改后的验证

- `test_web_http.py` 验证 `None` 跳过、取消向上传播，以及普通 JSON、历史记录、SSE 三个入口的释放。
  `test_workspace_web_handlers.py` 覆盖小文件下载。四个入口都验证正常和释放抛错两种情况：
  响应不受影响、仅释放一次，失败时由调用方记录一条带 `exc_info=True` 的 DEBUG 日志。
- 上述两个文件与 `test_web_http_edition_mount.py` 定向运行 228 项通过。
- 扩展运行 `test_web_http*.py`、`test_outbound_lifecycle.py` 和 `test_workspace_web_handlers.py`，
  共 329 项通过、1 项因 `requires wave 4 gateway ops` 跳过，包含上述定向用例。
- Windows、Python 3.14、仓库 `.venv`，使用钉住的 agent-core 与 e2a SDK 源码。
  本次未重跑首版差分脚本、全量单测、integration 或 `st_test`。

## 首版验证（检视前的独立模块方案）

- **差分对照**（`diff_web_http_outbound_release.py`，不进仓）：基线 worktree（`bf6309cd7`）与候选 worktree
  各起一个进程，跑同一场景矩阵并比较 JSON——响应类、状态码、全部响应头、body 或 SSE chunk、释放调用序列、
  dispatch 入参（`method` / `request_id` / `is_stream` / `use_sse` / `bind_session_param` / `client_host` /
  `path` / `params` 与 kwargs 键集合）、日志记录（`name` / `levelname` / `getMessage()` / 是否有 `exc_info`）、
  审计调用、抛出的异常类型与消息。35 个场景（history 8 / unary 9 / stream 8 / workspace 10）0 处不一致。
  覆盖：happy、释放抛错、释放被取消、dispatch 抛错、帧消费抛错、dispatch 返回 `None` outbound（两边都不释放），
  以及各 handler 的早退分支（history 的 not-ok res / `chat.error` 事件、unary 的 created 201 /
  `chat.interrupt` / not-ok res、stream 的 error-res / 客户端断开、workspace 的 `download_url` 302 /
  缺 `content_b64` / 非法 base64 / 缺 `relative_path`）。日志比较刻意排除 `pathname` / `lineno` /
  `funcName`，因为助手移动了发出帧。
- **差分脚本敏感度自检**（`check_release_harness_sensitivity.py`，不进仓）：干净候选 0 差异；
  去掉 None 守卫 → 8 处差异；改成吞 `BaseException` → 4 处差异。
- **新增单测** `tests/unit_tests/channel/test_web_http_outbound_release.py` 9 项：助手契约 4 项
  （`None` no-op、成功释放一次、失败被吞并在调用方 logger 上打一条 `exc_info=True` 的 DEBUG、
  `BaseException` 传播）、结构守卫 3 项（routes 3 处共享调用且仍保留 1 处 `_session_live` 直接调用；
  workspace 1 处共享调用且 0 处直接调用；助手模块只 import stdlib）、workspace 行为 2 项
  （成功释放、释放失败不影响 200 与响应体）。
  断言用记录型 logger：真实 record 的 `exc_info` 取决于全局 `LogRecordFactory`
  （`common/log_sanitize.install_source_record_masking()` 会把 traceback 渲染进 `exc_text` 并清空 `exc_info`），
  全量运行时别的用例会安装它；第一版断言 `record.exc_info is not None` 在全量下 2 项失败，已改。
  真实记录形状由差分脚本覆盖（差分进程不安装源头脱敏，两边一致）。
- **夹具更新**：`tests/unit_tests/test_web_http.py`（+7）与
  `tests/unit_tests/gateway/test_web_http_edition_mount.py`（+2）各加一行
  `_load_module("agent_gateway.channel_manager.web.web_http_outbound_release", RELEASE_PATH)`。
- **定向运行**：新用例 + `test_web_http.py` + `test_web_http_edition_mount.py` +
  `enterprise/workspace/test_workspace_web_handlers.py` 共 225 passed。
- **全量单测** `pytest tests/unit_tests --no-cov -n 4`：候选 9908 通过 / 48 失败 / 38 跳过 / 7 错误（10001 项）；
  基线与前几轮同为 `bf6309cd7`，9901 通过 / 46 失败 / 38 跳过 / 7 错误（9992 项）。9 个新增用例全部通过；
  基线独有 0 项。候选独有 2 项失败，都在既有的 `extensions_v2/test_gateway_file_transfer` 抖动家族：
  `test_import_preparation_refuses_a_target_changed_while_waiting[disconnect]`（基线树隔离运行同样失败，
  `assert 'BAD_REQUEST' == 'TARGET_INACTIVE'`）与
  `test_concurrent_imports_of_one_connection_respect_the_open_ticket_limit`（两棵树各隔离复跑 8 次均通过）。
  同一份候选代码的两次全量运行，候选独有集合不同（第一次是 `[disconnect]` + `[reload]`，第二次是
  `concurrent_imports` + `[disconnect]`），属并发负载下的抖动。本轮改动不触及 `extensions_v2`。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录
  （`web_method_register/workspace.py`），本轮未新增。
- **消费方核对**：仓内 `unregister_request_outbound` 的剩余调用点就是上表 4 类；
  `channel_manager/web/__init__.py` 为空，无导出面变化；`web_http_dispatch.py` 本轮零改动。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。
  未运行 integration 与 `st_test`。

## 遗留

- `_session_live` 与 `share_snapshot` 的释放未统一（见上表）。
- 释放失败日志的 `pathname` / `lineno` / `funcName` 现在指向 `outbound.py` 中的释放助手
  （logger 名、级别、文案与 `exc_info` 不变）。
- `dispatch_http_request` 的文档串仍写“Caller must ``unregister_request_outbound``”；
  本轮保持 dispatch 模块零改动，若评审希望改为指向助手可后续微调。
- `channel_manager/web` 没有模块级 AGENTS.md 与集中 spec，本轮以真实代码、差分与行为测试为依据。
