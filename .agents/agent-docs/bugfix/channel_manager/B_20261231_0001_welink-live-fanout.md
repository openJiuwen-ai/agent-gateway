---
id: B_20261231_0001_welink-live-fanout
title: WeLink 分发群消息时仍调用热更新前的助手实例
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/welink]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - tests/unit_tests/gateway/test_welink_multi_runtime.py
designs: []
design_note: 恢复共享读取器对当前绑定和原待办身份的既有约束，不改变配置或存档。
---

# WeLink 分发群消息时仍调用热更新前的助手实例

## 复现与根因

`WelinkReader.scan` 依次向 A、B 分发消息 10。A 的入站回调中调用
`WelinkRuntime.replace_channels`，模拟 B 解绑、改绑或同一助手更换实例后运行时更新视图。
在 `8b1b408d1` 上，三种情况下旧 B 的回调都会收到消息，第四种带重启撤订的场景也在重启前出现同一错误。
观察点是 Gateway 的入站回调，不据此认定外部服务已接收。

局部更新保留共享读取器，运行时原地更新 `channel_view`。原实现却在等待 A 前用 `_eligible`
复制了实例映射。A 返回后，B 的身份检查和调用都落在旧对象上，检查通过不能证明该实例仍有效。

## 修复与回归

待办记录接收者身份，不持有实例。每次即将投递时查询当前视图，检查原助手及本次群订阅。
只比较凭据不能区分改绑，按旧实例是否相同决定丢弃又会漏掉同一助手的正常轮换。
详见[实施记录](../../features/F_20261231_0001_welink-live-fanout.md)。

Windows / Python 3.11.18、3.14.0，运行 `test_welink_multi_runtime.py` 中的
`test_fanout_resolves_next_channel_after_binding_reload`，两版本基线各 4 项失败，修正后各 4 项通过。
同一助手轮换后返回 `RETRYABLE` 时，磁盘待办只剩 B，游标仍是 9。重启后只重试 B；
若已撤订、仅其他助手用相同凭据订阅，则跳过 B。两种情况最终待办清空、游标为 10。
改变绑定更新方式、订阅键或重放逻辑时须重验。
