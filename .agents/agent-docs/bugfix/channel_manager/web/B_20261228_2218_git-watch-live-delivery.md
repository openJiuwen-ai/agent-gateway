---
id: B_20261228_2218_git-watch-live-delivery
title: Git 共享轮询在退订后仍向旧订阅推送
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/git_diff_watcher.py
  - tests/unit_tests/gateway/test_git_diff_watcher_cleanup.py
designs: []
design_note: 修正注册表内部对已清理订阅的使用，不改变 /ws/git 协议或轮询策略。
---

# Git 共享轮询在退订后仍向旧订阅推送

## 现象与根因

同一项目有两个订阅。状态获取器等待期间，`project.git.diff_unwatch` 已回复 `cancelled: true`，
注册表也已移除该订阅，但另一条订阅仍需要项目轮询。`_compute_and_push_remote` 继续使用等待前的
对象，向旧会话发起额外查询并推送变化。发送摘要或列表时断连、错误广播中途清理也会留下旧对象。

## 处理与验证

在注册表内复核实例，不让无关订阅承受整组取消，也不让通用发送层解释 Git 订阅状态。
实施边界见 [Git 差异订阅清理](../../../features/F_20261223_1722_git-watch-cleanup.md)。

- Windows / Python 3.14.0，`5a62756d4` 加新用例，项目查询、会话查询、摘要推送、列表推送、
  错误广播五个清理时点均复现。候选执行 `tests/unit_tests/` 下
  `gateway/test_git_diff_watcher_{cleanup,files}.py`、`gateway/test_diff_watch_session_id_propagation.py`、
  `channel/test_web_channel_dual_protocol.py`、`gateway/test_application_assembly_contract.py`、
  `gateway/test_e2a_proxy.py`、`gateway/test_app_web_handlers.py`，496 项通过，依赖守卫无新增命中。
- 本机 WebSocket 接入 `WebChannel.handle_connection`，使用实际装配的轮询获取器和 E2A 代理、
  模拟 AgentServer 客户端。在同一连接订阅两个会话，阻塞项目查询，收到退订确认后再返回变化。
  相同基线 Web 代码仍查旧会话并收到两条摘要；候选只查保留会话且仅收到其摘要。
  最后一个订阅退出后，两侧订阅数和轮询任务表均归零。
- 未联调外部 AgentServer，未覆盖更改订阅来源与在途查询的先后关系。若发送入口或共享轮询的
  等待点改变，需复测清理后新发起的查询和投递，不把已在发送中的帧计为新投递。
