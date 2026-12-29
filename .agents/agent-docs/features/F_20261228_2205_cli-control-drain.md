---
id: F_20261228_2205_cli-control-drain
title: 本机扩展管理入口先排空连接再等待关服
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/common]
files:
  - agent_gateway/common/extension_cli.py
  - tests/unit_tests/common/test_extension_cli.py
  - tests/integration/gateway/test_extension_cli_lifecycle.py
designs: []
design_note: 恢复 LocalControl 既有的关停宽限期，不改变命令、协议或配置。
---

# 本机扩展管理入口先排空连接再等待关服

2026-12-28，基于 `5a62756d4`，Refs #121。

## 决策

`shutdown_gateway_extensions` 持装配锁等待本机 CLI 退出，再关闭运行时。
`LocalControl` 负责停止监听、排空连接以及撤销自身发布的记录；安装处理器仍负责
[收回转发任务](F_20261225_1812_extension-forward-drain-ownership.md)，两者的生命周期不同。

停止监听后先给在途任务原有的 5 秒宽限期，仅取消剩余任务并中止对应写端，再等待任务与服务端连接释放。
不直接中止全部连接，以保留正常回执；不单靠任务取消，因为写端可能仍在等待缓冲区清空。
迟到的连接回调只关闭写端，不读取新请求。任务与写端共用一份登记，退出时即使等待写端被取消也移除登记。
每个 CLI 连接增加一次监听状态检查和一条写端引用；不扫描其他会话，不影响 Web 消息转发。

## 验证

Windows、Python 3.14.0，`python -m pytest --no-cov`。新增单测 2 项和回环集成 2 项均通过，
另跑扩展生命周期、握手、请求、管理同步、演示控制、检视回归、包管理和 E2A 代理三组单测，
280 通过、1 项因目录符号链接权限跳过。含测试的反向依赖守卫新增 0。
[故障记录](../bugfix/common/B_20261228_2205_cli-control-drain.md)包含生产宽限期与并发回环验证。

宽限期约束开始取消的时点，不保证拒绝响应取消的处理器能在 5 秒内结束；未联调真实 AgentServer，
未运行全仓。改变连接接入、写端关闭或安装取消流程后需复验。
