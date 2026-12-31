---
id: F_20261231_0040_welink-poll-ownership
title: WeLink 订阅轮询由有效会话提交本地写入
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_poller.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_connect.py
  - tests/unit_tests/gateway/test_welink_poll_ownership.py
  - tests/unit_tests/gateway/test_welink_mention_polling.py
  - tests/unit_tests/gateway/test_welink_multi_runtime.py
  - tests/unit_tests/gateway/test_welink_reliability.py
designs: [D-20261231-0029-welink-poll-ownership]
---

# WeLink 订阅轮询由有效会话提交本地写入

## 实施与取舍

落实 [D-20261231-0029-welink-poll-ownership](../designs/active/D-20261231-0029-welink-poll-ownership/design.md)
方案 A，无方向偏差。这是 WeLink 内部的新决定，不替代其他渠道的停止语义。没有找到已有的轮询写入 spec。

- `WelinkPoller.read_registered` 仍负责选群、退避、查询和解析，但只返回消息、撤订或游标推进请求。
  `apply_update` 保留按群处理存储异常的语义。同步 `poll()` 仍应用请求并返回列表，发现模式不进入异步会话。
- `WelinkReader.scan` 与 `WelinkChannel._poll_loop` 各自通过独占的 `PollSession` 接收结果。
  共享读取器由运行时取消并等待；独立频道显式停止时还关闭本轮写入入口，避免旧轮询被重新启动的频道激活。
- 提交本地操作时复制任务上下文，用同一个执行器 Future 跟踪写入。取消只中断等待，不能取消写入；
  待其结束后传播首次取消。独立频道的待办替换也遵守该顺序。保留投递成功后提交消息游标的规则。
  直接等待整轮查询会受 CLI 超时影响；只在线程写入前查停止标志则无法覆盖检查与实际写入之间的切换。

## 验证及边界

2026-12-31，基线 `8b1b408d1` 与本次工作树，Windows、Python 3.11.18 和 3.14.0。
使用 `python -m pytest --no-cov`，下表数量为每个版本单独结果。

| 范围 | 结果 |
| --- | --- |
| V1 至 V4，`tests/unit_tests/gateway/test_welink_poll_ownership.py` | 仅把新测试加入基线：14 失败、3 通过。候选 17 通过，详见 [故障记录](../bugfix/channel_manager/B_20261231_0040_welink-poll-ownership.md)。 |
| `tests/unit_tests/gateway/` 下 `test_welink*.py`、`test_optional_channels_lifecycle.py`、`test_persistent_web_bindings.py`、`test_persistent_bindings.py`、`test_login_models_bounded.py`、`test_ag_ui_db_store.py` 及 `tests/unit_tests/extensions/test_runtime_state_lifecycle.py` | 含上述 17 项，合计 387 通过。 |

`scripts/check_no_jiuwenswarm_import.py --include-tests` 对照同一主干，5 处存量、0 新增。
检查了共享重建、独立停止、同步发现和待办恢复路径；未改变公开 API、配置、存储布局或外部依赖。
撤订或仅推进游标时多一次线程调度，不增加 CLI 调用。已提交的写入受线程池和本地存储延迟影响。
未连接真实 WeLink 或 AgentServer；不解决运行中换绑、跨进程共享目录或跨账号迁移。
变更轮询并发模型、退出顺序或持久化实现时需重跑 V1 至 V5。

## 2026-12-31 投递中停止的复查

首版 `1837616da` 在独立频道投递返回后无条件丢弃停止期间的结果，已处理的消息会残留在待办。
按设计补充的 V5，`PollSession.delivery` 从交给处理器到确认文件替换完毕只跟踪当前一条。
外部显式停止等这一条结束，不启动下一条；同任务直接调用停止时不等待自身。
这样不需要对整轮 CLI 加锁，但正在执行的处理器也会影响优雅停止的耗时。
默认装配使用共享读取器，不走这一段独立投递逻辑。

新增五个 V5 用例在首版双版本均失败。修正后按上表相同范围复验，两个版本各 392 通过，
其中轮询归属 22 项；此前 387 项的记录只对应首版。依赖守卫仍为 0 新增。
