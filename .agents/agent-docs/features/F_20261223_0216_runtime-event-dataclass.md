---
id: F_20261223_0216_runtime-event-dataclass
title: 删除 runtime/events 中零消费方的 RuntimeEvent 数据类
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/runtime]
files:
  - agent_gateway/runtime/events.py
designs: []
design_note: 纯删除零消费方的数据类与其工厂方法，保留在用常量，不改在用路径、导出或契约，按 jw-coding-flow 评估无需独立设计。
---

# 删除 runtime/events 中零消费方的 RuntimeEvent 数据类

2026-12-23，Refs #121。`agent_gateway/runtime/events.py`（基线 135 行）随 runtime 子集从母仓带入
（`97be4c72a`，2026-10-29，"包名对齐 agent-gateway"），定义了 `RuntimeEvent`（`slots` dataclass：9 个字段 +
`event_type` 属性 + `to_dict` + `from_agent_message` / `control` / `error` 三个工厂）与
`TERMINAL_ERROR_EVENT_TYPES`。`agent_gateway/runtime/__init__.py` 的包说明写明这是
"Gateway-owned copy of the runtime subset Gateway directly uses"，与母仓 `jiuwenswarm.runtime` 分叉演进。
实际网关只 import `TERMINAL_ERROR_EVENT_TYPES`（`cron/scheduler.py:41`、`routing/protocol_runtime.py:58`，
后者在第 85 行用它组合 `_TUI_STREAM_END_EVENTS`），`RuntimeEvent` 及其工厂在网关内零消费方；母仓用的是自己的
`jiuwenswarm.runtime.events.RuntimeEvent`（`server/agent_ws_server.py`、`server/handlers/organization.py`、
video_duplex 扩展测试），从不 import 网关副本。留着它会让人误以为网关仍在本地构造 runtime 事件对象。

本轮删除确认零消费方的 `RuntimeEvent` 与随之失效的导入：生产代码 −112、插入 4（`git diff --numstat` 口径，1 个文件）。

## 删除内容

| 范围 | 删除 | 说明 |
| --- | --- | --- |
| `RuntimeEvent` 数据类 | 整个类（`@dataclass(slots=True)`） | 9 个字段（`request_id` / `channel_id` / `session_id` / `payload` / `agent_ref` / `metadata` / `is_complete` / `ok` / `runtime_completion`）、`event_type` 属性、`to_dict` |
| 工厂方法 | 3 个 | `from_agent_message`、`control`、`error` |
| 导入 | 2 项 | `dataclasses.asdict` / `dataclasses.dataclass`、`typing.Any` |

## 保留的路径（逐个核实仍在用）

- `TERMINAL_ERROR_EVENT_TYPES`（5 个终态错误事件类型）及其上方注释未删除，仅把注释里指向已删类的
  "``RuntimeEvent.from_agent_message`` defaults ``ok`` to True" 改写为 "the AgentServer-side producer defaults ``ok`` to True"，
  语义不变（`ok=True` 的来源本就在 AgentServer 侧的生产者）。
- `cron/scheduler.py`（第 3228、3411–3413 行）与 `routing/protocol_runtime.py`（第 85 行）对常量的使用未改动。
- `__all__` 收窄为 `["TERMINAL_ERROR_EVENT_TYPES"]`；模块 docstring 改为
  "Shared Agent Runtime event constants used by Gateway consumers."，与剩余内容一致。
- `from __future__ import annotations` 保留：模块级注解 `frozenset[str]` 的求值行为不变。
- `agent_gateway/runtime/__init__.py` 未改动（本来就只导出 cron 家族的 `CronJob` / `CronJobStore` /
  `CronRunState` / `CronTargetChannel`）。

## 核实方式（删除无效路径前）

- **gateway 全仓**：`rg` 复核 `RuntimeEvent`、`agent_gateway.runtime.events`、`runtime.events import`、
  `TERMINAL_ERROR_EVENT_TYPES`，覆盖 `agent_gateway/`、`tests/`、`docs/`、`.agents/`、`scripts/`、`st_test/`、`examples/`——
  `RuntimeEvent` 只在 `runtime/events.py` 自身出现（定义、内部注解、注释与 `__all__`）；模块级 import 只有
  `cron/scheduler.py:41` 与 `routing/protocol_runtime.py:58` 两处，且都只取常量。
- **母仓**：两个 jiuwenswarm 检出（`a693d6a0c8d7e3f76b7886677ffdb18b7763334f`、
  `4771ebb77e88c2a8082595d6bd061eb56e24938a`）对 `agent_gateway.runtime.events` 零命中；母仓内 `RuntimeEvent` 全部来自
  `jiuwenswarm.runtime.events`（`from jiuwenswarm.runtime.events import ...`）。
- **依赖面**：钉住的 agent-core 源码树与 `.venv/Lib/site-packages` 零命中。
- **动态注册**：没有 `importlib` / 字符串类名 / `getattr` 形式的引用；`tests/manifest/gateway_test_manifest.json`
  记录的是母仓 `jiuwenswarm.runtime.events`，与网关副本无关。

## 决策

- **连同三个工厂一起删除**：`from_agent_message` / `control` / `error` 只服务于 `RuntimeEvent`，只删类会立刻制造新的孤儿。
- **保留常量与注释**：终态错误事件类型集合仍被 cron 调度与协议运行时共用，是这轮唯一在用的内容。
- **不新增测试**：删除零消费方代码没有可观察行为可测；正确性由零引用核实 + 导入冒烟 + 全量回归逐项一致证明。
- **不改母仓**：母仓继续保留并使用自己的 `jiuwenswarm.runtime.events.RuntimeEvent`，两份副本本就分叉演进。

## 验证

- **导入冒烟**：`from agent_gateway.runtime.events import TERMINAL_ERROR_EVENT_TYPES` 成功（5 个元素），
  `import agent_gateway.cron.scheduler` 与 `import agent_gateway.routing.protocol_runtime` 均成功；
  `agent_gateway.runtime.events.__all__ == ["TERMINAL_ERROR_EVENT_TYPES"]`，`hasattr(module, "RuntimeEvent")` 为 False。
- **全量单测** `pytest tests/unit_tests --no-cov -n 4`：候选 9901 通过 / 46 失败 / 38 跳过 / 7 错误（9992 项）；
  基线 junit 9992 项、53 项失败或错误，候选同为 53 项。junit 逐项比对 baseline-only 0、candidate-only 0，
  失败集合与基线完全一致（既有失败：企业迁移、持久绑定、子进程编码、Windows 符号链接权限与 file_transfer 抖动家族）。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **环境**：Windows、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。未运行 integration 与 `st_test`。

## 遗留

- 网关侧若要重新引入 runtime 事件对象，应按 `runtime/__init__.py` 的"只保留 Gateway 直接使用的子集"约定，
  从母仓同步或按需重建；本轮不恢复、不改变任何在用行为。
- `agent_gateway/runtime` 其余子模块（cron 家族、`evolution`、`session_input`）未做死代码审查。
