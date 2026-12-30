---
id: B_20261229_2254_redis-service-lifetime
title: 企业服务图退出后仍保留 Redis 客户端和健康任务
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application, extensions/redis]
files: [agent_gateway/application/services.py, agent_gateway/extensions/redis/redis_runtime.py, tests/unit_tests/gateway/test_application_assembly_contract.py]
designs: [D-20261229-2247-redis-service-lifetime]
---

# 企业服务图退出后仍保留 Redis 客户端和健康任务

2026-12-29，Refs #121。基线 `306231b8a` 的企业装配在存储启动前初始化 Redis。
打开或探活被打断时，局部客户端退出前未关闭；成功后只有下一次初始化会主动停止旧运行时。
装配回滚表和 `GatewayServices.stop()` 都没有对应步骤，`StorageContext.shutdown()` 只关闭持久化后端。

## 复现和修复

以 `test_application_assembly_contract.py` 的装配夹具替换外围服务，恢复实际 Redis 初始化，
指定内置客户端、分布式模式、容量为 1 的连接池和本机随机端口。用 `asyncio.start_server` 响应客户端握手和
PING，在存储启动处确认已探活。分别让存储抛错或完成装配后调用 `stop()`，各运行 10 次。
在实验兜底关闭之前，基线 20 次均仍可查到客户端、健康任务未结束、服务端未收到 EOF。
候选 20 次均查不到客户端、任务结束且服务端在两秒内收到 EOF。

`D-20261229-2247-redis-service-lifetime` 将发布前的清理留在 Redis 运行时，发布后由服务图登记并执行关闭。
不能仅在存储上下文里补关，因为创建上下文本身就可能失败。客户端使用真实 redis-py，回环服务不是 Redis 集群。
其余验证和限制见[实施记录](../../features/F_20261229_2254_redis-service-lifetime.md)。
