---
id: D-20261225-1152-cron-store-migration-capability
title: 由 cron 存储声明启动迁移能力
slug: cron-store-migration-capability
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: [mingo007]
created: 2026-12-25
updated: 2026-12-25
domain: scheduler
modules: [application, cron, runtime/cron]
tags: [cron, storage, migration]
scope: 统一 cron 旧模型选择启动迁移的能力归属，不改变各存储格式与调度行为
related: []
approved-date: 2026-12-25
type: D
files: []
---

# 由 cron 存储声明启动迁移能力

## 1. 背景与问题

`application/services.py` 先通过 `create_gateway_cron_store()` 选定实际存储，随后又调用
`load_cron_store_settings(get_config())`，把配置中的 `store_backend == "file"` 传给
`CronStartup`。实际存储由企业 edition、个人文件和 workspace affinity 等规则决定，配置值不能代表
最终结果。例如企业版默认配置仍是 `file`，实际存储却是数据库，启动时仍会按文件存储策略执行旧
模型选择迁移。

旧模型选择迁移是否需要执行属于所选存储的启动语义。调用方重复解释选择输入，会在存储规则变化时
同步失效，也可能把迁移写入不支持该语义的后端。

## 2. 目标与范围

- `CronJobStoreBackend` 声明 `migrate_legacy_model_selection`，由具体存储给出值。
- 文件存储保持启动时迁移；etcd 与企业数据库存储不迁移。
- `application` 从已创建的 store 读取能力，不再重新读取 cron 配置或 edition 判断。
- `CronStartup` 使用能力语义命名参数，保持迁移重试、调度器启动和失败处理不变。

不在本次范围内：改变旧模型名解析规则、改变文件 legacy 路径迁移、调整 etcd 数据迁移或其他启动服务。

## 3. 设计

沿用现有 `supports_watch` 的能力声明方式，在持久化协议及各实现上增加布尔属性：

| 存储 | 值 | 依据 |
| --- | --- | --- |
| `FileCronJobStore` | `true` | 个人文件后端只在启动时做旧模型名到稳定 ID 的迁移 |
| `EtcdCronJobStore` | `false` | 现行策略不在 Gateway 启动时迁移 etcd 记录 |
| `GatewayDbCronJobStore` | `false` | 企业版模型选择由企业规则处理，库内任务不执行个人版迁移 |

`assemble_services()` 创建 store 后读取该属性并传给 `CronStartup`。`CronStartup` 的参数改名为
`migrate_legacy_model_selection`，其内部只消费结果，不识别具体存储类型。

未评估其他方案。把配置解析结果和 store 一起返回会新增跨模块返回结构，并把只属于存储数据的启动
语义留给调用方判断；按具体类做 `isinstance` 则让应用层依赖实现。协议能力与现有存储能力声明一致，
改动范围更小。

## 4. 影响与兼容

- 个人文件与 etcd 的现有行为不变。
- 企业数据库不再因默认配置为 `file` 而执行与文件存储绑定的模型选择迁移，和实际存储保持一致。
- 公开业务接口和持久化格式不变；只为内部持久化协议增加向后兼容的能力属性。

## 5. 验证设计

| 验证 ID | 场景 | 预期 |
| --- | --- | --- |
| V-01 | 创建文件、etcd、企业数据库 store | 三者分别声明 true、false、false |
| V-02 | `CronStartup` 能力为 true 且存在旧模型名任务 | 保持原迁移、重试和调度器启动顺序 |
| V-03 | `CronStartup` 能力为 false | 不读取远程模型目录，直接启动调度器 |
| V-04 | 装配服务时 store 能力与原始配置不一致 | `CronStartup` 使用 store 能力，不重新解释配置 |

## 6. 评审与交接

| 日期 | 评审人 / 确认方 | 主题 | 结论 |
| --- | --- | --- | --- |
| 2026-12-25 | mingo007 | 用户授权自动进入设计并继续 `jw-dev` | 批准由实际存储持有启动迁移能力 |

开发交接：按上述协议能力和装配点实施，补齐三类后端与装配回归；不扩展其他 cron 迁移逻辑。
