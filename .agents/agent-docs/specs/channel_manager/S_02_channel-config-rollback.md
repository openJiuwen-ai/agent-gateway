---
id: S_02_channel-config-rollback
title: 渠道内存配置写入与回滚规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [agent_gateway/channel_manager/channel_manager.py]
---

# 渠道内存配置写入与回滚规约

最近一次修订：2026-12-29。[设计依据](../../designs/active/D-20261229-1840-channel-config-rollback/design.md)
及[实施记录](../../features/F_20261229_1847_channel-config-rollback.md)。

## 范围与归属

一个事件循环内，`ChannelManager` 管理单个实例的可见配置及各渠道的版本。
按顶层渠道键划分写入，不提供文件、数据库、渠道实例或嵌套对象修改的事务保证。

## 接口与不变量

1. `set_conf` 替换一段，`set_config` 替换整份配置。两者先发布再等待可选回调，回调仍接收完整字典。
   `commit_conf_snapshot` 合并指定段、返回新版本，不通知回调。`get_conf_section` 区分缺段与空段。
2. 对同一段，按发布顺序保留尚在等待或未被撤销的最后一次写入。整份替换中未列出的段视为删除。
   回调抛出 `Exception` 时仅排除该次写入；连续失败不能恢复另一个已失败值，也不能覆盖其他段的成功保存。
3. 普通异常原样传播，`set_conf` 仍将该渠道标记为待重启。取消传播而不撤销已发布的配置。
   回调结束后不再保留该次回滚权。可见值不代表渠道已就绪。
4. `get_conf_revision` 统计写入尝试，失败不回退。全量替换只递增替换前后可见键并集中的字符串键，
   因先前待定删除已不可见且仍未列出的键不额外计数。

## 验证入口

`test_channel_manager_config.py` 检查写入顺序、异常、取消、整份替换与版本。
`test_optional_channels_lifecycle.py::test_failed_channel_save_does_not_drop_another_active_channel`
检查真实装配回调的读回和实例状态。参见[故障记录](../../bugfix/channel_manager/B_20261229_1847_channel-config-rollback.md)。
