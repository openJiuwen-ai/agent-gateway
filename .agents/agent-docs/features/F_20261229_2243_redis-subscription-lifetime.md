---
id: F_20261229_2243_redis-subscription-lifetime
title: 内置 Redis 客户端覆盖订阅全程的连接回收
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/redis]
files: [agent_gateway/extensions/redis/redis_client.py, tests/unit_tests/extensions/test_redis_subscription.py]
designs: []
design_note: 单一异步迭代器内配对资源的取得与释放，不改变接口、帧内容或重连决策。
---

# 内置 Redis 客户端覆盖订阅全程的连接回收

2026-12-29，Refs #121。[故障与复现](../bugfix/extensions/B_20261229_2243_redis-subscription-lifetime.md)。

## 边界与决策

Web 实时流离开后，Cron 桥接可以在等待 Redis 的任一阶段被取消。内置 `RedisClient.subscribe`
以最外层 `finally` 关闭创建的 PubSub，内层只在订阅成功后恢复普通读超时、尝试退订。
保留已有的普通清理错误日志和原始订阅异常、取消传播。只在监听循环退出时清理无法覆盖首次发送失败，
将退订和关闭顺序放在同一层也不能覆盖退订中断。

未修改桥接、重连退避、频道前缀、可选实现装配或帧过滤；无新增逐帧操作或首帧前网络请求。
本项与 Cron 的发布串行化、回放窗口过期是不同资源的管理问题。无对应订阅模块 spec，无公开契约变化。

## 验证

Windows / Python 3.14.0 / agent-core `386ec4188`。基线 `306231b8a` 与本次候选。
运行 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no`：

- `tests/unit_tests/extensions/test_redis_subscription.py` 在未改生产代码时 3 败 1 过，
  候选 4 过。覆盖最后订阅者断开、订阅与关闭双重失败、消息过滤、超时恢复及退订时取消。
- `tests/unit_tests/gateway/` 下的 `test_redis_keys.py`、全部 `test_cron*.py`、`test_ag_ui_assembly.py`、
  `test_app_web_handlers.py` 和 `tests/unit_tests/storage/test_ephemeral_contract.py`：
  基线 1116 过 1 败；候选加上述 4 项后 1120 过 1 败。两边均为
  `test_reload_ghost_remote_cancel_tracked_without_blocking_reload` 在 reload 返回时断言后台事件已置位失败，
  候选单独复跑亦失败，该用例不经过订阅客户端。
- 容量为 1 的真实客户端连接池与模拟传输对照见故障记录，覆盖正常监听与三种异常退出。

未运行全仓、真实 Redis 服务或企业集群。未承诺底层 `aclose()` 自身失败或再次被取消时仍可回收。
修改客户端、连接池版本或桥接取消方式时需重验。
