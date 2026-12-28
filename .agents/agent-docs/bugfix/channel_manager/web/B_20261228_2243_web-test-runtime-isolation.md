---
id: B_20261228_2243_web-test-runtime-isolation
title: 直接连接单测意外启动扩展与本机 CLI 并间歇丢失 ping 响应
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - tests/unit_tests/channel/test_web_channel_dual_protocol.py
designs: []
design_note: 测试夹具限定原生协议场景，不改变通道启动或请求排空策略。
---

# 直接连接单测意外启动扩展与本机 CLI

## 现象与定位

`_QueueWebSocket` 返回一条请求即结束迭代，`WebChannel` 限时 5 秒等待在途处理器。首次 ping
经 `ensure_extensions` 触发进程级扩展装配，跟踪到 Core 事件总线注册内置处理器时导入检索组件。
冷启动时有过 `no ping response in []`，同一进程再次调用正常。即使通过，单独运行整份测试后
仍发现全局装配和本机 CLI；测试未运行与之配对的通道启停。不能用延长 ping 轮询来解决资源归属。
本次按[测试隔离决策](../../../features/F_20261228_2243_web-test-runtime-isolation.md)修正，不推断生产握手超时。

## 验证

- Windows / Python 3.14.0，`0165fd471`。分进程通过 `pytest.main` 运行
  `tests/unit_tests/channel/test_web_channel_dual_protocol.py`，两侧 16 通过；返回后基线的装配和 CLI
  均非空，候选均为空。预置装配哨兵并监测 `_build_assembly`，候选 16 通过，构建 0 次，原对象和
  配置加载函数均恢复。
- `pytest --no-cov -q -o log_cli=false`，上述文件与 `tests/unit_tests/gateway/extensions_v2/` 下
  `test_gateway_{transport_events,auth_points,request,extension_runtime_lifecycle}.py` 合跑 95 通过。
  另按顺序运行 `tests/unit_tests/` 下 `gateway/test_git_diff_watcher_{cleanup,files}.py`、
  `gateway/test_diff_watch_session_id_propagation.py`、双协议、`gateway/test_application_assembly_contract.py`、
  `gateway/test_e2a_proxy.py`、`gateway/test_app_web_handlers.py`，基线曾 490 通过、仅普通 ping 失败，
  候选 491 通过。两组有重叠，依赖守卫无新增命中。
- 未跑全仓或真实外部 AgentServer；若装配单例或配置读取入口变化，需复核测试前后的资源状态。
