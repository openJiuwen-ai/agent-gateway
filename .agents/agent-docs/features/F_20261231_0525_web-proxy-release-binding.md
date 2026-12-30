---
id: F_20261231_0525_web-proxy-release-binding
title: Web 代理按请求保存解析器和释放回调
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/protocol/web_proxy/web_proxy_connect.py
  - agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py
  - tests/unit_tests/channel/test_web_proxy_revocation_gate.py
  - tests/unit_tests/gateway/test_web_proxy_router_startup.py
designs: [D-20261231-0515-web-proxy-release-binding]
---

# Web 代理按请求保存解析器和释放回调

## 归属和代价

落实[设计 A](../designs/active/D-20261231-0515-web-proxy-release-binding/design.md)，无行为偏差。
`WebProxyMount` 仍负责装配和复位。`_forward_http`、`_proxy_ws`、`handle_3rdagent_web`
分别在解析前同步捕获 `_WebRuntimeBinding`。三个入口及事件流的 `close_stream` 都把它交给
`_release_web_runtime`。不包装解析器，保留追踪参数判断；不快照账户状态。释放优先级和限制见
[归还规约](../specs/channel_manager/S_05_web-proxy-release-binding.md)，
复现步骤见[故障记录](../bugfix/channel_manager/B_20261231_0525_web-proxy-release-binding.md)。

每次进入解析阶段增加一个不可变对象，持有两个回调引用，长连接可保留原扩展至退出。
无新增锁、后台任务、全局登记或逐帧操作。不改变公开 API、配置、错误响应或存储。
可独立回退，不需要数据迁移；回退后兼容路径重新受重配时序影响。

## 验证

2026-12-31，Windows，Python 3.11.18 和 3.14.0，pytest 9.1.1，基线 `8b1b408d1`。

- V1、V3：HTTP 解析过程中切换回调，验证原请求和下一请求分别归还、原先无回调不借用、
  专属回调优先、未取得端点不归还。隧道保留上游回复并归还原引用。控制方法在应答时停用代理，
  正常返回和取消均只归还一次。单测替换上游、认证、动态监听和注册中心配置。
- V2：在返回流式响应后清空回调，检查正常传完两块和 ASGI 第一次发送即取消两种情况。
  流退出前没有释放，退出后上游关闭、原回调及吊销摘除各一次。
- V4：另用真实 `WebChannel`、`WebProxyMount`、回环动态端口、托管路由及两个 `AgentManager`，
  以替身 ADX、已就绪实例和空注册中心配置运行控制方法。在应答写出时暂停，停用或改挂第二个
  扩展并为同名业务键取得新引用，再放行或取消。旧式及默认入口共八组，各版修复后旧计数均为 0，
  将最后活动时间置为过期后 `pop_if_idle` 成功；改挂组新计数仍为 1，单独归还后为 0。
  监听端口可重绑，检查无新增遗留任务。未接真实 ADX、etcd、IAM 或 AgentServer。

`python -m pytest --no-cov -q -o log_cli=false` 分组运行代理、吊销、可选渠道、应用装配、
注册监听、Runtime、登录和 AG-UI 测试，以及 `test_agentos_router.py`、`test_adx_trace_chain.py`
的 `-k 'web_endpoint or web_hold or web_proxy or web_probe or trace_chain'`。两版各 479 项单测通过。
新增 10 项与历史失败的 6 项另按十种顺序混排，两版各 160 次通过，不重复计数。
合跑 `test_listener_tls.py` 和 `test_link_tls_clients.py` 时，基线与候选两版均为 24 通过、
1 项原生 Web 鉴权握手超时（`test_web_listener_enforces_handshake_auth_over_wss`）；
该用例未进入代理解析路径。另在 `f7d1844e7` 的测试隔离副本上叠加本次四个 Python 文件，
两版同一组 426 项单测及 25 项集成测试均通过。该副本不计入独立分支成绩。
未调整超时或跳过该项，未跑全仓。
