---
id: B_20261228_1546_xiaoyi-processing-final
title: 小艺处理中快照提前关闭 A2A 任务
type: B
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
modules:
  - agent_gateway/channel_manager/im_platforms/xiaoyi
files:
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_utils/formatter.py
  - tests/unit_tests/gateway/test_xiaoyi_team_delivery.py
designs: []
design_note: 复用现有整轮结束判定，局部纠正事件分类。
---

# 小艺处理中快照提前关闭 A2A 任务

## 现象与证据

JiuwenSwarm #9146 的平台预览测试在 15:41:05 开始，平台记录耗时 2.085 秒，无正文。
同一请求在 15:41:07 出现三次 is_processing=true、is_complete=true 的状态，
15:41:18.642 才有带完整正文的 chat.final，随后空闲状态收尾。平台没有逐帧回执。

## 根因与修复

处理状态漏过状态分支，正文路径把快照的 is_complete 当成任务结束并发出空白 artifact。
处理中只发 working，空闲且 complete 才能由状态结束，复用已有清理。已结束的入站任务跳过迟到状态。
Team 保留持有任务的整轮收尾，工具状态不关闭任务。

## 离线回归与限制

初版在 4ec9dda72 和修复工作树上用相同的六个小艺测试文件和 test_join_validation.py 对照。
基线 64 通过、3 失败，修复后 67 通过。仅模拟 WebSocket 发送端，解析两层 JSON。
35 帧回放中 final 从第 2、3、4、35 帧变为仅第 35 帧；另覆盖显式正文结束后的迟到状态和双成员 Team。
补充等待用户输入、无正文、多个正文段和错误或取消后的迟到状态测试。等待输入时保持任务打开。

本分支基线的三个新增帧序列测试均失败，修复并补充边界用例后上述七个测试文件共 71 项通过。

## 联调范围

初版修复在平台预览和正式版小艺真机单轮对话均显示完整正文。两条目标分支的移植只做离线回归。
未验证双通道投递或真机 Team 场景。平台没有逐帧回执，帧序号取自离线回放。

## 会话复用回归

首次评审后复现旧任务的空闲事件关闭同一会话新任务的问题。记录每个会话当前的入站任务 ID，在转发处理状态和异步清理时校验归属。覆盖旧映射保留、移除和发送过程中开始下一轮三种情况。

二次复审复现无请求 ID 时终态丢失、Team 旧状态关闭新任务。入站统一回退到会话 ID，Team 对当前收件人的显式平台标识校验归属，无平台标识时沿用已有路由。错误路径单独断言错误正文已终结，迟到通知不增加帧。

复用会话收到上一轮正文、错误或取消时也要保护当前轮缓存。取消仅应答原任务，清理心跳前后复核任务归属。

普通 Team 任务发送终结正文或收到整轮空闲后释放会话、超时和路由，不补空白终结帧。所有 Team 事件在投递前核对当前收件人的显式任务标识，保活发送后不得写回已替换或已释放的路由。
