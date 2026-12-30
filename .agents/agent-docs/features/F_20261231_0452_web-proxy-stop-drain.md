---
id: F_20261231_0452_web-proxy-stop-drain
title: Web 代理撤销与停机等待被摘除的资源
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py, tests/unit_tests/channel/test_web_proxy_stop.py]
designs: [D-20261231-0442-web-proxy-stop-drain]
---

# Web 代理撤销与停机等待被摘除的资源

2026-12-31，Refs #121，基线 `8b1b408d1`。按[设计](../designs/active/D-20261231-0442-web-proxy-stop-drain/design.md)
修复[停机取消](../bugfix/channel_manager/B_20261231_0452_web-proxy-stop-drain.md)。
不替代现有代理挂载和 TLS 配置决策。资源退出契约见[监听规约](../specs/agentos/S_03_web_tls_listeners.md)。

## 实施及取舍

`reconcile` 和 `close_all` 在管理器写锁内把刚摘除的资源交给 `_stop_bindings`。
同一批监听并行停止。只有完整停机传入重试任务和会话关闭方法。
调用方取消只中断本次等待，不打断或重建已经开始的关闭操作。会话关闭失败仍可由后续停机重试。
不在请求、每帧转发或端口查询中加锁。代价是同一管理器其他写操作可能等到本批最慢监听停止；
若将来关闭路径需要重入管理器写锁，须改用锁外交接。

初稿将关闭逻辑移入管理器，单测通过，但 `test_listener_tls.py -k web_proxy_ports` 两项无法导入
`_stop_bindings`。最终保留独立入口和单参数调用，未改动 TLS 集成测试。无目标行为偏差。

## 验证与限制

Windows Python 3.11.18 与 3.14.0，`python -m pytest --no-cov -q -o log_cli=false`：

- V1 至 V3：`tests/unit_tests/channel/test_web_proxy_stop.py` 的十项在原生产模块上各十项失败，
  候选各十项通过。用事件控制监听、重试与会话退出，观察取消、异常、重复关闭、会话替换和地址复用顺序。
- V4：`tests/unit_tests` 下 `channel/test_web_proxy_*.py`、`channel/test_web_revocation_gate.py`、
  `gateway` 下 `test_web_proxy_router_startup.py`、`test_optional_channels_lifecycle.py`、
  `test_uvicorn_listener.py`、`test_gateway_listener_lifecycle.py`、`test_login_models_bounded.py`、
  `test_ag_ui_db_store.py`，`extensions` 下 `test_agentos_registry_watcher.py`、`test_runtime_state_lifecycle.py`，
  含上述十项共 383 项；`tests/integration/gateway` 下 `test_listener_tls.py` 和 `test_link_tls_clients.py`
  25 项，两版各 408 项通过。新增十项与六项历史失败混排十轮，各 160 次通过，未重复计入总数。
- 各用两个真实 Uvicorn 动态端口和两种 aiohttp 会话，分别在停机、注册撤销时做零次、一次和两次取消。
  等到两个监听均收到停止信号后分轮取消，返回即重绑端口并读取会话状态；各六个场景均符合预期。
  含测试的反向依赖守卫相对基线无新增。

未连接外部注册中心、ADX 或 AgentServer。未测进程强制终止或不返回的第三方关闭实现。
管理器锁序、监听超时或会话创建路径变化后应重验。
