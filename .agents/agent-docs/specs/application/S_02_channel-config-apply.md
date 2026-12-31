---
id: S_02_channel-config-apply
title: 可选渠道配置回调与重试规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application]
files: [agent_gateway/application/optional_channels.py]
---

# 可选渠道配置回调与重试规约

最近修订：2026-12-31。[设计依据](../../designs/active/D-20261231-0806-channel-resave-after-cancel/design.md)
和[实施记录](../../features/F_20261231_0817_channel-resave-after-cancel.md)。

## 范围与归属

适用于同一事件循环内 `OptionalChannels.install()` 安装的运行期配置回调。
`ChannelManager` 维护[可见配置与版本](../channel_manager/S_02_channel-config-rollback.md)。
`OptionalChannels` 维护各族装配进度及实例。配置可见不表示装配已完成，装配返回也不表示监听已就绪。

## 回调与中断

1. `set_conf` 和 `set_config` 按原有检测顺序比较归一化的快照，按应用顺序执行。实际装配在族锁内
   读取最新配置，不能重放过期的实例或凭据。已完成的同值配置不重复应用，显式强制重启除外。
2. 等待工厂时取消，移除本次尚未注册的运行记录，调用所属清理钩子，向调用方传播取消。
   再次写入该族时仍须核对未完成的装配。按实例更新的族保留相同有效配置的实例，只补建缺失或已变化的键。
3. 同值写入遇到同族待定装配，等待该次尝试结束；已成功或已被新变更替代则不重复执行。
   取消等待者不取消装配方。其他族的局部写入不应等待一个仍在装配的未改动族。
4. 全量替换被取消后，未执行的删除在下一次回调仍须核对，缺段不同于空段。
   前序族中断时，归还本轮尚未轮到的同值重试版本，不能覆盖已被新保存接手的版本。
   未完成的显式重启请求交还管理器。普通异常按管理器规约处理。

不保证工厂在固定期限内返回；不新增后台重试，不补偿停止过程中的外部副作用。
启动期快照、自动退避、异步监听失败和[进程停机](S_01_application-shutdown.md)不属于运行期同值重试。

## 验证

见[渠道生命周期测试](../../../../tests/unit_tests/gateway/test_optional_channels_lifecycle.py)中的
`test_cancelled_*`、`test_overlapping_equal_config_does_not_remount_web_proxy` 及
[故障记录](../../bugfix/application/B_20261231_0817_channel-resave-after-cancel.md)。
