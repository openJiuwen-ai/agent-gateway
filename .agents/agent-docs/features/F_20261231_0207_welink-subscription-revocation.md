---
id: F_20261231_0207_welink-subscription-revocation
title: WeLink 提及订阅按历史请求快照撤销
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/welink]
files: [agent_gateway/channel_manager/im_platforms/welink/welink_subscriptions.py, agent_gateway/channel_manager/im_platforms/welink/welink_poller.py, agent_gateway/channel_manager/im_platforms/welink/welink_reader.py, agent_gateway/channel_manager/im_platforms/welink/welink_connect.py, tests/unit_tests/gateway/test_welink_subscription_revocation.py]
designs: [D-20261231-0200-welink-subscription-revocation]
---

# WeLink 提及订阅按历史请求快照撤销

2026-12-31，基于 `8b1b408d1` 的独立变更。新决定只涉及群提及订阅；
[规约](../specs/channel_manager/S_05_welink-subscription-revocation.md)定义生效边界，
[故障记录](../bugfix/channel_manager/B_20261231_0207_welink-subscription-revocation.md)说明复现。

## 决策

共享 `WelinkReader` 与独立 `WelinkChannel.start` 不再分别提供列群和无条件撤销回调。
`WelinkPoller` 将同一份 `SubscriptionSnapshot` 传到历史响应处理；只有存储知道版本和
条件删除。原 `groups` 仍返回列表，待办复核重新取群。发现模式不使用订阅快照。
包未导出内部轮询构造参数；两个生产装配点同时迁移。

按方案 A 实施。原四值写法不能直接扩列。保留主表，触发器在插入冲突判定前显式删除
旧修订并插入新修订，避免外层 `OR IGNORE` 跳过刷新。自增序号在删空重建时不会复用。
群提及多一次版本更新，重复提及也要写盘，因此打开订阅库、初始化和登记由同一个
工作线程执行，成功后才投递。取消等待可能留下已开始的写入，不能视为撤回登记。

## 验证

Windows Python 3.11.18 和 3.14.0，真实临时 SQLite，模拟 CLI 与投递。用
`python -m pytest --no-cov -q -o log_cli=false` 运行：

- 仅在基线添加首批 `test_welink_subscription_revocation.py`：两版本各 4 失败、3 对照通过。
  新增快照清理和线程检查后，3.11 的同步登记中间版本 8 通过、1 项线程断言失败。
- 最终候选：`tests/unit_tests/gateway/` 下全部 `test_welink*.py`、`test_optional_channels_lifecycle.py`、
  `test_persistent_bindings.py`、`test_persistent_web_bindings.py`、`test_login_models_bounded.py`、
  `test_ag_ui_db_store.py` 和 `tests/unit_tests/extensions/test_runtime_state_lifecycle.py`，
  两版本各 379 通过，含新增 9 项。反向依赖守卫含测试，5 处存量、无新增。
- 3.11 的 SQLite 3.54.1 本地探针：100 个键轮流登记 1,000 次只保留 100 条当前修订，
  撤销一个后剩 99 条。一次群读取中版本上界是非相关子查询；条件删除按身份唯一索引
  查修订。未增加历史请求，未测线上延迟。

未连接真实 WeLink、AgentServer，未验证混跑旧轮询器的安全性。变更 SQLite 写法、绑定
过滤或轮询装配时，重新执行上述回归。
