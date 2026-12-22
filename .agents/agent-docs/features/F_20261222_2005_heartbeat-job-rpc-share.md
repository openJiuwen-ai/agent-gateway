---
id: F_20261222_2005_heartbeat-job-rpc-share
title: TUI 与 Web 共用 heartbeat.job.* RPC 适配
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/heartbeat, agent_gateway/channel_manager]
files:
  - agent_gateway/heartbeat/job_rpc.py
  - agent_gateway/channel_manager/tui/tui_connect.py
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_heartbeat_contracts.py
  - tests/unit_tests/gateway/test_cli_channel_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: 两侧同构处理器去重，不改公开契约、错误码、payload 与异常语义；渠道差异按参数显式保留。
---

# TUI 与 Web 共用 heartbeat.job.* RPC 适配

2026-12-22，Refs #121。`heartbeat.job.*` 的 10 个 RPC 处理器原先在 `tui_connect.py` 与
`app_web_handlers.py` 各写一份（合计约 600 行）：参数校验、错误码映射和成功 payload 形状相同。
`#1149` 只合并了 TUI 侧内部的前置检查与错误映射，跨渠道仍是两份实现。

现在 `agent_gateway/heartbeat/job_rpc.py` 的 `make_heartbeat_job_handlers` 提供唯一实现，
两个渠道文件共 -603/+25 行，新增共享模块 341 行。

## 渠道差异（显式参数化，未统一）

| 差异 | TUI | Web |
| --- | --- | --- |
| create 写入 | `channel_id=tui`、`source=tui_rpc` | `channel_id=web`、`source=web_rpc` |
| 未预期异常 | 除 meta 外在处理器内记 warning 并回 `INTERNAL_ERROR`（`error=str(exc)`） | 仅 create 回 `INTERNAL_ERROR`，其余上抛给 WebChannel（`handler error: ...`） |
| toggle 校验顺序 | 先 id 后 enabled | 先 enabled 后 id |

两侧全部 10 个处理器都向控制器传入 `str(user_id or "")`；各动作捕获的异常集合保持原样
（`get` 不捕获 ValueError；`delete` 额外捕获 RuntimeError；`cancel` 不捕获 ValueError / RuntimeError）。

## 决策

- **为什么不统一两侧差异**：错误文案与 toggle 校验顺序都是客户端可观察行为；统一会改变某一侧
  的响应，属于行为变更而不是重构。参数化后差异集中在两处注册点，可评审。
- **控制器解析**：沿用 `routing.route_binding.resolve_handler_ref`，每次请求重新解析，保留
  “注册后填充引用字典”与直接实例两种装配方式。
- **成功响应位置**：仍在 try 内（TUI 既有行为）；Web 无兜底捕获时与原先一样上抛。

## !1208 检视修订：复用调度器注入的身份

初版为 TUI 的 7 个操作保留了 `actor_user_id` 回退。实际入口 `ProtocolRuntime._handle_raw_message`
已用 `_connection_user_id` 读取并去除连接身份首尾空白，空值归为 `None`；`_invoke_local_handler`
按签名向全部 10 个处理器注入该值。Web 也由 `WebChannel._invoke_method_handler` 注入连接身份。
因此删除回调和 `_actor`，避免 TUI 再读 `ws._gateway_user_id` 恢复已被判空的原始值。
本次只调整处理器传给控制器的 `user_id` 参数，未改 `HeartbeatControllerProxy.create_job` 的参数回退逻辑。

- 新用例经 `/tui` 路由注册和原始帧分发，对比 `get` 与 `update` 的控制器调用。初版 `8ff68956f`
  在纯空格场景下读操作传空串、更新操作传原始空格；修订后两者一致。带首尾空格的有效身份与无身份场景也通过。
- Windows、Python 3.14、仓库 `.venv` 及下述 agent-core 源码，`pytest --no-cov` 串行：下述三个
  处理器及契约测试文件 452 项通过；`test_web_channel_user_id.py` 与 `test_protocol_runtime_business_boundaries.py`
  49 项通过。本次未重跑全量单测与初版差分矩阵。

## 初版验证（8ff68956f）

- **差分对照**：基线 `99c032250` 的两个模块从 git blob 加载，与候选在同一进程跑同一输入矩阵
  （2 渠道 × 3 种控制器引用 × 10 动作 × 参数变体 × 3 种 user_id × 3 种连接身份 × 2 种 session
  × 9 种控制器行为），共 63180 组，比较响应序列、控制器调用、抛出异常与 warning 日志，0 处不一致。
- **单测**：`test_heartbeat_contracts.py`、`test_cli_channel_handlers.py`、`test_app_web_handlers.py`
  串行与 `-n 4` 均为 450 项通过（基线 372 项；新增 78 项覆盖注册、参数校验、错误映射、请求转发、
  user_id 归属、未预期异常策略与 toggle 顺序）。
- **全量单测**：`pytest tests/unit_tests --no-cov -n 4`。候选 9952 通过 / 50 失败 / 3 错误，基线
  同命令 9875 通过 / 49 失败 / 3 错误。49 项失败与 3 项收集错误两侧完全一致（Windows 下符号链接、
  mTLS、进程锁、子进程编码等环境相关）；多出的 1 项
  `test_gateway_file_transfer.py::test_import_preparation_refuses_a_target_changed_while_waiting`
  在基线同命令单跑 8 次失败 5 次，属既有时序抖动。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core `c08d6f8a5`
  源码（site-packages 中的 0.1.21 缺 `openjiuwen.core.extension.conflicts`，不补则大量用例在收集期失败）。
  未验证完整 `uv sync --locked` 环境。

## 遗留

- TUI 兜底 warning 的 logger 由 `agent_gateway.channel_manager.tui.tui_connect` 变为
  `agent_gateway.heartbeat.job_rpc`，日志文本不变。
- 未连接真实 AgentServer；`st_test` 与 integration 未运行。代理或渠道注册逻辑变化后需重验。
- `docs/zh/reference/gateway-web-api.md` 中指向 `app_web_handlers.py` 的行号引用在基线上已部分失效
  （如 6346、6706 超出基线文件长度 6108），本次未改动这些引用；改动区域之前的引用不受影响。
