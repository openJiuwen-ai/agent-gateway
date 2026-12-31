---
id: F_20261230_2247_listener-extension-isolation
title: 共享端口监听测试隔离进程级扩展启动
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - tests/unit_tests/gateway/test_enterprise_link_mtls.py
designs: []
design_note: 单文件测试夹具修复，不改变生产代码、配置或通信契约。
---

# 共享端口监听测试隔离进程级扩展启动

## 实施与决定

2026-12-30，Refs #121。沿用[企业用户面 HTTP 角色规约](../specs/enterprise/S_02_user_plane_expert_http.md)
和已有探针关闭检查。此次只处理[首个连接超时](../bugfix/channel_manager/web/B_20261230_2247_listener-extension-isolation.md)，
不替代原有关闭行为。两个调用点将各自的 `monkeypatch` 传给测试上下文，只隔离当前渠道实例，
不替换 `WebChannel` 类或进程级扩展入口。保留真实启停、证书角色、错误绑定、无证书拒绝、
聊天流、升级拒绝和明文模式的双向关闭断言。强制 mTLS 场景标注 `integration` 和 `slow`，
仍在默认测试目录执行，不放宽等待或按平台跳过。

## 验证

- `2616fd3d5` 上应用本次测试差异，Windows、Python 3.11.18，
  `python -m pytest tests/unit_tests/gateway/test_enterprise_link_mtls.py --no-cov -q`：28 项通过。
  首项实际签发并加载证书、装配企业应用和访问本地监听，单次调用约 6 秒。
- 同版追加 Web 双协议、版本挂载、Uvicorn、监听生命周期、扩展鉴权和运行时生命周期、
  专家 HTTP 路由契约和企业路径冲突测试，共 9 文件 137 项通过。
- 在包含其他待审改动的隔离目录中，同顺序运行 WeLink、持久绑定、Runtime、登录、企业链路与可选渠道
  403 项。原组合两轮均只有首连接超时，仅叠加本次测试差异后 403 项全过。该结果不是本分支全量 CI。
- Python 3.14.0 使用原依赖 26 通过，2 项与主干一样报 `Missing Authority Key Identifier`。
  仅在独立依赖副本使用补齐证书标识的签发实现，严格校验下 28 项通过。未提交依赖变更。

本次不覆盖真实企业集群或第三方扩展与 mTLS 联调，不变更产品文档和现有规约。
