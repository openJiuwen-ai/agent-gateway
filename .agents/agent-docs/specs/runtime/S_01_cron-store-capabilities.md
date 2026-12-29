---
id: S_01_cron-store-capabilities
title: Cron 存储启动迁移判定
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application, cron, runtime/cron]
files:
  - agent_gateway/application/cron_startup.py
  - agent_gateway/application/services.py
  - agent_gateway/cron/db_store.py
  - agent_gateway/runtime/cron/etcd_store.py
  - agent_gateway/runtime/cron/store.py
  - agent_gateway/runtime/cron/store_base.py
---

# Cron 存储启动迁移判定

## 不变量

Gateway 启动时的旧模型名到稳定模型 ID 迁移，只由最终选中的 cron store 类型决定。
`CronStartup` 在启动屏障内用 `isinstance(self.store, FileCronJobStore)` 判断；装配层与调用方
不能从 `gateway.cron.store_backend`、edition 或 workspace affinity 配置推导，也不传递迁移开关。

| 存储 | 是否执行启动迁移 |
| --- | --- |
| 个人版文件存储 `FileCronJobStore` | 是 |
| etcd 存储 `EtcdCronJobStore` | 否 |
| 企业数据库存储 `GatewayDbCronJobStore` | 否 |

`CronJobStoreBackend` 协议与各存储实现都不声明该能力，`CronStartup` 也不持有迁移成员变量；
新增存储默认不迁移，需要迁移时在判定处显式加入类型。

## 消费契约

`assemble_services()` 只把选中的 store 交给 `CronStartup`，不再传迁移开关。启动屏障在调度器启动前
按 `isinstance(self.store, FileCronJobStore)` 决定是否迁移旧模型名：文件存储按既有重试规则迁移，
其他存储不读取任务或远程模型目录，直接启动调度器。迁移失败、重试、取消和调度器启动语义沿用原行为。
