---
id: B_20261231_0207_welink-subscription-revocation
title: WeLink 旧群历史拒绝会删除查询期间的新提及
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/welink]
files: [agent_gateway/channel_manager/im_platforms/welink/welink_subscriptions.py, agent_gateway/channel_manager/im_platforms/welink/welink_poller.py, agent_gateway/channel_manager/im_platforms/welink/welink_connect.py, agent_gateway/channel_manager/im_platforms/welink/welink_reader.py, tests/unit_tests/gateway/test_welink_subscription_revocation.py]
designs: [D-20261231-0200-welink-subscription-revocation]
---

# WeLink 旧群历史拒绝会删除查询期间的新提及

## 现场和根因

`8b1b408d1` 上，读者订阅群 g 的 A、C。用事件暂停 `WelinkReader.scan` 发出的历史查询，
通过 `_on_mention` 再提及 A、首次提及 B。两个处理器均已接受；放行后返回 403，
独立连接读到空集合，重启读取器也不再查 g。整个过程中未停止频道。

旧轮询把查询开始前看到的群名交给按账号和群无条件删除的回调。只比较身份集合
也无法识别 A 的再次登记。按设计将撤销绑定到该次查询读到的版本上界，
用单条条件删除代替查完再删；不在等待 CLI 时阻挡写入。

## 回归

`test_welink_subscription_revocation.py` 在 Windows 3.11、3.14 复现共享、独立、
旧写法及删空后重登四类丢失。修复后保留 A、B，清除 C 和未刷新的离线订阅；
重启再次查 g，新的 403 能正常撤销。回滚的登记不能阻止正常撤销，429 不撤订。
测试使用真实数据库，不依赖真实平台账号。

防错要求见[规约 I-2、I-3](../../specs/channel_manager/S_05_welink-subscription-revocation.md)，
执行条件与限制见[实施记录](../../features/F_20261231_0207_welink-subscription-revocation.md)。
旧版无条件删除仍不受新快照限制；不能恢复升级前已经丢失的订阅。
