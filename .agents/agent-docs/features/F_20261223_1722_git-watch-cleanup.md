---
id: F_20261223_1722_git-watch-cleanup
title: Git 差异订阅按连接和项目清理时复用移除逻辑
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/git_diff_watcher.py
  - tests/unit_tests/gateway/test_git_diff_watcher_cleanup.py
designs: []
design_note: 仅复用注册表内部的同步清理逻辑，保持订阅协议和轮询生命周期不变。
---

# Git 差异订阅清理

## 决策

2026-12-23，基于 `24238b728` 的独立决策。`/ws/git` 断连和项目删除原来各自复制订阅集合，
分别维护订阅表和反向索引。现在先取出整组索引，再复用主动退订时的 `_remove_watch_internal`，
避免边遍历边修改同一个集合。两个入口仍在事件循环内同步执行，不引入异步锁等待。
断连仅在项目最后一个订阅离开时取消轮询；项目清理仍显式取消该项目的任务，包括索引已空的情况。
不改变 `docs/zh/reference/gateway-web-api.md` 中的订阅和退订契约，无相关 spec 变更。

## 验证与限制

- Windows / Python 3.14.0，core `c08d6f8a`、protocol `3d70ab8a`。`pytest -q --no-cov -o log_cli=false`
  覆盖 `tests/unit_tests/` 下的 `gateway/test_git_diff_watcher_cleanup.py`、
  `gateway/test_diff_watch_session_id_propagation.py`、`channel/test_web_channel_dual_protocol.py`、
  `gateway/test_application_assembly_contract.py` 和 `gateway/test_app_web_handlers.py` 中两项 `test_project_remove_*`，
  候选 65 通过。新用例以模拟状态获取器阻塞真实轮询任务，检查两连接、三项目重复清理后的索引和任务存续。
- 同进程以 `add_watch` 建立单连接单项目的 1000 个订阅和另一项目的独立订阅，不启动轮询。
  只对清理调用开启 `tracemalloc`，每次重建注册表，确认仅保留独立订阅，3 次结果一致：
  断连峰值 49312 → 96 B，清理项目 8168 → 96 B。不代表进程内存或真实并发负载。
- 未跑全仓或真实 AgentServer。若同步清理引入等待点，须重验索引一致性和任务取消时机。

## 2026-12-24 检视修订

基于 `871a92b02`，仅调整清理测试。当前轮询捕获取消后正常返回；若任务向外抛出 `CancelledError`，
原来的 `shield` 会让测试中断。改用限时 `gather` 收集退出结果，检查目标任务已结束、索引正确且其余任务仍存活。
上述 65 项复测通过。分别模拟 `private` 和 `shared` 透传取消，修订前均中断，修订后均通过；
模拟轮询抛出 `RuntimeError` 或只移除索引而不取消任务，测试仍分别因断言失败或超时而失败。
