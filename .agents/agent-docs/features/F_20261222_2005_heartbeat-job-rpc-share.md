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
两侧注册点各约 15 行；两个渠道文件共 -603/+31 行，新增共享模块 352 行。

## 渠道差异（显式参数化，未统一）

| 差异 | TUI | Web |
| --- | --- | --- |
| create 写入 | `channel_id=tui`、`source=tui_rpc` | `channel_id=web`、`source=web_rpc` |
| 任务级写操作 user_id | 只在直接调用省略 `user_id` 参数时回退到连接身份 | 只用分发值 |
| 未预期的控制器异常 | 除 meta 外在处理器内记 warning 并回 `INTERNAL_ERROR`（`error=str(exc)`） | 仅 create 回 `INTERNAL_ERROR`，其余上抛给 WebChannel（`handler error: ...`） |
| 控制器返回后组装或发送结果失败 | 除 meta 外沿用各动作的异常映射 | 原异常上抛给 WebChannel，处理器不重发 |
| toggle 校验顺序 | 先 id 后 enabled | 先 enabled 后 id |

`list` / `meta` / `get` 两侧都只用请求携带的 user_id；各动作捕获的异常集合保持原样
（`get` 不捕获 ValueError；`delete` 额外捕获 RuntimeError；`cancel` 不捕获 ValueError / RuntimeError）。

## 决策

- **为什么不统一两侧差异**：错误文案与 toggle 校验顺序都是客户端可观察行为；统一会改变某一侧
  的响应，属于行为变更而不是重构。参数化后差异集中在两处注册点，可评审。
- **控制器解析**：沿用 `routing.route_binding.resolve_handler_ref`，每次请求重新解析，保留
  “注册后填充引用字典”与直接实例两种装配方式。
- **响应异常边界**：`_run_job` 单独捕获控制器调用异常，返回结果交给 `_send_result`，包括
  `list` 的 payload 组装和 `get` 返回空值时的 `NOT_FOUND`。只有 TUI 注册时开启
  `map_response_errors`；`meta` 保留两侧原有的独立处理，发送失败均上抛。

## !1208 检视修订：Web 发送失败不映射为控制器错误

`fc7a23801` 把结果发送纳入了控制器异常捕获范围。即使 Web 没有兜底捕获，发送异常也可能命中
各动作的已知异常，例如 `delete` 的 `RuntimeError` 被误报为 `CONFLICT`；`create` 还会对
未预期的发送异常尝试再发一次错误响应。初版差分未注入发送故障，不能证明这条路径等价。

- 两侧注册入口新增 14 项 `response_failure` 回归。共同基线 `bdf0eabe7` 全部通过，修订前
  11 项 Web 用例失败，涉及除 `meta` 外的 9 个动作。修订后按下节环境与命令重跑 7 个文件，594 项通过。
- 同一进程对照 `bdf0eabe7` 与本次修订的注册处理器，显式传入相同用户身份，组合 2 渠道 × 10 动作 ×
  2 种返回值（对象或 `None`）× 8 种控制器行为 × 8 种首次发送行为（正常或抛出 7 类异常，含取消）。
  2560 组的控制器调用、发送序列、上抛异常及 warning 文本均一致。未重跑全仓或初版差分矩阵。

## !1208 CI 修订：区分省略参数与空身份

`ProtocolRuntime` [在分发时归一化连接身份](F_20261222_2134_tui-dispatched-user-id.md)，
纯空白会显式传入 `user_id=None`。`4e368c7f7` 将它与省略参数混淆，导致 `create` 再次读到原始空格。
7 个任务级操作现在用独立默认值标记参数省略；显式 `None` 或空串均向控制器传空串，不回读连接。
直接调用省略参数时保留 TUI 回退。未修改 Web 行为、分发器或南向代理。

Windows、Python 3.14，使用仓库 `.venv` 和锁定的 agent-core `c08d6f8a`、agent-protocol `3d70ab8a`。
`test_channel_dispatch_contracts.py::test_tui_heartbeat_create_uses_dispatched_user` 在共同基线
`bdf0eabe7` 两项通过，修复前 1 项失败；新增 7 个操作 × 2 种显式空值的 14 项用例在修复前均失败。
修复后用 `python -m pytest --no-cov` 运行上述分发文件、下列三个处理器测试文件及
`test_web_channel_user_id.py`、`test_protocol_runtime_business_boundaries.py`、
`test_inbound_identity_projection.py`，共 580 项通过。未在本地重跑全仓或初版差分矩阵。

## 初版验证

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
