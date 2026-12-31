---
id: F_20261231_0010_welink-reader-identity
title: WeLink 共享与独立轮询统一检查读账号
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/welink]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_connect.py
  - tests/unit_tests/gateway/test_welink_mention_polling.py
designs: []
design_note: WeLink 内部轮询检查归位，不新增用户接口或变更协议、凭据及检查点格式。
---

# WeLink 共享与独立轮询统一检查读账号

2026-12-31，Refs #121。首次记录读取器登录检查的归属。见[错号复现](../bugfix/channel_manager/B_20261231_0010_welink-reader-identity.md)。

## 决策与范围

`WelinkReader.run` 与 `WelinkChannel._poll_loop` 分别保留自己的成功时间，
都用 `refresh_reader_auth` 检查查询历史的 CLI。共享读取器不再依赖第一个助手的私有方法，
也不再运行时反向导入频道。原 `welink_connect.auth_recheck_due` 导入路径仍可用。

CLI 在工作线程运行。非零退出、异常、未登录或识别的账号不符都清除成功时间，在下一轮重试。
沿用 `welink_connection_key` 的去空白和大小写归一化。与扫码登录一样，旧 CLI 仅确认登录时允许使用已声明账号，
不能据此证明外部账号身份。保留成功后 600 秒的复查周期，不在每条消息前启动子进程；
周期内外部更换凭据不会被立即发现。不修改实时提及、发送与回执核对、扫码流程或凭据落盘。

## 验证

Windows / Python 3.11.18、3.14.0，基线 `8b1b408d1`。运行 `python -m pytest --no-cov -q -o log_cli=false`，
选取 `tests/unit_tests/gateway/` 的 `test_welink*.py`、`test_optional_channels_lifecycle.py`、
`test_persistent_web_bindings.py`，两版本各 272 项通过。可控时钟验证成功后 599 秒不复查、
600 秒复查，失败后下一轮恢复。依赖守卫含测试，5 项存量、0 新增。

3.11 在单独进程用事件挂起模拟 CLI 检查，分别取消读取任务或清空频道视图再放行，
两次均未调用 `scan`，且读取器未加载 `welink_connect`。未连接真实 WeLink 或 AgentServer。
