---
id: B_20261229_2131_web-proxy-pump-drain
title: Web 代理隧道取消时转发任务仍占用连接
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py, tests/unit_tests/channel/test_web_proxy_revocation_gate.py]
designs: []
design_note: 修复单个隧道的退出路径，落实已有双向转发终止约定。
---

# 隧道退出时等待两个转发任务

2026-12-29，Refs #121。原有 [吊销规约 4.2e](../../specs/agentos/S_02_auth_revocation_subscription.md)
要求隧道结束时两个方向的转发任务随之结束，登记保留到代理结束。问题不限于开启吊销的部署。

## 现象与根因

`_handle_ws_proxy` 进入 `_proxy_ws` 后，两个协程分别借用浏览器和上游连接读写。
在 `69a7830fe`，父任务在 `asyncio.wait` 处被取消会跳过对未完成任务的处理，
直接退出上游上下文。单向发送失败时，原逻辑也只收集另一侧的结果，遗漏先完成任务的异常。
仅检查连接是否关闭或登记是否摘除，无法判断转发是否真正结束。

## 复现与回归

在 `tests/unit_tests/channel/test_web_proxy_revocation_gate.py` 运行 `-k tunnel_joins`。
用两个事件确认收发均已开始，在上游上下文退出时记录两个任务的完成数，再检查浏览器关闭、
运行时引用释放和登记摘除的顺序。测试自身最后回收残留任务，避免污染后续用例。

| 场景 | 原实现 | 本次实现 |
| --- | --- | --- |
| 父任务取消 | 上游退出时完成 0 个 | 完成 2 个，取消仍传给调用方 |
| 浏览器断连 | 完成 2 个 | 仍完成 2 个 |
| 发送异常 | 未取回先结束任务的异常 | 完成 2 个，调试日志只有异常类别，不含错误正文 |

不能依赖关闭连接唤醒正在等待另一端的协程。由创建任务的隧道负责清理，
决策和验证限制见 [实施记录](../../features/F_20261229_2131_web-proxy-pump-drain.md)。
