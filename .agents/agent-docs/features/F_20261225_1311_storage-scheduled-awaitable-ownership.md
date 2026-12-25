---
id: F_20261225_1311_storage-scheduled-awaitable-ownership
title: 存储桥接调度任务所有权
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [storage]
files: [agent_gateway/storage/async_bridge.py, tests/unit_tests/gateway/test_storage_async_bridge.py]
designs: []
design_note: 单个共享桥接入口的引用生命周期修复，不改变线程模型、调用接口或持久化格式，因此无需独立设计。
---

# 存储桥接调度任务所有权

## 关联依据

- 规约：[同步存储调用桥接规约](../specs/storage/S_01_async-bridge.md)。
- 日期：2026-12-25。
- 实际实施范围：`schedule_awaitable()` 在当前事件循环创建的任务由桥接模块持有，完成后移除。

## 背景与决策

配置 channel、logging、memory 和 permission 的同步写回入口都通过 `schedule_awaitable()` 把持久化协程提交到正在运行的循环。原实现只调用 `loop.create_task()`：事件循环对任务只保留弱引用，调用方又在提交后立即返回，运行中的写入可能因没有强引用被回收。

桥接模块现在把任务加入 `_scheduled_tasks`，并通过完成回调自行移除。没有运行循环的路径继续调用 `run_awaitable()` 并阻塞到写入完成，不需要登记。

没有在各配置包装器中各保存一份集合：四个调用方需要保证的是同一个调度事实，集中到桥接入口才能避免新增调用者继续遗漏。没有增加全局 shutdown drain：桥接层是函数入口，没有进程生命周期所有者；强引用负责提交后的可达性，循环关闭与任务取消仍沿用宿主的既有处理。没有改为同步阻塞：当前 loop 内的调用方依赖非阻塞调度，改回阻塞会改变接口时序。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 回归前置 | 基线 `10d65190b39d842db9721083b503384737110609`，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_storage_async_bridge.py --no-cov -q` | 失败：缺少 `_scheduled_tasks`，证明测试命中旧行为 | 无 |
| 2026-12-25 / 桥接与配置仓储回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_storage_async_bridge.py tests/unit_tests/gateway/test_config_repository_order3.py --no-cov -q` | 通过 27 项 | 使用模拟持久化调度目标，不执行真实存储故障或进程强制退出 |
| 2026-12-25 / 差异检查 | 同一候选 | `git diff --check` | 通过 | 无 |

新增回归证明任务在异步写入完成前持续被持有，并在完成后释放。配置仓储回归证明 channel、logging、memory、permission 调度器在没有 loop 时继续同步完成，在运行 loop 中仍异步登记。

## 验证结论与遗留

- 已证明：当前 loop 中由桥接层派生的任务不会在完成前失去强引用；完成后不残留；既有同步/异步调度语义保持。
- 未覆盖：未强制制造垃圾回收或进程退出；桥接层不额外控制宿主 loop 的停机。
- 已知遗留：无。调度任务仍遵循所属事件循环的取消和关闭规则。
