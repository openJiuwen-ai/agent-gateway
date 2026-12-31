---
id: S_06_welink-history-admission
title: WeLink 共享群历史查询规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_poller.py
---

# WeLink 共享群历史查询规约

最近一次修订：2026-12-31。适用于 `WelinkReader` 驱动的提及订阅轮询。
独立频道未传入判定回调时按游标查询；成员发现模式的补读规则独立。

## 身份与读取模式

候选列表仅决定轮转顺序。对未退避的选中群，读取器从该账号的 `MentionSubscriptions.targets`
取得订阅，再按运行时绑定视图中的凭据和助手 ID 匹配。观察键必须使用同一匹配频道的身份与群号。
`WelinkPoller.poll()` 每轮至多复核一个群，消费 `WelinkReader._history_mode` 的本次判定：

| 复核结果 | `HistoryMode` | 行为 |
| --- | --- | --- |
| 无匹配身份 | `SKIP` | 不查询、无历史页，不因此退避、撤订或推进游标。下一轮重新选群。 |
| 存在尚未完成首次观察的匹配身份 | `CATCH_UP` | 以空游标请求最新页。 |
| 有匹配身份且均已观察 | `INCREMENTAL` | 使用当前群游标；尚无游标则传空。 |

订阅读取异常不得当成允许查询。历史请求失败后按原有退避策略重试，重试时重新判断，
不可继承上一请求的补读决定。复核不冻结后续绑定，不取消已发请求，不代替投递时的身份检查。

依据：[实施记录](../../features/F_20261231_0235_welink-history-admission.md)、
[故障记录](../../bugfix/channel_manager/B_20261231_0235_welink-history-admission.md)。
回归入口：`tests/unit_tests/gateway/test_welink_history_admission.py`、`test_welink_mention_polling.py`。
