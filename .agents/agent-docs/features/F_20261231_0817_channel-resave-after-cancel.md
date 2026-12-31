---
id: F_20261231_0817_channel-resave-after-cancel
title: 可选渠道区分配置发布与装配完成
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files:
  - agent_gateway/application/optional_channels.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
designs: [D-20261231-0806-channel-resave-after-cancel]
---

# 可选渠道区分配置发布与装配完成

2026-12-31，Refs #121，基线 `8b1b408d1`。
按 [D-20261231-0806-channel-resave-after-cancel](../designs/active/D-20261231-0806-channel-resave-after-cancel/design.md)
落实[配置回调规约](../specs/application/S_02_channel-config-apply.md)。

## 决策与范围

`OptionalChannels` 在首个等待前登记本批变更，每个待应用族只保留已观察版本和结束事件。
结束事件唤醒等待者，标记是否仍存在决定是否接手；认领后重置事件，其他等待者继续等待。
成功按标记身份移除，迟到的完成不能清除新变更。中断的缺段不依赖版本递增。
工厂取消只收回仍属于自己的占位；同值重写复用族锁内的最新配置及按键比较，不强制重启正常实例。

保留[分派顺序](F_20261223_1715_channel-config-dispatch.md)、专用装配入口、预热时机与管理器的
[回滚规则](../specs/channel_manager/S_02_channel-config-rollback.md)。不修改启动重试、配置格式、公开 API 或转发路径。
设计细化了同值等待，未新增定时重试或全局锁。见[故障与反例](../bugfix/application/B_20261231_0817_channel-resave-after-cancel.md)。

## 验证与限制

Windows、Python 3.11.18 和 3.14.0，`PYTHONUTF8=1`，`python -m pytest --no-cov -q -o log_cli=false`。
主干十个相关 UT 文件各 338 通过。开发中扩大到 58 个相关 UT 文件，各 1,737 通过、1 跳过
（Windows 缺少创建符号链接的权限）。此批尚未包含最后的连续取消与多等待者调整。
反向依赖守卫含测试对照主干存量 5 处，无新增。

最终版本在两个环境分别验证：

- `tests/unit_tests/gateway/` 的可选渠道、应用停机、网关停机、运行记录、配置管理、装配、
  渠道目录、登录和 AG-UI 存储，加 `extensions/test_runtime_state_lifecycle.py`，各 347 通过。
  新增 9 项，含连续两次取消、三个并发保存与 Web Proxy 同值等待。与 6 个历史失败节点
  （Runtime 3、登录 2、AG-UI 1）按十种顺序混排，每版 150 次通过。
- `st_test/testcases_gateway/test_gateway_optional_channels_lifecycle.py` 各 1 通过，验证网关子进程启停顺序。
- 仓外通过实际模块加载、真实配置类和管理器重放普通飞书、企业飞书和小艺两个保存入口，
  取消后六种场景均只补建 B，A 的停止次数为零。正常对照未重复构造，普通导入异常后单段保存仍强制重启。

使用替身渠道与可控工厂；未连接外部 IM 账号、真实 AgentServer 或企业集群。
