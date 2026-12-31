---
id: B_20261229_2344_team-store-startup-rollback
title: 团队共享库初始化失败后遗留工作线程和候选连接
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise/db]
files: [agent_gateway/enterprise/db/team_store_actor.py, tests/unit_tests/enterprise/test_team_store_startup.py, tests/unit_tests/enterprise/test_team_store_reconnect.py]
designs: [D-20261229-2336-team-store-startup-rollback]
---

# 团队共享库初始化失败后遗留工作线程和候选连接

## 现象与定位

2026-12-29 在 `306231b8a` 启用共享库路径，令 `_init()` 抛出连接错误。
连续三次调用 `get_team_store_actor()`，单例始终未发布，却留下三个仍在运行的线程和循环。
探针结束后人工停止这些循环。再对两种数据库替身注入建表错误，均未断开候选连接。
首次加入的连续失败和两种建表回归在原实现上均失败。

工厂仅在 `start()` 成功后保存实例，但线程先于连接启动。等待失败时，没有持有者负责
停止 `run_forever()`；建表异常也跳过了连接赋值，不能依赖已发布实例回收它。
超时只表示等待方放弃，驱动可能吞掉取消，故也不能把重试使用的字段交给旧任务写入。

## 修复与复验

按关联设计让每次尝试自己持有候选资源。在原循环取消并等待初始化，对迟到的连接执行断开，
再结束循环。初版在建表失败、断开已开始时收到超时会打断断开，新增用例观察到释放事件未触发；
改为保护并等待断开任务后，同一用例通过。断开异常时尝试释放引擎，保留建表错误。

`tests/unit_tests/enterprise/test_team_store_startup.py` 用独立的线程存活、循环关闭、
断开次数与执行循环、重试后实际 `call()` 结果作断言。8 项均通过。环境和扩大回归见
[实施记录](../../../features/F_20261229_2344_team-store-startup-rollback.md)。
适用范围仅为本模块的连接线程，不新增全仓规约。未验证真实驱动永久阻塞或网络故障，
也不回滚数据库已经提交的建表操作；更换驱动时需重新验证取消和断开行为。

## 2026-12-30 重连失败回归

CI 中已打印重连失败，但从 `caplog` 获取原始异常的断言失败。本地挂载仓库脱敏过滤器可复现：
过滤器把 traceback 写入 `exc_text` 并清空 `exc_info`。测试改用独立日志器后，仍验证失败候选
恰好断开一次、记录的是同一个连接异常、连接未发布，成功场景仍不得记录错误。重连文件 4 项通过。

后续 CI 在独立日志器下仍失败。先执行 `install_source_record_masking()` 再跑重连文件，
可复现 3 项通过、1 项失败：进程级记录工厂在日志器调用处理器前就已将异常渲染到
`exc_text`，两条错误日志的 `exc_info` 都为空，但两个重连任务的异常确实是同一个连接错误。
因此改在两个任务上分别检查异常对象身份，另检查本模块 ERROR 日志中有连接失败的异常文本。
不关闭脱敏，也不只匹配日志文案；用同文案的新异常替换原异常时，身份断言应当且确实失败。
