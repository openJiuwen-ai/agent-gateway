---
id: B_20261228_2205_cli-control-drain
title: 本机管理关停等待连接导致排空超时失效
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/common]
files:
  - agent_gateway/common/extension_cli.py
  - tests/unit_tests/common/test_extension_cli.py
  - tests/integration/gateway/test_extension_cli_lifecycle.py
designs: []
design_note: 修复内部监听与连接清理顺序，保留现有宽限期和授权边界。
---

# 本机管理关停等待连接导致排空超时失效

2026-12-28，在 Windows、Python 3.14.0 的 `5a62756d4` 上通过 `request` 向
`LocalControl` 发起回环查询，让处理器等待事件。调用 `close()` 后 5.30 秒仍有 1 个处理器，
未收到取消，直到主动放行才结束。此版本的 `Server.wait_closed()` 会等活动连接断开，
而连接在处理器退出时才关闭；原先的 5 秒等待和取消逻辑排在它之后，因此无法生效。

## 修复与复现

由持有连接的入口先执行[排空与超时收尾](../../features/F_20261228_2205_cli-control-drain.md)，
不缩短 AgentServer 业务超时。新增用例在原实现上正常回执通过，迟到接入、写端阻塞及超时排空失败。
修改后 `test_extension_cli.py` 和 `test_extension_cli_lifecycle.py` 均通过；超时分支仅在测试中将宽限期置零。

补充验证使用 `start_local_cli`、真实 TCP 和 E2A 代理，阻塞模拟客户端的安装请求。
保留默认宽限期，5.01 秒后关闭完成，转发已退出，活动处理器归零，环境记录撤销。
另以零宽限期关闭 22 个回环连接，16 个执行中、6 个排队，全部断开，无残留任务或未处理异常。
这些观测不证明远端安装回滚；真实写缓冲区阻塞由单测替身覆盖。
