---
id: F_20261230_0941_web-recheck-lifetime
title: 主 WebSocket 连接负责终止共享的用户面复核
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - agent_gateway/channel_manager/web/web_connect.py
  - tests/unit_tests/channel/test_web_handshake_user_plane.py
designs: [D-20261230-0936-web-recheck-lifetime]
---

# 主 WebSocket 连接负责终止共享的用户面复核

2026-12-30，Refs #121。按[方案 A](../designs/active/D-20261230-0936-web-recheck-lifetime/design.md)
实施，无设计偏差。补充[用户面上行并发复核](F_20261205_1754_enterprise_user_plane_auth.md)的退出责任，
不替代[认证与准入规约 3.5](../specs/enterprise/S_01_user_plane_auth.md)。

## 实施

正常迭代结束仍给消息处理五秒宽限期。进入主连接清理时，先封闭本连接的复核入口并取消未完成的复核；
先前排队的消息和等待返回的消息均检查终止标记。保留单个等待者的取消隔离，注销路由及执行断连钩子后
等待被取消的复核退出。没有新增任务表或按消息维护等待者计数。每条带用户面身份的消息增加常量次标记判断，
其他连接不扫描；不改变握手、1008/1011、消息内容或已经交给业务的请求。

变基至 `2616fd3d5` 后沿用主仓统一的注册后清理入口。只注销本次登记的吊销引用，拒绝与已连接的
通知路径保持独立。取消复核后在内层 `finally` 最多等待一个消息宽限期，即使注销或断连通知抛错也会收尾。
超时则告警，渠道保留任务到完成并读取异常。双连接用例覆盖正常取消和延迟退出，旧结果均不得放行旧帧。
连接退出用例沿用握手测试的 `native_web_transport`，避免冷启动真实扩展宿主耗尽接收前的测试预算；
仍通过实际握手、适配器、消息循环和复核入口，未放宽超时。

## 验证

Windows、Python 3.14.0、agent-core `386ec418`、foundation `a359e1ea`，基线 `c231e388f`。
`python -m pytest --no-cov -q -o log_cli=false`，基线 558 通过、1 失败，候选 564 通过、1 失败。
`tests/unit_tests/` 下范围：

- `channel/test_{web_handshake_user_plane,web_revocation_gate,web_channel_ws_sessions,web_channel_dual_protocol,web_a4p_identity,base_ws_channel_outbound_queue}.py`；
- `gateway/test_{web_http_user_plane,enterprise_user_plane_entries,ag_ui_user_plane,web_connect_interrupt_synth,gateway_lazy_exports,application_assembly_contract}.py`；
- `enterprise/user_plane_auth`、`routing/test_base_ws_channel_{register,cancellation}.py`。

两侧仅 `test_slow_connection_overloads_alone_and_is_closed_with_1013` 失败：替身发出开始信号后、
记录帧之前就检查了 `fast.events`。基线单跑队列文件也复现。该用例直接调用广播，不通过用户面连接循环。
依赖守卫 `scripts/check_no_jiuwenswarm_import.py --include-tests` 两侧均有既有 6 处。
差异用例和独立实验见[故障记录](../bugfix/channel_manager/web/B_20261230_0941_web-recheck-lifetime.md)。
未跑全仓、真实身份中心及外部 Manager 库。若更换适配器复用策略或异步依赖不再响应取消，需重新验证。
