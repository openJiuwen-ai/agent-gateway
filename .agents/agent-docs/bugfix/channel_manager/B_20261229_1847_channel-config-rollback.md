---
id: B_20261229_1847_channel-config-rollback
title: 渠道保存失败覆盖并发成功的配置
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [agent_gateway/channel_manager/channel_manager.py, tests/unit_tests/gateway/test_channel_manager_config.py, tests/unit_tests/gateway/test_optional_channels_lifecycle.py]
designs: [D-20261229-1840-channel-config-rollback]
---

# 渠道保存失败覆盖并发成功的配置

## 现象与根因

在 `69a7830fe` 阻塞 Discord 保存回调，完成 Telegram 保存，再让 Discord 报错。
通过注册的 Web 方法读回 Telegram 得到空字典，尽管保存响应中 `enabled` 为真。
渠道管理器在等待重建期间允许别的写入，却在失败时用先前保存的整份字典覆盖了当前配置。
此时渠道可能仍在运行，下次无关配置变化却可能将其卸载。

## 决策与回归

按[设计](../../designs/active/D-20261229-1840-channel-config-rollback/design.md)由管理器逐段回滚。
只比较最新版本不能处理连续失败：前一次写入若已失败，后一次的回滚也必须跳过它。
不引入跨渠道锁，保留启动重试对版本的判断。规则见[规约](../../specs/channel_manager/S_02_channel-config-rollback.md)。

2026-12-29，基线 8 项定向失败在候选均通过，Web 读回与成功响应一致。
[实施记录](../../features/F_20261229_1847_channel-config-rollback.md)列出复现入口、替身与重验条件。
没有覆盖外部平台对请求的处理或持久化补偿。
