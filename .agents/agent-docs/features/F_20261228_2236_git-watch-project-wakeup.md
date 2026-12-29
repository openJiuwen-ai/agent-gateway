---
id: F_20261228_2236_git-watch-project-wakeup
title: Git 差异轮询按项目持有唤醒事件
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/git_diff_watcher.py
  - tests/unit_tests/gateway/test_git_diff_watcher_cleanup.py
designs: []
design_note: 注册表内部对齐唤醒与轮询的生命周期，保留项目共享、周期、去抖和协议约定。
---

# Git 差异轮询按项目持有唤醒事件

## 决策

基于 `0165fd471`。Git 写操作、首响提交和撤销重做都通过 `mark_dirty` 唤醒整个项目，无单独
唤醒某条订阅的调用者。以前每条订阅都有事件，每轮为它们分别建等待任务，任一完成后还需回收
其他任务。等待期间加入的订阅不在旧快照中，其标记未被本轮清除，下一轮会再查一次项目。

`_ProjectPoll` 将事件与任务放在同一索引，按项目设置一次。轮询直接在 `asyncio.timeout` 内等待
该事件，主动唤醒才去抖，下一轮取快照前统一清除标记。保留启动立即计算及首次标脏的去抖刷新。
结构性错误暂停后再次标脏、最后一条退订后立即重新订阅都使用新任务和新事件。没有增加另一份
需要与任务同步移除的事件表。现有[订阅索引清理](F_20261223_1722_git-watch-cleanup.md)规则继续有效。

`GitDiffWatch.wake_event` 仅供原轮询内部使用，无包导出或仓内其他消费者，随旧等待路径移除。
保留 `mark_dirty` 调用签名和 `/ws/git` 订阅契约。若未来有独立唤醒单个订阅的需求，需复核此决定。

## 验证与限制

- Windows / Python 3.14.0，`pytest --no-cov -q -o log_cli=false`，按序运行 `tests/unit_tests/` 下
  `gateway/test_git_diff_watcher_{cleanup,files}.py`、`gateway/test_diff_watch_session_id_propagation.py`、
  `gateway/test_application_assembly_contract.py`、`gateway/test_e2a_proxy.py`、`gateway/test_app_web_handlers.py`、
  `channel/test_web_channel_dual_protocol.py`，493 通过。覆盖项目间隔离、共享轮询、暂停恢复、快速重订、
  超时与标脏同轮到达；依赖守卫基线外新增 0。
- 单项目、空会话、固定状态，去抖设为 0，轮询间隔设为 100 秒。启动及新增一条订阅后分别让出
  事件循环 24 次，比较活动任务和查询次数。1 / 32 / 500 条初始订阅时，轮询和等待任务合计从
  2 / 33 / 501 个均降至 1 个；初始查询仍为 2 次，新增订阅带来的项目查询从 2 次降至 1 次。
  清理项目后两侧新增活动任务均归零。
- 默认 2 秒周期、0.3 秒去抖，本机 WebSocket 通过 `WebChannel.handle_connection` 与 E2A 代理，
  使用模拟 AgentServer 客户端。第一次去抖刷新后增加第二个会话，改变状态并连续标脏 5 次。
  后续 1 秒内两侧各向两个会话发送一次正确更新，额外项目查询由 2 次降至 1 次。
  只对比任务、请求和投递，不推断线上耗时；未跑全仓或外部 AgentServer。
