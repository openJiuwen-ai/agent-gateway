---
id: F_20261230_1116_workspace-refresh-expiry
title: 工作区用量刷新按完成时间清理过期尝试
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - agent_gateway/channel_manager/web/web_method_register/workspace.py
  - tests/unit_tests/enterprise/workspace/test_workspace_usage_refresh.py
designs: []
design_note: 只优化单模块内部重试时间索引，既有退避、缓存和转发契约不变。
---

# 工作区用量刷新按完成时间清理过期尝试

Refs #121。企业版 `workspace.usage` 命中过期缓存后先回旧值，再调度后台刷新。
原实现检查同一身份的 30 秒退避前，先在事件循环上复制并遍历过去一小时的全部尝试，
即使最后没有发起请求也有这笔开销。用量缓存的业务过期时间与尝试记录保留时间相互独立。

## 决策与边界

`_refresh` 的 `finally` 是唯一写入点，按单调时钟记录完成时间，重复键移到队尾。
用一个 `OrderedDict` 同时支持三元组查询与按完成顺序清理，不再复制全表，也无需维护第二份队列。
保留时间固定，清理在第一条未过期记录处停止；恰好一小时保留、恰好 30 秒允许重试。
去重、创建失败、执行前取消和执行中取消沿用原分支。未按容量提前驱逐记录，否则可能提前重试。

代价是每个键多维护顺序信息；一次集中到期仍需处理全部到期键。依赖既有单事件循环内的同步更新，
不提供跨线程协调。若引入新写入方、可变保留期或可回退时钟，须重新验证顺序与清理边界。

## 验证

Windows / Python 3.14.0，2026-12-30，`2d97748fe` 与本项差异：

- `tests/unit_tests/enterprise/workspace/test_workspace_usage_refresh.py` 加入访问范围和续期边界用例后，
  原实现 8 过 1 败（读到无关记录），候选 9 过。`python -m pytest --no-cov -q -o log_cli=false`
  运行 `tests/unit_tests/` 下 `enterprise/workspace`、`enterprise/test_workspace_quota_usage.py`、
  `gateway/test_app_web_handlers.py`、`gateway/test_e2a_proxy{,_reconnect,_trace}.py`、
  `test_web_http.py` 和 `gateway/test_web_http_edition_mount.py`，共 742 项通过。
- 注册 `workspace.usage`，两侧使用相同计数映射、可控时钟、缓存及客户端替身。
  另有 0 / 1,000 / 10,000 条未过期尝试时，50 次退避查询遍历条数由 50 / 50,050 / 500,050
  变为 50 / 50 / 50，均无转发。第 51 次推进到 30 秒，均转发一次、回写 91 字节一次，
  51 次均返回相同的 70 字节缓存快照。计数只针对清理遍历，不代表整体耗时。
- 仓外单调时钟对照（随机种子 121）：16 个身份、3,000 步，包含成功、失败和执行中取消。
  逐步与全量过滤的参考字典比较是否调度、完成时间、回写和任务释放，2,804 次调度、
  1,423 次回写，均一致。含测试依赖守卫相对主仓快照新增 0。未跑全仓、真实集群或线上压测。
