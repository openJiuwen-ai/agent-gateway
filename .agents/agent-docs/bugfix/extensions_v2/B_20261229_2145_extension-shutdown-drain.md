---
id: B_20261229_2145_extension-shutdown-drain
title: 关闭本机 CLI 失败或停机被取消后丢失扩展运行时
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2]
files: [agent_gateway/extensions_v2/assembly.py, tests/unit_tests/gateway/extensions_v2/test_gateway_extension_runtime_lifecycle.py]
designs: [D-20261229-2144-extension-shutdown-drain]
---

# 停机中断后已摘除的运行时无人关闭

2026-12-29，Refs #121。问题发生在成功安装之后，不是[初始化回滚](B_20261228_2133_extension-install-rollback.md)。

## 复现与根因

`69a7830fe`，调用 `init_gateway_extensions` 启动临时目录中的真实运行时，替换本机 CLI，
令其 `close()` 抛出 `OSError`。连续两次调用 `shutdown_gateway_extensions()`：
全局装配为空，原运行时 `_closed` 仍为假、`_data_store_bound` 仍为真，内部仍有 7 个内置处理器 ID。

装配层取走两个引用后才等待 CLI，异常跳过后续关闭。此时全局变量不再指向旧实例，
重试无法补偿。直接取消等待中的停机任务也会中止所等待的关闭协程。不能从单例为空推断资源已释放。

## 修复与证据

依照 [停机设计](../../designs/active/D-20261229-2144-extension-shutdown-drain/design.md)，
取走资源后等每一步结束再报告失败；不在失败后查找当前单例，避免错关新实例。
`test_gateway_extension_runtime_lifecycle.py` 的 6 个新增场景套用到原实现：
CLI 失败、两处等待时重复取消、CLI 与运行时双失败共 4 项失败；未装 CLI 与等锁取消通过。
候选全部通过。事件控制等待，核对锁范围、首次取消、异常类别、替代对象和真实运行时的绑定状态。
验证边界见[实施记录](../../features/F_20261229_2148_extension-shutdown-drain.md)。
