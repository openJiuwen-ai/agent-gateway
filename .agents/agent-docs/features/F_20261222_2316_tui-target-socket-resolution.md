---
id: F_20261222_2316_tui-target-socket-resolution
title: TUI 与 base 通道共用 delivery/routing_keys 两级目标解析
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/routing, agent_gateway/channel_manager/tui]
files:
  - agent_gateway/routing/base_ws_channel.py
  - agent_gateway/channel_manager/tui/tui_channel.py
  - tests/unit_tests/routing/test_target_socket_resolution.py
designs: []
design_note: 单个私有方法抽取，行为不变、无公开契约与数据形态变化，按 jw-coding-flow 评估无需独立设计。
---

# TUI 与 base 通道共用 delivery/routing_keys 两级目标解析

2026-12-22，Refs #121。`BaseWsChannel._resolve_target_sockets` 与 `TuiChannel.send` 各自内联同一段两级目标解析：
先按 `routing_target.delivery.ws_id` 查 `_ws_by_id`（跳过 `closed`），未命中再按 `routing_target.routing_keys`
逐个查 `_clients_by_key` 桶（同样跳过 `closed`）。两处逐字相同，只在末尾分叉：base 继续判
`_broadcast_fallback_enabled()` 做广播兜底，TUI 则落回 `session_id` 扫描。调整"物理寻址优先、逻辑桶兜底"
的规则需要同时改两个文件，TUI 与 Web 的默认出站路径可能漂移。

现在 `base_ws_channel.py` 把这两级解析抽成私有 `_resolve_target_sockets_by_delivery_or_keys(routing_target)`
（不含广播兜底），`_resolve_target_sockets` 改为调用它后再接广播兜底；`TuiChannel.send` 用同一方法替换
15 行内联副本，`delivery` 变量只保留给既有的 "team routing miss" debug 日志。生产代码 +9/−18
（`base_ws_channel.py` +8/−3，`tui_channel.py` +1/−15），测试 +276（16 个新用例）。

## 保留的差异（显式未统一）

| 位置 | 规则 | 说明 |
| --- | --- | --- |
| `BaseWsChannel._resolve_target_sockets` | 两级解析 + 未命中时按 `_broadcast_fallback_enabled()` 广播兜底 | 本轮收敛两级解析，兜底仍只属于它 |
| `TuiChannel.send` | 两级解析 + 未命中时按 `session_id` 扫桶（不广播） | 本轮收敛两级解析，miss 日志与 session 兜底不变 |
| `WebChannel.send`（`web_connect.py` 两处） | 请求级 `metadata.ws_id` → `delivery.ws_id` → `routing_keys` → 继承请求目标 → 会话桶 | peer 查找走 `self._lookup_peer()`（还能解析 HTTP outbound），并维护 `TargetLevel`；不统一 |

`_BROADCAST_FALLBACK_CHANNEL_IDS` 仍是空 `frozenset()`，默认所有通道关闭广播兜底，本轮未改。

## 决策

- **助手放在 `BaseWsChannel`**：两级解析本来就是 base 的既有职责（`_ws_by_id` / `_clients_by_key` 都在这里维护），
  TUI 继承后直接可用，不新增 import、不新增模块。
- **拆成两个方法而不是加参数**：`TuiChannel` 需要的是"不含广播兜底"的前半段；用布尔参数控制会让
  `_resolve_target_sockets` 的既有语义（"解析失败可广播"）变得可选，调用点也更容易误传。
- **保持逐字相同的循环与判断**：`getattr(delivery, "ws_id", "")`、`self._clients_by_key.get(rk) or []`、
  `not getattr(w, "closed", False)` 全部原样搬迁，返回值仍是新的 `set`；不改成推导式或 `is not None` 判断。
- **`delivery` 变量在 TUI 保留**：`send` 的 miss 日志仍打印 `getattr(delivery, "ws_id", "")`，
  助手内部另取一次 `routing_target.delivery`，不影响日志内容。

## 拒绝的方案

- **让 `TuiChannel.send` 直接调用 `_resolve_target_sockets`**：base 末尾的广播兜底一旦被启用（子类覆写
  `_broadcast_fallback_enabled` 或往 `_BROADCAST_FALLBACK_CHANNEL_IDS` 加 id），TUI 的 team miss 会从
  "按 session 精确投"变成"广播给所有客户端"，改变线上行为。
- **把 Web 的两处也收敛进来**：Web 用 `self._lookup_peer(str(ws_id))`（同时覆盖 HTTP outbound 且已判 `closed`），
  并在更长的目标阶梯里维护 `TargetLevel` 与 `OutboundResolution` 观测；抽共享需要参数化 peer 查找与等级，
  收益不足，且 `web_connect.py` 当前被未合入的 #1208 改动。
- **把两级解析搬去 `routing/` 下的独立模块或函数**：它只读通道实例的 `_ws_by_id` / `_clients_by_key`，
  搬出去要么传两个索引、要么改成 mixin，都比留在 base 多一层跳转。
- **顺手把 TUI 的 session 兜底也并进 base**：TUI 的兜底只按 `rk.session_id` 扫桶并跳过 `closed`，
  与 base 的广播兜底语义不同，合并会把"不广播"的既有保证绑到 base 的开关上。

## 验证

- **差分对照**：基线 worktree（`bf6309cd7`）与候选 worktree 各起一个进程跑同一矩阵，再比较 JSON 记录。
  base 侧 112 组（8 种 delivery：`None` / 命中 / 命中但 `closed` / 未知 `ws_id` / 空 `ws_id` /
  `WebDeliveryTarget` / 无 `ws_id` 属性的 `AcpDeliveryTarget` × 7 种 `routing_keys` 组合 × 广播开关开/关），
  比较解析出的 socket 集合与广播开关被调用的次数；TUI 侧 1130 组（同上矩阵 × 2 种 `member_names` ×
  4 种 `session_id` + cron 消息，另有 `routing_target=None` 的 10 组），比较 `_enqueue_send` 的
  `(socket, frame)`、返回值、log 记录（含 "team routing miss"）与异常。合计 1242 组，0 处不一致。
  记录本身有区分度：base 出现 4 种结果集合、30 组触达广播开关；TUI 1006 组有投递、240 组走 miss 日志、
  广播开关调用次数恒为 0。
- **相关单测**：新增 `tests/unit_tests/routing/test_target_socket_resolution.py` 16 项通过（定向运行与全量运行均通过）：
  base 的 delivery 命中优先、`closed` / 未知 / 空 `ws_id` 与无 delivery 回退 keys、桶内跳过 `closed`、
  无目标解析为空、广播兜底默认关闭 / 开启时覆盖全部开放桶 / 命中时不触达开关、共享方法永不广播；
  TUI `send` 的 delivery 命中、跳过 `closed`、team miss 落回 session 扫描并打 debug 日志、
  `routing_target=None` 走 session 扫描、即使 base 广播开关打开也只按 session 投。
- **全量单测**：`pytest tests/unit_tests --no-cov -n 4`。候选 9916 通过 / 47 失败 / 38 跳过 / 7 错误（10008 项）；
  基线与第 5–9 轮同为 `bf6309cd7`，复用该基线运行：9901 通过 / 46 失败 / 38 跳过 / 7 错误（9992 项）。
  候选独有 1 项（`extensions_v2/test_gateway_file_transfer` 的
  `test_import_preparation_refuses_a_target_changed_while_waiting[reload]`），基线独有 0 项；
  本轮对两棵树各隔离复跑 5 次（候选 3 次、基线 4 次出现失败，失败参数化项不固定），属于既有抖动。
  16 个新增用例全部通过。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **仓内消费方核对**：`_resolve_target_sockets` 只有 `BaseWsChannel.send` 一个调用方，没有子类覆写；
  新方法只被 `_resolve_target_sockets` 与 `TuiChannel.send` 调用；两个文件都没有 `__all__`，
  `docs/` 与 `.agents/agent-docs/` 未引用这两个私有方法；`routing/`、`channel_manager/`、`channel_manager/tui/`
  下没有模块级 AGENTS.md，集中 spec 也没有覆盖这两个模块，本轮以真实代码与行为测试为依据。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。未运行 integration 与 `st_test`。

## 遗留

- Web 侧两处相似阶梯仍未统一，等 #1208 合入后再评估是否值得参数化 peer 查找与 `TargetLevel`。
- `_resolve_target_sockets`（可广播）与 `_resolve_target_sockets_by_delivery_or_keys`（不广播）并存，
  调用方需要知道该用哪一个；当前只有两个调用方，未加额外注释以外的约束。
- 证据基于差分与单测，没有母仓侧端到端验证；`routing` / `tui` 暂无集中 spec 记录这两级解析的契约。
