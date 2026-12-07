---
id: B_20261207_1444_team-pause-stream-scope
title: 团队暂停被拒或回包迟到时误撤接收流
type: B
author: Yoggaboomin
author_email: yutao131@huawei.com
modules: [agent_gateway/message_handler, agent_gateway/channel_manager/web]
files:
  - agent_gateway/message_handler/message_handler.py
  - agent_gateway/channel_manager/web/web_connect.py
  - tests/unit_tests/gateway/test_issue_5448_zombie_stream_terminal_frame.py
  - tests/unit_tests/gateway/test_web_connect_interrupt_synth.py
designs: []
design_note: 按任务中已确认的修复方案落实，沿用现有暂停事件与协议。
---

# 团队暂停被拒或回包迟到时误撤接收流

## 现象与根因

[JiuwenSwarm #7869](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7869) 的长稳记录中，AgentServer 因轮次不匹配拒绝暂停后，Gateway 仍撤掉接收流；另一次暂停等待期间进来的新请求也被一起撤掉。Gateway 将外层 `ok=true` 误作暂停成功，并在回包后按会话扫描流，而不是按发出暂停时的任务身份清理。前端还会提前收到默认成功的暂停事件。

## 修复决策

普通团队暂停只根据后端明确的业务结果撤流：`success` 必须为真，`work_stopped` 若存在也必须为真。发送前保存目标流的请求 ID 和任务对象，取消和回收时均核对对象身份。失败反馈不改运行态；新任务仍在运行时，抑制旧暂停的会话级成功与空闲事件。保留 #5448 的旧流收尾逻辑和旧版成功回包兼容。

## 验证

- 基线：Gateway `develop` 的 `ca73ffdd14dd685cf3be5612c45f4f1c6526b510`，macOS / Python 3.12，使用本仓锁定依赖。新增首批用例修复前 9 项失败，复现拒绝后丢流、新流被撤和 Web busy 状态误写。
- 修复后定向回归覆盖拒绝后仍转发输出、迟到回包、新任务复用请求 ID、出站处理期间新流进入、空闲幂等暂停及原有终态收尾。扩大到 AgentClient、Web 专家路由和真实本地 WebSocket 集成测试后，组合重跑 279 项通过；模型列表集成用例第一轮曾超时，基线和修复版单独重跑均通过。
- `uv build --wheel` 成功；从 wheel 安装后重新运行暂停和 Web 状态回归，27 项通过。原长稳环境的完整回放和 Swarm wheel 依赖升级随 Gateway 发布验证。
