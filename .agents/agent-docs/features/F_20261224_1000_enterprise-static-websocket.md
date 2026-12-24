---
id: F_20261224_1000_enterprise-static-websocket
title: 企业版固定地址直连复用 Static 编排
type: F
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [southbound/orchestration, southbound/orchestration/static]
files: [agent_gateway/southbound/orchestration/assembly.py, agent_gateway/southbound/orchestration/static/client.py, tests/integration/gateway/test_enterprise_static_network.py, tests/unit_tests/gateway/test_application_assembly_contract.py, tests/unit_tests/gateway/test_configured_agent_client_registration.py, tests/unit_tests/gateway/test_enterprise_static_dispatch.py, tests/unit_tests/gateway/test_runtime_client_assembly.py, tests/unit_tests/gateway/test_static_southbound_client.py]
designs: []
design_note: 按 GitCode 议题 477 已确认的第二阶段计划实施，复用第一阶段的预处理函数，未另建独立设计。
---

# 企业版固定地址直连复用 Static 编排

基于 `develop` 的 `4757accc0` 实施 [#477](https://gitcode.com/openJiuwen/agent-gateway/issues/477) 第二阶段。当前契约见[固定目标客户端规约](../specs/southbound/S_03_static-client.md)。

## 决策与边界

旧兼容类优先调用连接层的发送方法，绕过公共分发。直接换成原来的 Static 实现又会丢失企业专家包覆盖。保留 `websocket_factory`，在固定客户端上装配[前一阶段](F_20261223_1552_adx-websocket-connection.md)已有的企业预处理函数。固定装配使用已解析的部署版本，托管扩展没有部署画像时沿用环境判断。

企业直连的单次和流式请求现在各分发一次。业务扩展可提前终止默认发送。继续发送时，按路由身份处理最终信封。查询发生在调用传输层之前，按需重连失败时也可能已经查过包。保持旧类的公开导出和扩展兼容行为，未变更 ADX 或 Runtime 的实例管理。

## 验证

2026-12-24，候选代码与测试的 Git 树为 `6ddd93fe0`（添加文档前）。以下为定向验证，未运行全仓测试。

- 对照基线，企业直连回环能收发但公共分发为零。候选通过 `test_enterprise_static_network.py`，两个机器人复用一条本地 WebSocket，单次和流式各分发一次。数据库查询接口使用替身，服务端分别收到绑定值和空列表，流式返回三个分片。
- `test_enterprise_static_dispatch.py` 覆盖扩展禁用、放行、改写、接管和拒绝。改写参数不改变机器人身份。接管和拒绝时查询和发包均为零。另覆盖装配、个人版恢复、TLS、推送、重连、取消、扩展优先和 Runtime 启动失败。
- Python 3.11，运行上述用例及 ADX、AgentOS、Runtime、控制与传输、配置同步、E2A 代理相关回归，共 49 个文件。Windows 使用 `uv sync --frozen --extra test --offline`，1,199 项通过，5 项因符号链接权限失败，3 项同因跳过。基线单独复跑复现。Linux 测试机隔离加载配套依赖，1,207 项全部通过。
- 测试机企业版固定地址客户端连接临时启动的真实 AgentServer。企业服务端缺少支持的团队数据库，故服务端以个人版模式运行，绑定查询使用替身。只读 `session.list` 经单次、流式和 `MessageHandler` 复用一条连接，断开后再次请求重连成功。四次请求各分发、查询一次，未触发进程重启。未验证真实企业数据库或模型推理。
- 同一份代码经真实 ADX Ingress 和临时沙箱验证预热、单次、流式、重连及 `MessageHandler`，注册表使用内存替身，实例已清理。一体机服务切换后确认启动就绪、监听端口与未授权握手响应符合基线。
