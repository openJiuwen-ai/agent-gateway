---
id: B_20261231_0040_welink-poll-ownership
title: WeLink 旧轮询停止后仍能回退游标或撤销新订阅
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_poller.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_connect.py
  - tests/unit_tests/gateway/test_welink_poll_ownership.py
designs: [D-20261231-0029-welink-poll-ownership]
---

# WeLink 旧轮询停止后仍能回退游标或撤销新订阅

## 现象与根因

通过 `WelinkRuntime.reconcile_reader` 或 `WelinkChannel.start` 启动读取器并阻塞历史查询。
停掉旧读取器后，在同一目录把群游标写为 20，给同账号、同群新注册一个助手。再放行旧查询：
若只有助手回声，旧线程能将游标改回 10；若返回 403，它能删除包含新助手在内的整组订阅。
前者可能造成重复读取，后者会中断该群轮询。并非 CLI 主动取消后仍返回成功，而是
`asyncio.to_thread` 的等待者已退出，工作线程仍持有写权限。独立频道的待办替换也可晚于停机。

## 修复与复验

按 `D-20261231-0029-welink-poll-ownership` 分开查询和提交。旧查询不必等到超时；
本地写入一旦提交则必须等到结束。详见[实施记录](../../features/F_20261231_0040_welink-poll-ownership.md)。
没有既有 WeLink 模块规则或 spec 承载这项内部约束，回归放在 `test_welink_poll_ownership.py`。

2026-12-31，Windows 上 Python 3.11.18、3.14.0 各自对照 `8b1b408d1` 和本次改动。
固定事件顺序，模拟 CLI，重新打开临时目录内的 JSON 与 SQLite 核对实际状态：

- V1、V4：基线共享和独立取消各复现回退与误撤订；独立显式停止的两项在放行后未按时退出。
  修复后六项均保留游标 20 和两条订阅，无旧待办或投递。
- V2：两侧均能正常推进游标、按群撤订，并在撤订失败时跳过该群继续轮询其他群。
- V3、V4：分别阻塞撤订、游标、待办成功和待办失败，再重复取消或显式停止。基线八项均提前返回；
  修复后只执行一次写入，保留任务上下文和首次取消原因，停止后不投递。

本次不强制终止查询线程，也不能恢复过去已误删的订阅。结论限于单进程、每个会话单循环；
如改为并发写入，需重新验证停止能等待所有已提交的写入。

## V5：独立频道收到停止请求时的投递确认

首版 `1837616da` 在 `_deliver` 等待期间收到 `stop()`，即使返回已处理或永久拒绝，
也会跳过确认，游标仍为 9，待办仍含 10。仅放开停止后的写入则可能覆盖下一实例的待办。
修正为外部停止等待本条投递及其记账结束，处理器直接请求停止不等待自己。

2026-12-31 在上述两版 Python 分别运行 `test_stop_settles_current_delivery_before_restart`
和 `test_stop_waits_for_ack_checkpoint_and_leaves_next_message`，首版各五项失败，修正后各五项通过。
同目录重启只重试未接受的消息；阻塞确认文件替换时停止不能提前完成，释放后游标为 10，
待办只剩 11。不承诺处理器被强制取消或存储故障时的恰好一次投递。
