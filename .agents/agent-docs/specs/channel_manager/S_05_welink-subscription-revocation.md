---
id: S_05_welink-subscription-revocation
title: WeLink 群提及订阅与撤销规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/welink]
files: [agent_gateway/channel_manager/im_platforms/welink/welink_subscriptions.py, agent_gateway/channel_manager/im_platforms/welink/welink_poller.py, agent_gateway/channel_manager/im_platforms/welink/welink_reader.py, agent_gateway/channel_manager/im_platforms/welink/welink_connect.py]
---

# WeLink 群提及订阅与撤销规约

最近一次修订：2026-12-31。[实施记录](../../features/F_20261231_0207_welink-subscription-revocation.md)
及[故障记录](../../bugfix/channel_manager/B_20261231_0207_welink-subscription-revocation.md)。
仅适用于共享读取器和独立频道按提及订阅的轮询，不定义成员发现或投递确认。

- I-1：读者目录中的 `mention-subscriptions.sqlite3` 是订阅依据。键为大小写折叠的读者
  账号、凭据、助手、群。群提及在投递前完成登记，每次成功提交均刷新该身份；
  不为私聊、`p2p:` 群或空凭据、助手、群登记。写失败不投递，事务回滚不刷新。
  已提交登记不因后续处理失败回滚。取消等待不保证撤回已提交给工作线程的写入。
- I-2：`MentionSubscriptions.snapshot` 在同一次读取中确定符合当前凭据与助手绑定的
  有序去重群及可撤销范围。快照相互独立，不跨历史调用持有数据库连接。快照只可
  撤销自己列出的群；待办投递前的订阅检查使用新读取的绑定和登记。
- I-3：历史返回数值或文本 `403` 时，不投递该页、不推进游标。撤销操作只删除该账号
  该群在快照之后未再登记的身份，含未绑定的旧身份。版本判断与删除在同一条语句中
  生效。无论先提交新登记还是先执行旧撤销，新登记均保留，删空重登也不例外。
  新一次查询仍可撤销这些登记。限流和传输失败不撤销；撤销失败按原轮询错误路径退避。

旧四列订阅无需重写；没有修订记录的旧行视作早于快照。新存储初始化后，
旧版四值 `INSERT OR IGNORE` 同样刷新登记。每个已刷新身份至多保留一条当前修订，
删除订阅时同步清理。不保证旧版本执行无条件撤销、运行中替换数据库或外部改表时的行为。

验证入口：`tests/unit_tests/gateway/test_welink_subscription_revocation.py` 与
`tests/unit_tests/gateway/test_welink_mention_polling.py`。
