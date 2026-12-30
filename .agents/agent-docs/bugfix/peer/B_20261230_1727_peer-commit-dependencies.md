---
id: B_20261230_1727_peer-commit-dependencies
title: Peer 拆分提交缺失延迟导入依赖的修复与回归
type: B
author: simonkorl28
author_email: machuan6@huawei.com
modules: [agent_gateway/peer, agent_gateway/extensions]
files:
  - agent_gateway/extensions/sdk/peer.py
  - agent_gateway/extensions/manager.py
  - agent_gateway/peer/bindings.py
  - tests/unit_tests/peer/test_foundation.py
  - tests/unit_tests/peer/test_private_port.py
  - tests/integration/gateway/test_peer_wss_assembly.py
  - tests/integration/gateway/test_basic_peer_startup.py
designs: []
design_note: 修正现有特性的提交依赖边界并补充回归，完整版本的公开契约和生产实现保持不变。
---

# Peer 拆分提交缺失延迟导入依赖的修复与回归

## 现象、根因与范围

原首提交 `0f72a4cce` 暴露了 `create_private_port()`，但 `bindings.py`、交换器和驱动装配依赖要到后续提交才齐备。直接调用该函数在参数校验前抛出 `ModuleNotFoundError: No module named 'agent_gateway.peer.bindings'`。新增的 `test_public_factory_reaches_binding_validation` 在该快照上复现失败。

源文件核对还发现原第三提交 `6018d146f` 的管理器会从 `peer.basic.application` 导入 `BasicPeer`，对应文件却到下一提交才加入。只验证最终分支和模块顶层导入不能证明每个中间提交可用。

## 修复决策与当前约束

1. 首提交仅提供 SDK 契约和连接、路由、信任基础；私有端口工厂延后到绑定编译器、交换器和认证 WSS 驱动齐备的同一提交。
2. 通用扩展装配提交只处理注册、绑定和生命周期，不引用基础信箱。编解码与静态信任独立成单元；完整信箱、配置选择和管理器启用逻辑在同一提交引入。
3. 完整版本的 `agent_gateway/` 与修复前完整分支逐文件一致；新增变更限于行为回归和本记录、已有 feature/spec。

未采用仅把导入失败包装为 `PeerBindingError` 的方案，因为它仍不能提供当时已暴露的装配能力。也未仅将 `bindings.py` 前移，因为它继续依赖交换器、连接管理与驱动。依赖完整性约束维护在 [S_01_basic_peer](../../specs/peer/S_01_basic_peer.md)。

## 回归证据（2026-12-30，Asia/Singapore）

Windows Python 3.12，使用本仓 `.venv`，设置 `PYTHONUTF8=1`；各单元均在仅含当前和先行提交的工作区运行，没有借用后续源码。

| 单元 | 覆盖与实际结果 |
|---|---|
| SDK 基础 | SDK 导出、函数体内相对/绝对内部导入、路由、关联、连接管理及原注册回归：21 项通过；扩展管理器/注册器/加载器的依赖检查另重跑 7 项通过 |
| 完整私有端口 | 实际调用公共工厂、参数校验、内置驱动选择、注入 sink/auth、发送和关闭：11 项通过 |
| 通用扩展装配 | SDK、注册、启停及真实本机 WSS 请求/响应、反向事件、错误指纹拒绝和端口释放：51 项通过 |
| OPA 编解码与静态信任 | 编解码、签名校验、重放和前述 Peer 回归：36 项通过 |
| 完整信箱 | 全部针对性回归、应用装配和通过真实管理器启动/关闭回环 API：112 项通过 |

测试命令使用 `python -m pytest`、`--asyncio-mode=auto`、`--no-cov`；临时目录与逐单元 JUnit XML 位于本机 `D:/OAP-design/.tmp/opa-peer-review/`，不提交证书、令牌和日志。

真实 WSS 用临时 CA 和证书、真实 `DirectWS` / `MutualTLS` / `Exchange`，消息协议和消息签名提供者是测试替身；它证明传输装配和 TLS 指纹边界，不代表真实 OPA 组织身份验收。基础信箱启动用临时本地密钥和令牌。未执行真实组织账号、模型或服务器构建。后续修改提交边界、依赖或启用配置时需重跑相应快照。

## 防错模式与资料同步

新增 `test_peer_internal_imports_include_available_lazy_dependencies` 检查 Peer、SDK 与管理器/注册器/加载器中的内部模块，包括函数体内延迟导入；工厂和管理器还须通过真实调用，源文件存在不能替代装配验证。既有 feature 保留历史验证，追加本次提交边界修订。无待修复的本次依赖缺失。
