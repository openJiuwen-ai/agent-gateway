---
id: B_20261228_2254_runtime-affinity-owner
title: 断开后缓冲的团队延迟帧重新启动 Runtime 保活
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/orchestration/delegated]
files:
  - agent_gateway/southbound/orchestration/delegated/client.py
  - tests/unit_tests/extensions/test_runtime_state_lifecycle.py
designs: []
design_note: 单模块修复已结束的保活引用仍能申请团队占用的问题，不改变 SSE 交付。
---

# 断开后缓冲的团队延迟帧重新启动 Runtime 保活

## 现象与根因

通过 `RuntimeRoutedAgentClient.send_request_stream` 读出首帧后断开客户端，旧 HTTP 响应可能还有已解析到
本地缓冲区的帧。继续读到 `chat.processing_status_deferred` 时，原逻辑按会话重新申请引用，未校验本流
原有引用是否已撤销。此时即使 `server_ready` 为假，仍会重启周期任务；若重连后同键已有新流，
旧帧还会占用新流的引用。另一路是未启用推送时，路由返回前客户端已经断开，首次获取保活仍能创建任务。

## 对照证据

- `0165fd471` 上运行 `test_runtime_state_lifecycle.py` 的新增用例，断开、同键重连两例均留下旧帧申请的
  `_busy_holds["s1"]`，路由中断开一例在读到延迟帧时仍有两个保活引用。修复后旧帧照常交付但不能申请占用，
  新流自己的延迟帧仍能持有一个引用，收到释放调用后归零。
- Windows、Python 3.14.0，本机 HTTP 回环使用真实 Runtime 路由客户端、扩展 HTTP 客户端和 E2A 编解码，
  准入为替身，模拟 Manager 与 Pod。将 `chat.delta` 和延迟帧放入同一个 SSE 响应；读首帧后断开，再读完响应。
  设保活间隔 100 ms，等第二次 touch 或至多 450 ms。两版均路由一次、发往 Pod 一次并按序收到两帧；
  基线收到两次 touch，残留一项团队占用和一个周期任务；候选只收到收尾 touch，二者均为空。
  不断开时两版均收到第二次 touch，显式释放后任务归零。这是生命周期对照，不是线上性能数据。

修复决策与适用范围见 [F_20261228_2254_runtime-affinity-owner](../../features/F_20261228_2254_runtime-affinity-owner.md)。

## 2026-12-30 测试回归

`2616fd3d5` 上，断开、同键重连和路由中断开三例在设置 `instance._route.route` 时即抛出
`AttributeError`，未执行到保活断言。客户端不再持有 `_route`，构造时注入的路由客户端仍负责
路由与 touch。直接使用注入的替身后，同一文件从 18 项通过、3 项失败恢复到 21 项通过；
保留旧帧交付、新旧引用隔离和收尾 touch 的断言。
