---
id: B_20261230_1227_runtime-push-drain
title: Runtime 关停等待整个流消费者且可能打断订阅回滚
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data, southbound/orchestration/delegated]
files:
  - agent_gateway/southbound/data/push_hub.py
  - agent_gateway/southbound/orchestration/delegated/client.py
  - tests/unit_tests/extensions/test_runtime_state_lifecycle.py
  - tests/unit_tests/gateway/test_southbound_transport.py
designs: [D-20261230-1219-runtime-push-drain]
---

# Runtime 关停等待整个流消费者且可能打断订阅回滚

2026-12-30，影响 Runtime 已注册推送处理器且正准备 Pod 订阅的请求。本机复现，非线上事故统计。

## 现象和根因

在 `send_request_stream` 等待订阅就绪时调用 `RuntimeManagementExtension.shutdown`，
让消费者在收到取消后等待停机。即使对端 SSE 已断开，关停也不能完成。
`ManagedStream` 直接在消费方任务中取下一帧。池把执行 `ensure` 的任务当成自有任务，
取消后等待整个任务，形成互等；再次关闭还会重复取消正在执行的 `disconnect`。
单次请求的原生发送有独立任务，只测该入口不能复现消费者互等。
另外，客户端标记断开到池关闭之间要等待旧保活退出；在此期间订阅就绪，原实现仍会调用业务发送。

## 决策和反例

按 `D-20261230-1219-runtime-push-drain` 限定等待对象为订阅准备及其清理，委托客户端另等末次续租。
仅取消不等待会早于回滚释放资源；仅缩短池的等待又会让控制面早于续租关闭。
可重试建连故障与停机重叠时也必须停止流式重选，否则原错误可能被第二次选址后的未连接异常替代。
订阅返回时由客户端再检查一次准入，池不能替客户端判断保活退出期间的状态。

## 回归

旧实现在扩展停机用例等待池退出时超时；失败回滚时丢失原建连异常；
两个并发关闭用例在放行回滚前就结束了请求；过期连接未清理完即退出。
另一个就绪与保活退出重叠的用例捕获到一次业务发送调用。
候选六例均通过。检查点覆盖续租期间资源未提前关闭、消费方仍存活时关停已返回、
无重选及业务发送、原错误保留和池重新启动。
见[规约及回归入口](../../specs/southbound/S_05_runtime-push-drain.md)、
[同条件对照和限制](../../features/F_20261230_1227_runtime-push-drain.md)。
