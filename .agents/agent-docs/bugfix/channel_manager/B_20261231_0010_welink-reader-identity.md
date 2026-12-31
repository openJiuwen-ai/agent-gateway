---
id: B_20261231_0010_welink-reader-identity
title: WeLink 轮询在 CLI 明确返回其他账号时仍读取历史和重放待办
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/welink]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_connect.py
  - tests/unit_tests/gateway/test_welink_mention_polling.py
designs: []
design_note: 轮询复用既有读账号约束，保留扫码流程、状态解析、缓存间隔和存档格式。
---

# WeLink 读账号不匹配仍触发轮询

## 复现与定位

配置读账号 `reader` 并登记群订阅，让模拟 CLI 返回已登录的 `other`。
在 `8b1b408d1` 上，独立频道仍读了群历史。给共享读取器和频道配置同一个错号 CLI，
首次检查后已有待办被投递、文件变为 `[]`，还生成了游标。另用不同的探针区分两个 CLI：
共享读取器只检查第一个助手的 CLI，未检查自己查询历史用的实例。正常装配下二者通常指向同一目录。

`WelinkChannel._logged_in` 丢弃 `parse_auth_status` 解析出的账号，两个轮询循环都把登录成功视作账号一致。
这与扫码时 `_accept_login` 对已知账号的检查不一致。只换用共享读取器自己的 CLI 仍会忽略错号；
只在查询历史前检查则漏掉不需要查询的待办重放。

## 修复与回归

按[实施记录](../../features/F_20261231_0010_welink-reader-identity.md)在两条轮询入口统一检查。
Windows / Python 3.11.18 和 3.14.0，`test_welink_mention_polling.py` 的
`test_polling_checks_the_history_cli_and_retries_mismatched_accounts` 两种模式及
`test_shared_reader_keeps_pending_until_the_configured_account_returns` 在基线各 3 项失败，修正后均通过。
错号时待办文件逐字节不变、不写游标；恢复后仅投递一次，游标为 10，不重复查询历史。
这是模拟 CLI 的本地复现，不是外部账号访问记录。更换 CLI 输出格式、登录策略或轮询入口时需重验。
