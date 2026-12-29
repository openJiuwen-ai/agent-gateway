---
id: F_20261223_1734_git-watch-fingerprints
title: 同一轮 Git 订阅按会话和来源复用文件列表指纹
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/git_diff_watcher.py
  - tests/unit_tests/gateway/test_git_diff_watcher_files.py
designs: []
design_note: 仅调整轮询内部的重复计算，不改变状态请求、指纹算法或事件契约。
---

# 同一轮 Git 订阅按会话和来源复用文件列表指纹

## 实施与决策

2026-12-23，基于 `ce3baac0c`。`GitDiffWatcherRegistry` 已按会话获取状态，但每个文件订阅仍会
对同一列表重新排序和序列化。现在在该会话本轮快照内按 `current` / `last_turn` 按需计算并复用指纹。
保留每个订阅自己的变化判断和事件构造。详情事件传出原始文件条目，发送前移除对应来源的缓存，
避免出站处理修改条目后沿用旧值。不跨快照缓存，也不复用可变的事件载荷。
本项独立于订阅清理，沿用 `docs/zh/reference/gateway-web-api.md` 的 Git 事件约定，无 spec 变化。

## 验证与限制

- Windows、Python 3.14.0，core `c08d6f8a`、protocol `3d70ab8a`。`pytest -q --no-cov -o log_cli=false`
  运行 `tests/unit_tests/` 下的 `gateway/test_diff_watch_session_id_propagation.py`、
  `channel/test_web_channel_dual_protocol.py`、`gateway/test_application_assembly_contract.py`，
  基线 62 通过；候选加 `gateway/test_git_diff_watcher_files.py` 复测 64 通过。两版均另有一次
  `test_dual_protocol_ws_jsonrpc_roundtrip` 未收到普通 `/ws` ping 响应，未确认根因。
  两个新增用例在原实现上也通过，核对跨轮、跨会话和来源的事件选择及详情修改后重新比较。
- 同进程模拟固定状态获取器，单会话、1000 个 `current` 文件，不请求 `last_turn`。
  先核对首次、未变和改动一项后的事件序列与内容（忽略动态 watch_id、revision），再交替测量
  `_compute_and_push` 稳定轮询 7 轮，每轮 20 次。单次中位耗时：1 个订阅 0.589 → 0.586 ms，
  4 个 2.278 → 0.581 ms，10 个 4.862 → 0.522 ms。未计真实 E2A 和网络传输，不代表端到端耗时。
- 未运行全仓或真实 AgentServer。若事件载荷共享方式变化，需要重验缓存失效边界。
