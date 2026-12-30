---
id: B_20261231_0130_welink-history-scope
title: WeLink 查询中新增助手被增量误记为已观察
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_poller.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - tests/unit_tests/gateway/test_welink_history_scope.py
designs: [D-20261231-0120-welink-history-scope]
---

# WeLink 查询中新增助手被增量误记为已观察

共享群游标是 10，已有助手 A 已完成首次观察。在查 10 之后的消息时，B 新订阅、
恢复启用或接替同凭据上的旧助手。主干将所有返回页都放在 `last_page`，而读取器
用查询后的资格安排补读。空增量也会写入 B 的观察记录，重启不再补读；非空增量
会把 B 的首次可见时间设到消息 11，并向 B 再投一次普通消息 11。

按 [D-20261231-0120-welink-history-scope](../../designs/active/D-20261231-0120-welink-history-scope/design.md)
以实际查询是否带游标区分页。只改空页判断会漏掉非空增量；只拦补读也会让普通
投递先建立错误边界。两者必须共用同一轮计划。该限制属于 WeLink 共享读取器，
不推广到其他渠道。实现、适用范围与重验条件见[实施记录](../../features/F_20261231_0130_welink-history-scope.md)。

## 复现及回归

2026-12-31 Windows Python 3.11.18、3.14.0，运行
`python -m pytest tests/unit_tests/gateway/test_welink_history_scope.py --no-cov`。
在 `8b1b408d1` 上仅加入此文件，两版各 6 失败、2 对照通过；修复后两版各 8 通过。

- V1/V2：同一读取器先无游标读消息 9，再用事件阻塞增量查询并切换资格。放行后
  仅 A 可收到普通消息 11，空增量不投递；复读 JSON，游标分别为 11 或 10，观察
  记录不含 B。通过同一 SQLite 和检查点重建读取器，B 无游标补读从 9 开始，首次
  可见时间为 `2026-01-01T00:00:09+00:00`，A 不重放。
- V3：上轮历史不复用，助手回声 12 不投递，随后按 12 查增量。429 不记完成；
  成功的空最近页记完成，此后消息 11 是普通事件。既有提及轮询测试覆盖未订阅群。
- V4：处理器返回可重试时，检查 `fanout-pending.json` 仍有目标且无已读记录。
  重启后在没有 CLI 的情况下重试，接受后才写观察记录并清空待办。

测试用模拟 CLI，不保证窗口外历史、旧错误记录的修复或服务端权限回溯。
