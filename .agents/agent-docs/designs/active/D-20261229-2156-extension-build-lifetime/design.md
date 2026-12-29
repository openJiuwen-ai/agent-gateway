---
id: D-20261229-2156-extension-build-lifetime
title: 按构建结果划分扩展内置处理器的清理责任
slug: extension-build-lifetime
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
scope: Gateway 自有事件总线的内置注册、构建成功边界和停机回滚
type: D
files: []
---

# 按构建结果划分扩展内置处理器的清理责任

## 场景与约束

即使没有安装用户包，一次正常启停也会记录多条注销失败。Gateway 把构建能力目录的
`ops.build` 处理器和处理业务请求的内置处理器放在同一列表中。前者只执行一次，
agent-core 的 `ExtensionEventBus` 在构建成功后禁止再增删它们。后者仍必须主动注销。
另一个问题发生在注册中途失败时：整份列表没有返回，运行时不知道此前已注册了什么。

本设计修订 [S_01 第 9 节](../../../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)
关于全部内置处理器逐个注销的说法。保持既有装配回滚、事件顺序、包生命周期和对外入口；
不调整上游、WebUI 独立宿主接口或 CLI 停机编排。

## 方案与取舍

采用 A：启动时区分两组 ID，以实际构建成功为界移交构建处理器的生命周期。
不采用按错误文本过滤日志的方案，避免继续执行非法调用或漏报合法注销失败。
也不删除整个 `ops.build` 事件类型：它由上游预置，删除会波及非 Gateway 注册项。
不能用 `_started` 判断构建结果，因为构建之后仍有可失败或被取消的包加载和浏览器初始化。

```mermaid
flowchart TD
    A[逐项登记构建和请求处理器] --> B{ops.build 成功返回?}
    A -->|注册中断| C[回滚所有已取得的 ID]
    B -->|否| C
    B -->|是| D[构建处理器随本轮总线存续]
    D --> E[加载包并启动]
    E -->|后续失败或停机| F[只注销用户和普通内置处理器]
```

## 实施边界

`bootstrap.py` 内部原 `register_handlers` 只有 `GatewayRuntime.start()` 消费，没有从包导出。
将其改为两个同步迭代入口 `register_build_handlers(bus: ExtensionEventBus, runtime: GatewayRuntime) -> Iterator[str]`
及 `register_request_handlers(bus: ExtensionEventBus, runtime: GatewayRuntime) -> Iterator[str]`。
注册一次即交出对应 ID，不捕获注册异常。WebUI 原入口只登记 `ops.ui` 的构建处理器，仍沿用它。
未通过包入口而直接导入旧内部函数的仓外代码需改用上述两组入口，仓内无此类其他消费者。

运行时按原顺序同步消费两组，分别记录待回滚的构建 ID 与普通内置 ID。构建成功后立即清空前者，
不在这两步间增加等待。失败时由现有[安装回滚](../../../features/F_20261228_2133_extension-install-rollback.md)
触发 `shutdown()`；逐个尝试注销仍归运行时负责的 ID，单项异常保留诊断并继续，随后清空记录。
不读取总线私有字段，不依赖 ID 数量或位置，不改变请求路径、用户包格式或配置。
更新模块规约和开发说明，测试与实现可作为一个提交整体回退。

## 验证方案与限制

使用锁定版本的真实总线，在公开注册和注销入口记录事件类型、返回 ID 和成功注销结果：

| 场景 | 通过条件 |
| --- | --- |
| 正常启停、重复停机 | 构建和请求处理器均已注册，用户和请求处理器注销一次，构建处理器没有注销调用 |
| 注册中途失败或构建失败 | 装配降级，所有此前交出的 ID 均已成功注销 |
| 构建后启动中断 | 仅注销普通处理器，存储解绑；不因启动未完成而再次修改构建处理器 |
| 普通处理器注销故障 | 原告警可见，其余处理器仍获得清理机会 |

只保证 Gateway 自身的注册与回滚，不保证持有旧总线的第三方立即释放它；不支持重用已关闭的运行时。
若上游改变构建冻结规则或 WebUI 新增普通处理器，需重新核对分组。无待决问题。

## 确认与交接

2026-12-29：依据用户对后续重构的预先授权采用方案 A，交由开发按上表验证。
此记录不代表独立评审人已审阅或验收。
