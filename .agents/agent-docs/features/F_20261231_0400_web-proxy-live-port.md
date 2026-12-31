---
id: F_20261231_0400_web-proxy-live-port
title: 第三方 Web 查询在预热后复核当前挂载端口
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py, tests/unit_tests/channel/test_web_proxy_channel.py]
designs: [D-20261231-0355-web-proxy-live-port]
---

# 第三方 Web 查询在预热后复核当前挂载端口

2026-12-31，Refs #121。按 `D-20261231-0355-web-proxy-live-port` 方案 A 实施，无方案偏差。
承接[渠道挂载约定](F_20261221_1052_channel-mount-declarations.md)，不改变 watcher 和监听器的启停顺序。

## 实施

移除查询路径的 `_manager_for`。生产中仅 `WebProxyMount._start` 构造并向通道写入端口管理器。
`_live_web_port` 在预热前检查监听，在成功或创建中响应前复核同一挂载。预热只依赖用户、类型和协议，
因此同一管理器内可直接采用该类型的新端口，无需持锁等待沙箱。更换挂载时不借用新管理器的监听表。
成功取得的租约仍在 `finally` 中释放。每次预热多一次本地表查询，HTTP 请求和 WS 帧转发路径不变。
错误边界见[动态端口通告](../specs/agentos/S_03_web_tls_listeners.md#动态端口通告)。

## 验证

`8b1b408d1` 与本次差异，Windows、Python 3.11.18 和 3.14.0，使用 `python -m pytest --no-cov -q -o log_cli=false`。

- V1 至 V3：[故障复现和负向对照](../bugfix/channel_manager/B_20261231_0400_web-proxy-live-port.md)覆盖首批 14 项；
  另加解析器缺失、空结果及异常 3 项。3.11 原有 295 项通过；加入 17 项后，两版各 312 项通过，
  包括 `channel/test_web_proxy_*.py` 及 `gateway` 下的应用装配契约、可选渠道生命周期和 Web 代理启动测试。
  `extensions/test_agentos_router.py -k 'web_endpoint or web_proxy_release'` 两版各 12 项通过。
- V4：3.11 通过注册入口和本地真实监听器验证端口转移与关闭后查询。两版单独复跑
  `tests/integration/gateway/test_listener_tls.py` 和 `test_link_tls_clients.py` 各 25 项通过。
  首次两版均有原生 Web WSS 鉴权握手超时，3.11 第二次仍超时；干净基线 3.11 同样超时、3.14 通过。
  使用 !1545 的隔离夹具与测试、确认加载本次生产模块后，两版各 25 项通过，不计作本分支独立通过。
- `check_no_jiuwenswarm_import.py --include-tests` 相对既有基线新增 0 处。

使用可控解析器，未接外部 etcd 或 AgentServer。若改为复用同一管理器重挂载、预热开始依赖北向端口，
或更改发送前的等待点，需重新验证挂载身份、端口归属与释放时机。
