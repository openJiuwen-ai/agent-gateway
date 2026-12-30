---
id: B_20261231_0235_welink-history-admission
title: WeLink 最后一个有效绑定离开后仍请求群历史
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_poller.py
  - tests/unit_tests/gateway/test_welink_history_admission.py
designs: [D-20261231-0227-welink-history-admission]
---

# WeLink 最后一个有效绑定离开后仍请求群历史

## 复现与根因

2026-12-31，在 `8b1b408d1` 的 `scan()` 选中群后，工作线程读取订阅，事件循环调用
`WelinkRuntime.replace_channels` 移除或改绑唯一接收者，保留另一群在线。复核时没有有效目标，
但 `any()` 对空集的结果与全部已观察相同。模拟 CLI 返回助手回声时，从新 `CursorStore`
读到游标 10 变 11；返回 403 时，新 SQLite 连接查不到原订阅。

选群遍历活动字典还会因改绑中断。另一个时序是新助手补读遇 429 后离开，旧助手留下，
群级补读标记却仍使下次请求忽略游标。两者都与跨绑定变化复用身份或判断有关。

## 修复与证据

按关联设计将候选与当前读取资格分开。不能仅在投递时过滤，此时查询和副作用可能早已发生。
读取器在选群与复核时分别取绑定，复核显式处理空集；轮询器只执行本次判断。
限制与防错规则见[查询规约](../../specs/channel_manager/S_06_welink-history-admission.md)。

`python -m pytest tests/unit_tests/gateway/test_welink_history_admission.py --no-cov`，
Windows Python 3.11.18 与 3.14.0 的干净基线加测试均为 6 失败、4 对照通过，
本分支均为 10 通过。改绑发生在复核后、真实平台响应及既已删除的数据恢复不在证明范围内。
