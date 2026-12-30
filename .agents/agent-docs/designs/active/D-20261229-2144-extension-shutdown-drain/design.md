---
id: D-20261229-2144-extension-shutdown-drain
title: 扩展装配停机时完整收回本轮资源
slug: extension-shutdown-drain
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-29
updated: 2026-12-29
approved-date: 2026-12-29
domain: extensions
modules: [extensions_v2]
scope: 已发布的 Gateway 扩展装配、可选本机管理入口与运行时的退出顺序
type: D
files: []
---

# 扩展装配停机时完整收回本轮资源

## 背景与边界

`WebChannel._shutdown_extensions` 在调用停机入口前撤销本渠道的安装标记。
`extensions_v2/assembly.py` 又会先摘除装配和本机命令行管理入口（CLI），再依次关闭 CLI 和运行时。
若前一步失败或等待被取消，运行时失去收尾者；第二次停机找不到它。运行时关闭本身也有多个等待点。

本项只负责让已摘除的资源各自完成一次关闭尝试，遵循
[运行时规约第 9 节](../../../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)
的单例和停机约束。不更改通道、包加载、CLI 内部的连接排空、协议、磁盘格式或逐帧行为。
与[安装失败回滚](../../../features/F_20261228_2133_extension-install-rollback.md)共用等待机制，
不替代其降级策略；[CLI 连接排空](../../../features/F_20261228_2205_cli-control-drain.md)继续负责监听与在途请求。

## 方案与取舍

采用 A：只在取得资源后保护关闭操作，记住调用方首次取消，等两个阶段结束再通知调用方。
不选 B（仅在 `finally` 调用运行时关闭）：它不能阻止再次取消打断清理，且第二个异常可覆盖首个错误。
不把整个停机入口扔到后台，否则等待锁期间已取消的请求仍可能摘走后来安装的实例。

```mermaid
sequenceDiagram
    participant W as WebChannel
    participant A as 装配层
    participant C as 旧 CLI
    participant R as 旧运行时
    W->>A: shutdown_gateway_extensions()
    A->>A: 取得锁，摘除本轮两个引用
    A->>C: 如存在，等待 close()
    C-->>A: 完成或失败
    A->>A: 释放锁，允许另一次安装
    A->>R: 如存在，等待 shutdown()
    R-->>A: 完成或失败
    A-->>W: 首次取消、首个错误或正常返回
```

## 详细设计

`async def shutdown_gateway_extensions() -> None` 保持签名。获取锁前取消无副作用。锁内从全局变量
一次性取走两个引用并置空；后续只访问本次局部引用。停机期间不扩大锁的覆盖范围，
也不等待下一代实例。空引用对应的步骤跳过，重复调用不再次关闭旧对象。

将安装回滚的等待循环提取为 `assembly.py` 内部函数
`async def _wait_for_close(operation: Awaitable[None], cancelled: asyncio.CancelledError | None = None) -> tuple[BaseException | None, asyncio.CancelledError | None]`。
由一个受保护的等待对象持有操作；重复取消只更新首次取消记录，继续等待同一操作。
返回操作自身的错误和调用方的取消，调用点分别决定传播策略。安装回滚仍记录关闭错误并优先传播原取消。
正常停机任何阶段失败都不跳过下一阶段。调用方取消优先；否则按 CLI、运行时顺序传播首个错误，
其他错误记录类别和阶段。无新增配置或迁移要求，单次提交可整体回退。

## 验证与限制

在 `tests/unit_tests/gateway/extensions_v2/test_gateway_extension_runtime_lifecycle.py` 使用事件同步和独立装配：

| 场景 | 通过条件 |
| --- | --- |
| CLI 关闭失败 | 原异常传回，运行时关闭，用户处理器及包存储绑定释放，重复停机不重复调用 |
| CLI 或运行时等待时重复取消 | 阻塞解除前停机不结束，CLI 阶段锁仍持有，运行时阶段锁已释放，最终传播首次取消 |
| 多个关闭错误与重装 | 首错可识别，后错可诊断；旧实例不访问或关闭新实例 |
| 等锁时取消、普通安装回滚 | 前者不摘除已有资源；后者保留原降级、重试和取消行为 |

同步扩展规约及实施和故障记录，回归本机 CLI、扩展生命周期及 Web 启停。无待决事项。
前提是组件的关闭方法能自行结束；不增加强制超时，调用方取消可能等到原有排空完成。
不保证底层方法自身报错后其内部资源均已清空，也不处理进程强制退出。

## 确认与交接

2026-12-29：按用户对后续重构免逐项确认的明确授权采用方案 A，交由开发按上表验收。
此处记录的是预先授权，不代表独立人员已审阅本方案或完成验收。
