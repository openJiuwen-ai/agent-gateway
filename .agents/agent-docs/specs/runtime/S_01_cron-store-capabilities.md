---
id: S_01_cron-store-capabilities
title: Cron 存储启动迁移能力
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

# Cron 存储启动迁移能力

## 不变量

`CronJobStoreBackend` 用 `migrate_legacy_model_selection` 声明该存储是否需要执行
Gateway 启动时的旧模型名到稳定模型 ID 迁移。能力属于最终选中的存储，调用方不能从
`gateway.cron.store_backend`、edition 或 workspace affinity 配置再次推导。

| 存储 | 能力 |
| --- | --- |
| 个人版文件存储 | `true` |
| etcd 存储 | `false` |
| 企业数据库存储 | `false` |

## 消费契约

`assemble_services()` 把所选存储的能力传给 `CronStartup`。为 `true` 时，启动屏障在调度器
启动前按既有重试规则迁移旧模型名；为 `false` 时不读取任务或远程模型目录，直接启动调度器。
迁移失败、重试、取消和调度器启动语义沿用原行为。
