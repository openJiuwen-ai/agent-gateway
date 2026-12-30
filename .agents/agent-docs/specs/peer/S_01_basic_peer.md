---
id: S_01_basic_peer
title: 内置 OPA 基础通信与私有端口规约
type: S
author: simonkorl28
author_email: machuan6@huawei.com
modules: [agent_gateway/peer, agent_gateway/extensions]
files:
  - tests/unit_tests/peer/test_review_foundation.py
  - agent_gateway/peer/identity.py
  - agent_gateway/peer/connections.py
  - agent_gateway/extensions/sdk/__init__.py
  - agent_gateway/extensions/manager.py
  - agent_gateway/extensions/sdk/peer.py
  - agent_gateway/peer/bindings.py
  - agent_gateway/peer/basic/config.py
  - agent_gateway/peer/basic/application.py
  - tests/unit_tests/extensions/test_basic_peer.py
  - tests/unit_tests/extensions/test_peer_sdk.py
  - docs/zh/reference/peer-sdk.md
  - docs/en/reference/peer-sdk.md
---

# 内置 OPA 基础通信与私有端口规约

## 范围与启动

peer.mode 默认 auto。存在已启用的 OPA 应用或属于 opa 的绑定时，要求唯一应用成功注册。失败中止启动，不切换身份。否则，配置了 extensions.basic_peer 且未显式关闭时，由宿主直接启动私有端口。无配置时不监听。basic 要求配置完整，plugin 要求开启应用，disabled 禁用基础信箱，与显式 OPA 应用配置冲突时报错。其他协议不受影响。

内置信箱通过 create_private_port 创建私有提供者表，不覆盖插件注册。Gateway 负责启动、清理及关闭端口。配置示例见 [Peer SDK](../../../../docs/zh/reference/peer-sdk.md)。

## 两层认证

连接仅支持 WSS，校验 CA、连接目标、节点与证书指纹。消息按静态表匹配连接节点、域、身份、绑定版本和公钥，验签并拒绝重放。签名密钥与 TLS 密钥独立。仅接受 OPA 单轮文本子集和对应的回执。协议标识为 opa，传输保留 legacy-frame-v3 兼容格式。

## 本地接口

回环 HTTP API 要求独立 Bearer 令牌，拒绝带 Origin 或查询串的请求。应用显式收件并回复。受理表示对方已入队，队列、关联和去重状态仅存于内存。状态未知时不得自动改用其他通道。

## 发布入口与依赖完整性

`create_private_port()` 可调用的版本同时包含 `BindingCompiler`、内置提供者、`Exchange`、连接、路由、关联及驱动实现。基础组件阶段不提前暴露该工厂；不能以运行时导入错误代替端口装配。

扩展管理器启用 `BasicPeer` 的版本同时包含完整信箱、配置选择、编解码与静态信任；通用 Peer 装配可独立工作。各提交的内部导入和实际装配分别由 `tests/unit_tests/peer/`、`tests/integration/gateway/test_peer_wss_assembly.py` 与 `test_basic_peer_startup.py` 验证。

## 基础连接与信任边界

`NotPublished` 可从公开 SDK 导入。连接就绪仅能发布当前映射中、宿主和 socket 均未关闭且未就绪的连接；旧代次、关闭后或重复回调不改变连接事件、不重复通知。

TLS 必须配置非空的逐节点唯一指纹；未知节点、缺少证书或指纹不符均拒绝。重放窗口在容量检查前清理全部到期项，不依赖不同 TTL 的到期顺序，重复帧和窗口满分别报错。绑定校验、await 后身份复核、接收限额、取消和 socket 关闭由 `tests/unit_tests/peer/test_review_foundation.py` 覆盖。
