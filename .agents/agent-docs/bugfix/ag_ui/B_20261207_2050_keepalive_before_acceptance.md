---
id: B_20261207_2050_keepalive_before_acceptance
title: AG-UI 受理确认前心跳被误判为业务事件
type: B
author: Yukuan Jia
author_email: jiayukuan@huawei.com
modules: [agent_gateway/channel_manager/protocol/ag_ui]
files:
  - agent_gateway/channel_manager/protocol/ag_ui/http.py
  - tests/unit_tests/gateway/test_ag_ui.py
designs: []
design_note: 单模块协议流过滤缺陷修复，不改变 AG-UI 公共请求或事件契约。
---

# AG-UI 受理确认前心跳被误判为业务事件

## 现象与影响

AgentServer 在准备执行期间可能先发送 `{"event_type": "keepalive"}`。AG-UI 路由在收到 `execution.status` 的 `accepted` 状态前，将所有非空载荷视为业务事件并返回 `HOST_PROTOCOL_ERROR`，导致合法请求以 `RUN_ERROR` 结束。普通消息路径已有心跳过滤，AG-UI 直接转发流的路径未过滤。

## 关联设计与当前契约

本修复没有独立设计，依据 `.agents/agent-docs/specs/ag_ui/S_01_http_ingress.md` 的 AG-UI HTTP 入口规约及现有路由行为测试。`execution.status` 的受理确认仍是业务事件转发前的必要条件。

## 根因与修复决策

受理检查位于 AG-UI 流循环中，`keepalive` 没有像普通消息路径那样在业务载荷判断前被丢弃。路由现在在受理状态处理后、非空载荷检查前跳过 `event_type=keepalive`，其他受理前载荷仍保持失败闭合。

## 回归证据与适用范围

- 候选为 Gateway `b7399f4ea68bab0c2610562377c7fa9c93fe88cc` 加本次工作区变更。验证环境为 macOS 和 Python 3.12.12。
- `tests/unit_tests/gateway/test_ag_ui.py` 的 86 项用例全部通过。
- 新增 `test_keepalive_before_acceptance_is_ignored`，通过真实 `POST /api/ag-ui/run` 入口验证心跳先到、随后受理和完成事件时返回 `RUN_FINISHED`，且不触发取消。
- 既有 `test_output_without_acceptance_fact_fails_closed` 继续验证受理前的真实业务事件返回 `HOST_PROTOCOL_ERROR`。
- 未执行 JiuwenSwarm 仓依赖升级、远端合并或真实跨仓请求重放。

## 防错模式与资料同步

本次过滤与已有普通消息路径保持一致，仅在 AG-UI 入口补齐控制事件过滤。回归测试固定心跳与业务事件的边界，未新增全局规则。

## 遗留与后续

Gateway 修复合入后，JiuwenSwarm 需要升级 `agent-gateway` 依赖至包含该修复的提交。真实跨仓验证待下游依赖更新后执行。
