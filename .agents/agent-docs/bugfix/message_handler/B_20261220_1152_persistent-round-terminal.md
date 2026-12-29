---
id: B_20261220_1152_persistent-round-terminal
title: 持久团队流第二轮结束状态被上一轮去重记录拦截
type: B
author: "wangxiaolong100"
author_email: "wangxiaolong100@huawei.com"
modules: [message_handler]
files:
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_message_handler_processing_status.py
  - tests/unit_tests/gateway/test_stream_round_terminal.py
designs: [D-20261217-0115-processing-status-dedup]
design_note: null
---

# 持久团队流第二轮未结束

## 现象与证据

团队任务完成，Web 仍转圈。复现序列：A 空闲 8、B 忙 9、A 忙 12、B 忙 13、A 空闲 15。!973 后同一请求 A 的第二次权威空闲被第一次的记录拦截。该机制已在队列复现，现场没有直接记录丢弃分支。

## 修复

同一会话、显式请求和投递作用域内，通过版本校验的实时忙态允许下一次终态。保留版本水位，不使用其他请求、快照、无版本或回放忙态重置。匹配的流同步清除上一轮的完成记录。被拒绝的帧不登记为已送入队列，避免误挡流结束补发。

## 回归

原 release/0.1.2 分支：Python 3.13 隔离运行 pytest --asyncio-mode=auto。修复前首批回归 6 失败；修复后 12 个文件 345 通过，慢连接 1013 用例在原版和修改版均失败。覆盖交错请求、多应用、同轮去重、Stream/Push 顺序和 EOF。未实测真实飞书、企业 SSE 或跨端共享；无版本续跑不推断新轮次。见 [状态去重规约](../../specs/message_handler/S_01_processing-status-dedup.md)。

## develop 迁移（2026-12-22）

基于 `e1d18e795` 迁移 !1087。仅投 Web 的帧仍由客户端处理去重，Web 团队广播带 `fan_out_targets` 时参与网关去重。为兼容旧渠道，尚无版本水位时允许无版本实时忙态重开；已有水位后不允许。ACP 初始化快照按主干固定为 `0.0.1`。

Python 3.14 隔离运行 8 个单测文件，322 通过，覆盖状态准入、跨轮 EOF、Push 与流交错、僵尸流、流取消、cron 推送、飞书卡片、版本水位和 ACP。未跑全量或真实渠道联调。
