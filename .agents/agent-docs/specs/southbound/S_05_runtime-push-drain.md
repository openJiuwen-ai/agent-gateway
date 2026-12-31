---
id: S_05_runtime-push-drain
title: Runtime 推送订阅关停规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data, southbound/orchestration/delegated]
files:
  - agent_gateway/southbound/data/push_hub.py
  - agent_gateway/southbound/orchestration/delegated/client.py
---

# Runtime 推送订阅关停规约

最近一次修订日期：2026-12-30。依据 `D-20261230-1219-runtime-push-drain`、
[实施记录](../../features/F_20261230_1227_runtime-push-drain.md)和[故障记录](../../bugfix/southbound/B_20261230_1227_runtime-push-drain.md)。

## 适用范围

委托客户端已注册推送处理器，在完成选址后、向 Pod 发送前，按地址准备订阅。
`EndpointPushPool` 负责连接和在途准备，`DelegatedAgentClient` 负责路由与自有客户端，
消费方负责流迭代之外的工作。无推送处理器时跳过订阅。固定目标连接池不适用。

## 关停不变量

1. **I-1 准入。** `start` 后可按地址串行建立并复用订阅。`close` 先禁止新准备，
   此时新 `ensure` 抛出 `RuntimeError`。在清理过期连接期间遇到关停的成功准备，
   必须完成清理后以 `RuntimeError("client not connected")` 退出。即使池尚未关闭，准备返回时客户端
   已标记断开，也报相同错误，不启动新的保活或业务发送。仅真正取消任务时传播 `CancelledError`。
2. **I-2 回滚。** 池对其他任务中尚可取消的准备至多发出一次取消。开始回滚或清理旧连接后，
   并发关闭只等待本次准备退出，不再次取消，不等待整个调用任务。取消一个等待者不取消共享信号。
   未发布的连接由准备方断开；回滚正常结束后原异常或取消继续传播。池负责清理已发布连接。
3. **I-3 路由交接。** 断开先标记未连接，流在首帧前失败时不得在已断开状态启动重选。
   因关停退出准备的流，若已选址，必须对最后的路由尝试一次末次续租。
   从准备退出到登记续租不能让出事件循环；当前 `DelegatedRouter.resolve` 退出没有异步清理。
   断开关闭推送池后，必须等待已登记的续租结束再关闭自有数据面和控制面。续租普通异常仍降级记录，
   取消或失败都须解除登记。借用客户端不由此处关闭。

## 限制及验证入口

同一事件循环内使用，断开结束后才可重启。没有已发送业务全量排空保证；不保证关停任务本身
被取消后仍关闭所有已发布连接，也不覆盖独立重复外部取消、底层清理永久阻塞或事件循环强停。

- I-1、I-2：[传输测试](../../../../tests/unit_tests/gateway/test_southbound_transport.py) 中的 `test_runtime_shutdown_*`。
- I-2、I-3：[生命周期测试](../../../../tests/unit_tests/extensions/test_runtime_state_lifecycle.py) 中的 `test_shutdown_*`。
- 运行中重发与末次路由：[路由故障测试](../../../../tests/unit_tests/extensions/test_runtime_route_errors.py)。
