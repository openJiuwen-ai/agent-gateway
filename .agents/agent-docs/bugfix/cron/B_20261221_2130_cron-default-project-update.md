---
id: B_20261221_2130_cron-default-project-update
title: 默认项目下的定时任务编辑后无法保存
type: B
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules:
  - agent_gateway/cron
files:
  - agent_gateway/cron/controller.py
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
  - tests/unit_tests/gateway/test_cron_controller_project_binding.py
designs: []
design_note: 修复默认项目回传时的校验错误，沿用既有接口和存储格式。
---

# 默认项目下的定时任务编辑后无法保存

[Issue #466](https://gitcode.com/openJiuwen/agent-gateway/issues/466)

## 触发条件与修复

编辑名称时，工作台会回传 `project_id="default"` 和 `work_mode="work"`。
Web 入口跳过默认项目的远端解析，控制器却对所有项目字段要求远端验证标记，导致保存返回 `BAD_REQUEST`。

更新时区分省略项目字段和主动清空项目。前者保留绑定，后者按有效模式选取默认编号。
具体项目和非空目录仍需目标 AgentServer 解析。详见 [Web API §8.1.5](../../../../docs/zh/reference/gateway-web-api.md#815-cronjobupdate)。

## 回归验证

基于 `60de51fc6` 运行定时任务相关单测，655 项通过。
从 Web 入口离线回放 6 次脱敏更新，在内存模拟的 etcd 上逐次读回名称、项目和模式，结果均符合预期，未调用远端项目解析。
另验证切换具体项目、仅改名、清空绑定、回传代码模式默认项目，只有切换到具体项目时调用了一次模拟解析。未连接真实集群。

## 检视后复查

创建任务和带内部验证标记的更新曾保留与默认编号冲突的模式。例如提交 `default_code` 和 `work`，
再从工作台编辑同一任务，保存的模式会从 `work` 变为 `code`。现按 AgentServer 的定时任务规则，
创建和编辑均以显式默认编号决定模式，具体项目仍使用 AgentServer 的解析结果。

在 `f5c1ad61a` 基础上修复后，定时任务及 Web、TUI 相关测试 710 项通过。
使用临时文件存储验证两种内部标记状态下的默认项目切换，重新读取并核对改名、清空编号和清空目录后的绑定。
另从 Web 入口回放冲突输入，默认项目未请求 AgentServer，非空目录调用了一次模拟解析。
