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
`assemble_services()` 用 `isinstance(cron_store, FileCronJobStore)` 判断；调用方不能从
`gateway.cron.store_backend`、edition 或 workspace affinity 配置推导。

| 存储 | 是否执行启动迁移 |
| --- | --- |
| 个人版文件存储 `FileCronJobStore` | 是 |
| etcd 存储 `EtcdCronJobStore` | 否 |
| 企业数据库存储 `GatewayDbCronJobStore` | 否 |

`CronJobStoreBackend` 协议与各存储实现都不声明该能力，存储选择规则变化时不需要同步维护
布尔成员；新增存储默认不迁移，需要迁移时在装配判断处显式加入。

## 消费契约

`assemble_services()` 把判定结果传给 `CronStartup` 的 `migrate_legacy_model_selection`。
为 `true` 时，启动屏障在调度器启动前按既有重试规则迁移旧模型名；为 `false` 时不读取任务或
远程模型目录，直接启动调度器。迁移失败、重试、取消和调度器启动语义沿用原行为。
