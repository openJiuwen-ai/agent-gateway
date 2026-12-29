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

检视意见处理（MR !1319）：测试对 `_scheduled_tasks` 的私有访问按仓内约定补 `# noqa: SLF001`，用例改为按调度前后差集定位任务，不再依赖全局集合为空或 `next(iter(...))` 的取值顺序。宿主 loop 提前关闭时完成回调不会再触发，残留任务会被模块级集合一直持有；桥接层改为在下一次向运行中循环调度时丢弃这些已关闭 loop 的任务引用。已关闭 loop 上的任务无法再推进，丢弃引用不影响仍在等待它的调用方。

## 拒绝的方案

- 用 `WeakSet` 持有任务：弱引用正是原实现被回收的原因，与持有目的相反。
- 为测试在生产模块加只读访问器：生产接口不因测试需要扩面，私有访问沿用仓内 `# noqa: SLF001` 约定。
- 在桥接层监听 loop 关闭或增加 shutdown drain：桥接层没有进程生命周期所有者，仍由宿主 loop 决定取消与关闭顺序。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 回归前置 | 基线 `10d65190b39d842db9721083b503384737110609`，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_storage_async_bridge.py --no-cov -q` | 失败：缺少 `_scheduled_tasks`，证明测试命中旧行为 | 无 |
| 2026-12-25 / 桥接与配置仓储回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_storage_async_bridge.py tests/unit_tests/gateway/test_config_repository_order3.py --no-cov -q` | 通过 27 项 | 使用模拟持久化调度目标，不执行真实存储故障或进程强制退出 |
| 2026-12-25 / 差异检查 | 同一候选 | `git diff --check` | 通过 | 无 |
| 2026-12-25 / 检视修复前置 | MR head `ba987b4dc` 生产实现（无残留清理），Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_storage_async_bridge.py --no-cov -q` | 新增的已关闭 loop 用例失败：残留任务仍被持有；持有/释放用例通过 | 无 |
| 2026-12-25 / 检视修复回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_storage_async_bridge.py tests/unit_tests/gateway/test_config_repository_order3.py --no-cov -q` | 通过 28 项 | 未执行真实存储故障或进程强制退出 |

新增回归证明任务在异步写入完成前持续被持有，并在完成后释放；已关闭 loop 用例证明残留引用不会跨循环常驻。配置仓储回归证明 channel、logging、memory、permission 调度器在没有 loop 时继续同步完成，在运行 loop 中仍异步登记。

## 验证结论与遗留

- 已证明：当前 loop 中由桥接层派生的任务不会在完成前失去强引用；完成后不残留；已关闭 loop 的残留引用在下一次调度时被丢弃；既有同步/异步调度语义保持。
- 未覆盖：未强制制造垃圾回收或进程退出；桥接层不额外控制宿主 loop 的停机。
- 已知遗留：残留清理只发生在下一次向运行中循环调度时，进程内不再调度时残留引用保留到进程退出。调度任务仍遵循所属事件循环的取消和关闭规则。
