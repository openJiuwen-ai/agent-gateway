---
id: B_20261230_2150_welink-login-retirement
title: WeLink 换号后旧扫码结果仍会保存共享登录
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_login.py
  - tests/unit_tests/gateway/test_welink_login.py
  - tests/unit_tests/gateway/test_persistent_web_bindings.py
designs: []
design_note: 修复同一登录管理器内的取消竞争，不改变 Web 契约或凭据格式。
---

# WeLink 换号后旧扫码结果仍会保存共享登录

## 现象与影响

通过同一个同事的 `channel.welink.login_start` 开始账号 A 的扫码，在 A 的
`login_status` 已运行 `auth status`、尚未返回时启动 B，再让 A 返回认证成功。
在 `2616fd3d5`，A 先变为 `cancelled`，随即被旧查询改写为 `success`。通过注册的
Web 处理器离线复现时，A 触发查询、绑定两次请求，暂存标记进入 `shared-reader`，`saved` 为真。
这与 [Web API](../../../../docs/zh/reference/gateway-web-api.md) 中成功后自动保存的行为直接相关。

## 根因与修复决策

`_stopped` 仅能阻止部分退出回调。刷新、登录前检查、进程启动和输出读取仍能写入旧会话；
自动换码还会复用同一会话，单看 `pending` 不足以判断查询属于哪次扫码。
在会话锁内检查状态和进程身份再提交结果，取消时先撤销进程归属。CLI 调用与进程终止在锁外执行。
不在 Web 层重新判断账号，避免漏掉同账号换码和后台读线程。

## 回归证据

2026-12-30，Windows / Python 3.11.18，干净基线加载本次 9 个新用例，9 个均失败。
修复后旧查询返回 `cancelled`，无绑定请求、无共享目录、配置仍为空；B 的查询正常保存，
共享目录的标记及运行配置均指向 B。启动晚到的子进程由启动方回收，已交给读线程的子进程仍由读线程回收。
并发顺序由事件控制，不以固定延时判断结果。完整范围及未覆盖项见
[实施记录](../../features/F_20261230_2150_welink-login-retirement.md)。
