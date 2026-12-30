---
id: S_01_redis-service-lifetime
title: 服务图 Redis 生命周期规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application, extensions/redis]
files: [agent_gateway/application/services.py, agent_gateway/extensions/redis/redis_runtime.py]
---

# 服务图 Redis 生命周期规约

最近一次修订日期：2026-12-29。设计 `D-20261229-2247-redis-service-lifetime`。

## 适用条件

适用于单进程串行装配。企业版主备和分布式部署可启用进程内的 Redis 客户端。
个人版不在服务装配时启动 Redis；单机模式不创建客户端。存储、Cron 等使用方不拥有该客户端。

## 不变量与交接

1. `init_gateway_redis_from_config` 在新一轮初始化前先停止旧运行时。打开、探活和创建健康任务
   完成前，候选客户端不可被查询。打开缺少依赖或探活耗尽时关闭候选，正常清理后按未连接返回；
   其他启动异常或取消时尝试关闭并传播原错误。
2. `get_gateway_redis_client_if_open()` 返回已发布的客户端，包括健康降级时；
   `get_gateway_redis_client()` 在降级时返回 `None`。健康任务只允许更新所属实例的状态。
3. `assemble_services` 在企业存储启动前登记已发布实例的关闭动作。回滚时在存储清理之后调用；
   正常路径由 `GatewayServices.stop()` 在依赖方停止流程退出时调用。没有存储上下文也要清理。
   实例已替换时，旧服务图不得停止新实例。
4. `shutdown_gateway_redis()` 先撤销发布，再取消、等待健康任务并关闭对应客户端。
   重复关闭不得再次调用同一已撤销实例的关闭方法。普通关闭错误不恢复发布，不覆盖装配或服务停止的原错误。

## 限制与验证

不保证多个服务图并发启动、插件关闭阻塞或清理阶段再次强制取消时仍能完成释放。
验证入口为 `tests/unit_tests/gateway/test_application_assembly_contract.py` 中 Redis 初始化、健康与装配用例；
见[实施记录](../../features/F_20261229_2254_redis-service-lifetime.md)。
