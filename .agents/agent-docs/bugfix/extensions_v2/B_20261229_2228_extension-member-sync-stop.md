---
id: B_20261229_2228_extension-member-sync-stop
title: 在途成员同步在运行时关闭后重新创建重试
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2]
files: [agent_gateway/extensions_v2/runtime.py, tests/unit_tests/gateway/extensions_v2/test_package_events.py]
designs: [D-20261229-2223-extension-member-sync-stop]
---

# 已关闭的运行时仍能启动成员重试

2026-12-29，Refs #121。在 `306231b8a` 的临时安装目录写入待处理组合包成员，
从 Web 管理回调 `_sync_after_management(True, {})` 进入直接同步，在 `containers.sync_members` 中用事件暂停。
调用 `shutdown_gateway_extensions()`，原实现会在放行前返回。恢复同步后，旧实例的 `_closed` 已为真，
全局装配已摘除，却存在尚未完成的 `_package_retry_task`；再调用 `request_member_sync()` 会第二次进入同步。

## 根因

停机只遍历一次宿主后台任务集合和重试引用。Web 与本机 CLI 执行的直接同步由请求持有，不在集合内；
等待后台取消时，冲突恢复也仍能申请新的同步。摘除全局装配只阻止重新获取实例，不能阻止旧引用继续工作。
`_closed` 用于包发布，在后台回收之后才置位，不能代表同步入口已关闭。

## 修复与回归

先停止接收，再取消并等待自有任务，最后通过既有锁等待正在执行的直接同步退出。
锁前排队者不得再访问台账。测试须在前台同步刚返回、停机尚未清空重试引用时检查没有新重试，
并确认外层请求仍由调用方持有。保留原有正常重试、启用超时和冲突恢复语义。
证据及已知限制见[实施记录](../../features/F_20261229_2228_extension-member-sync-stop.md)。
