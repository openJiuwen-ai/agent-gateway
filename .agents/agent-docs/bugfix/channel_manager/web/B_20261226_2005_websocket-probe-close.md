---
id: B_20261226_2005_websocket-probe-close
title: 共享端口测试的 WebSocket 探针未发送关闭帧
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - tests/unit_tests/gateway/test_enterprise_link_mtls.py
designs: []
design_note: 仅修正本地监听测试替身的连接生命周期，不修改 Web 渠道和企业链路策略。
---

# 共享端口测试的 WebSocket 探针未发送关闭帧

## 现象与影响

`test_web_channel_keeps_http_and_websocket_without_mtls` 在企业版关闭 mTLS、个人版默认和强制配置、
AgentOS 默认配置下均已通过 HTTP 断言并收到 `connected`，但客户端退出连接时报告
`sent 1000 (OK); no close frame received`。这四项失败不涉及证书握手。

## 根因与修复决策

测试替换了 `_serve_channel_websocket`，因此接收握手的探针也要负责结束连接。原探针发完一条文本便返回，
客户端发起关闭时底层连接可能已经断开。现在探针主动发送关闭帧，客户端在超时范围内等待关闭并检查状态码为
`1000`。保留原有消息、HTTP 状态和就绪检查，不忽略连接异常。

## 回归证据与适用范围

- Windows、Python 3.14.0，本地真实监听。`test_enterprise_link_mtls.py`、`test_web_channel_dual_protocol.py`
  和 `test_web_http_edition_mount.py` 共 48 项，基线 `0aca99c8d` 通过 42 项、失败 6 项；修复后通过 46 项、失败 2 项。
- 在独立测试进程为探针注入关闭码 `1011`，四项均在关闭码断言处失败。调整探针或监听器后应继续验证双向关闭。
- 强制 mTLS 共享端口及 Runtime 身份绑定两项仍报 `Missing Authority Key Identifier`。本次未改证书签发或校验，
  未验证部署环境。
