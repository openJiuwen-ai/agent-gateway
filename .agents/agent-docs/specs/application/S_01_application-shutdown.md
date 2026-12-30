---
id: S_01_application-shutdown
title: 单进程应用停机规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application]
files:
  - agent_gateway/application/_shutdown.py
  - agent_gateway/application/services.py
  - agent_gateway/application/single.py
---

# 单进程应用停机规约

最近修订：2026-12-30。适用于 `assemble_services` 返回后的 `run_single(ctx)` 及独立的
`GatewayServices.stop()`。交接前由装配方回滚，进程信号恢复和最终遥测兜底由 `startup` 负责。

## 停止顺序与归属

1. 宿主依次停止配置更新器、可选配置、预热、A2A，收回协议等待任务，停止协议装配、Web、其他渠道、服务图、遥测。
2. 服务图先按[吊销规约](../agentos/S_02_auth_revocation_subscription.md)停止订阅，再停止 Cron 准备、回调准备、Cron、
   派发、健康检查、转发、扩展、注册表和已启用的用户面门禁。仅重置本图仍持有的注册表单例。
   随后断开客户端、拆卸非空存储上下文，取消并等待占用释放和后台清扫任务。
   最后按 [Redis 生命周期规约](S_01_redis-service-lifetime.md) 关闭仍由本图持有的 Redis 实例。
3. 每层在一次停止中按序尝试各适用步骤一次。同步调用失败、异步异常或调用者重复取消不跳过后续步骤。
   组件仍负责内部清理和自身时限；不保证抛错的组件已释放全部资源，也不提供跨调用去重或全局超时。

## 异常与重启

- 向外传播的启动或运行异常优先，其次是停机期间的首次取消，最后是首个关键清理错误。未发生上述情况则正常返回。
  宿主运行期收到取消仍转为退出请求；停止指定子任务产生的预期取消不是停机取消。
- 吊销停止、门禁关闭调用、存储拆卸、Redis 关闭和上述三个后台任务本身的普通错误不改变退出结果。门禁判定、单例重置失败不在此列。
- 退出事件与重启同轮到达时退出优先。协议等待任务在决定重启时已经发生的异常不重复裁决；
  后续新错误仍按停机错误处理。只有已决定重启、清理正常且回调前未收到退出请求，宿主才调用一次重启回调。
- 不适用于强制退出、事件循环终止、组件永久不返回或外部直接终止清理任务。

## 验证入口

[停机故障回归](../../../../tests/unit_tests/gateway/test_application_shutdown.py)、
[装配契约](../../../../tests/unit_tests/gateway/test_application_assembly_contract.py)、
[故障依据](../../bugfix/application/B_20261229_1035_application-shutdown.md)。
