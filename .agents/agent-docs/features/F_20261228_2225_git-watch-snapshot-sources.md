---
id: F_20261228_2225_git-watch-snapshot-sources
title: Git 轮询按项目和会话组装差异快照
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/git_diff_watcher.py
  - tests/unit_tests/gateway/test_git_diff_watcher_files.py
designs: []
design_note: 恢复项目级 current 与会话级 last_turn 的既有分工，不改变 E2A 请求或 Web 事件格式。
---

# Git 轮询按项目和会话组装差异快照

## 决策

`GitDiffWatcherRegistry` 按所有订阅的并集请求一次项目状态，仅此查询知道工作区所需的文件和
hunk 路径。每个会话仅按 `last_turn` 的需求查询；成功后只补入本会话的 `last_turn`，失败时仍为
`None`。同轮的仓库、工作区、revision 依据同一项目快照，和 `git_ws_handler.py` 的 `current`
首响一样不依赖会话历史。不能把 `current` 的需求再加到每个会话请求，这会扩大重复取数范围。

共享的是项目查询结果，不是会话出站载荷。摘要在移除文件后复制，避免共享可变统计；多个会话
共用工作区时，仅在详情变化时复制所推送路径的条目。不按会话深拷贝整个项目快照。
未复制详情的路径继续遵守[按会话复用指纹](F_20261223_1734_git-watch-fingerprints.md)的失效规则。
本次解决的是快照来源，不改变指纹算法、共享轮询生命周期或 `docs/zh/reference/gateway-web-api.md`
的订阅契约。

## 证据与限制

见 [B_20261228_2225_git-watch-snapshot-sources](../bugfix/channel_manager/web/B_20261228_2225_git-watch-snapshot-sources.md)。
若出站载荷新增可变字段、查询分层或 `include_files` / `include_hunks` 语义变化，需要重验。
