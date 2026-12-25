---
id: F_20261225_1155_cron-store-migration-capability
title: Cron 启动迁移改由存储能力驱动
type: F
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
  - tests/unit_tests/gateway/test_application_assembly_contract.py
  - tests/unit_tests/gateway/test_control_startup_priority.py
  - tests/unit_tests/gateway/test_cron_db_store.py
  - tests/unit_tests/gateway/test_cron_factory.py
  - tests/unit_tests/gateway/test_startup_review_regressions.py
designs: [D-20261225-1152-cron-store-migration-capability]
design_note:
---

# Cron 启动迁移改由存储能力驱动

## 关联依据

- 设计：`D-20261225-1152-cron-store-migration-capability`。
- spec：`S_01_cron-store-capabilities`。
- 日期：2026-12-25。
- 实际实施范围：为三类 cron store 声明旧模型选择启动迁移能力，装配层读取所选 store 的能力，
  `CronStartup` 不再通过 `migrate_file` 暗示实现类型。

## 决策

沿用 `supports_watch` 的协议能力模式，在 `CronJobStoreBackend` 增加
`migrate_legacy_model_selection`。文件存储为 `true`，etcd 和企业数据库为 `false`。
`assemble_services()` 删除对 cron 配置的二次读取，把 store 能力直接传给 `CronStartup`；
启动屏障参数也改为能力语义。

这使存储选择规则和启动迁移规则停留在实际存储上。企业版即使保留默认 `file` 配置，数据库
store 也不会再触发只适用于个人文件任务的模型选择迁移。

## 与设计的偏差

无。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25；V-01、V-02、V-03 | 工作区候选；Windows、Python 3.14 | `python -m pytest tests/unit_tests/gateway/test_cron_factory.py tests/unit_tests/gateway/test_cron_db_store.py tests/unit_tests/gateway/test_control_startup_priority.py tests/unit_tests/gateway/test_startup_review_regressions.py --no-cov -q -o log_cli=false -k "factory or empty_cron or legacy_cron or failed_migration or request_timeout or cancelled_waiter or disabled_legacy or scheduler_failure or closed_startup"` | 20 passed，44 deselected；覆盖三类 store 的能力值、迁移启动顺序、重试、超时、取消和禁用的直接启动 | 未执行真实文件/etcd/数据库进程级迁移 |
| 2026-12-25；V-04 | 工作区候选；Windows、Python 3.14 | 运行新增的装配捕获用例 `test_service_assembly_preserves_selection_storage_order_and_single_instances` | 未通过：基线在导入 `auth_revocation.service` 时触发 Python 3.14 对 `finally` 内 `return` 的语法拒绝；该代码不在本次差异中 | 需在 CI 的受支持 Python 版本或基线修复后重验 |

### 可见行为、副作用与证据有效范围

本次没有新增用户可见接口。行为证据来自真实 store 类型的能力属性、`CronStartup` 的真实启动屏障，
以及装配测试对传入能力值的捕获。定向测试使用真实文件、etcd 和企业数据库 store 类；迁移本身沿用
已有模拟远程目录与 store 替身测试。候选代码、环境或装配契约变化后需要重验相应范围。

## 验证结论

- 已证明范围：V-01、V-02、V-03；文件迁移行为未回归，非文件 store 会跳过读取和迁移。
- 未覆盖或未通过的承诺：V-04 的本地执行被基线 Python 3.14 语法兼容问题和上游模块缺失败阻断。
- 可支持的交付判断：实现与定向回归成立；合并前应由 CI 执行新增装配用例。

### 覆盖与资料同步

已盘点 `application/services.py`、`application/cron_startup.py` 与三种 cron store 的实现和测试；
已检视配置二次解释的移除及旧接口调用。新增 `S_01_cron-store-capabilities`，并同步设计、feature
与自动索引。没有修改调度、etcd 数据迁移或企业模型选择规则。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 本地 Python 3.14 无法执行部分基线装配测试 | 既有环境兼容问题，不在本次范围 | 新增装配断言暂由 CI 或兼容 Python 版本验证 | 基线修复或使用兼容解释器后重跑 V-04 |
