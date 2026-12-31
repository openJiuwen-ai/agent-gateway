---
id: F_20261230_2150_welink-login-retirement
title: WeLink 只接受当前扫码进程的登录结果
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_login.py
  - tests/unit_tests/gateway/test_welink_login.py
  - tests/unit_tests/gateway/test_persistent_web_bindings.py
designs: []
design_note: 单模块恢复扫码取消语义，沿用现有接口和持久化行为。
---

# WeLink 只接受当前扫码进程的登录结果

## 实施与依据

2026-12-30，基于 `2616fd3d5`。本次新记录仅涉及 reader 登录管理器。无独立登录 spec，
依据 [Web API](../../../docs/zh/reference/gateway-web-api.md) 的 `channel.welink.login_start`
和 `login_status` 以及既有扫码用例。同账号复用、账号校验、最多两次自动换码和成功后自动保存不变。
[故障记录](../bugfix/channel_manager/B_20261230_2150_welink-login-retirement.md) 记录触发过程和实际副作用。

管理器串行登记同一 agent 的登录，取消和结果提交使用同一把会话锁。移除独立停止标志，
换码先解除旧进程并清空旧输出，只有当前进程能提交结果；不再从刷新入口重复解析旧二维码。
读线程在进程退出后统一核验认证状态。未能交给读线程的进程由启动方限时回收。
没有在 CLI 请求期间持锁，也没有将进程判断放进 Web 持久化流程。

## 验证与限制

Windows，生产文件 Git blob `a656eb1a8`。路径均相对 `tests/unit_tests/gateway/`。

| 验证 | 结果 |
| --- | --- |
| Python 3.11.18、3.14.0，`pytest --no-cov` 运行 `test_welink*.py`、`test_persistent_web_bindings.py`、`test_persistent_bindings.py` | 各 185 通过 |
| 两版用 `--keep-duplicates` 重复 `test_welink_login.py` 和 Web 的 `test_welink_replaced_qr_cannot_save_a_late_login` | 各 9 项 20 轮，分别 180 通过 |
| 3.11.18，替换命令为本地 Python 子进程，模拟认证结果，实际读取管道和等待退出 | 取消、重试上限、已扫码失败不重试、脱敏、成功及无认证状态均符合预期；7 个子进程已回收，管道已关闭 |

没有接入真实 WeLink 或 AgentServer。未变更助手登录、已完成会话的并发保存与历史会话保留策略。
CLI 输出、进程归属、重试策略或 Web 自动保存入口改变时需重验，包括旧会话不产生落盘副作用。
