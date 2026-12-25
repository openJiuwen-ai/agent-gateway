---
id: S_01_async-bridge
title: 同步存储调用桥接规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [storage]
files: [agent_gateway/storage/async_bridge.py]
---

# 同步存储调用桥接规约

## 线程与任务边界

- `run_awaitable()` 在没有运行中事件循环时使用 `asyncio.run()` 阻塞完成；已有循环时在临时线程中运行并等待结果。
- `schedule_awaitable()` 在没有运行中循环时保持阻塞完成；当前循环存在时把协程作为后台任务提交给该循环。
- 当前循环中的后台任务在完成前由桥接模块保留强引用，完成后自动移除，避免事件循环弱引用导致持久化写入被中途回收。
- 宿主 loop 已关闭的任务无法再推进，桥接模块在下一次向运行中循环调度时丢弃这些引用，不让集合跨循环常驻。
- 桥接模块不拥有进程停机顺序，不额外等待这些任务；loop 自身的关闭与取消语义保持不变。

## 验证入口

- `tests/unit_tests/gateway/test_storage_async_bridge.py` 覆盖运行中任务的持有与完成释放，以及宿主 loop 关闭后的引用丢弃。
- `tests/unit_tests/gateway/test_config_repository_order3.py` 覆盖配置调度器在有无运行循环时的行为。
