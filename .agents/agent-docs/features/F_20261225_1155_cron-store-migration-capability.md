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

初始实施与设计一致。检视修订后的偏差见"检视修订"一节。

## 检视修订（2026-12-25）

MR !1312 检视意见要求直接判断 store 类型，不新增 `migrate_legacy_model_selection` 成员变量。

- 变更：`CronJobStoreBackend` 协议与文件、etcd、企业数据库三类 store 移除
  `migrate_legacy_model_selection`；`assemble_services()` 改为
  `isinstance(cron_store, FileCronJobStore)`，`FileCronJobStore` 从 `agent_gateway.cron` 导入。
- 当前有效范围：文件存储执行启动迁移；etcd、企业数据库及其他 store 不迁移。`CronStartup` 的
  `migrate_legacy_model_selection` 参数与启动屏障行为在该轮不变（第二轮检视已移除该参数，见下）。
- 与设计的关系：设计 `D-20261225-1152-cron-store-migration-capability` 第 3 节选择协议能力声明并
  明确排除 `isinstance`；本次按检视意见改为类型判断，设计正文未改写，需回 `jw-design` 更新或替代。
- 拒绝的方案：保留协议能力成员——检视意见要求移除，三类 store 的取值也是同一事实，成员只扩大协议面；
  为每个 store 写独立类型分支——一次 `isinstance` 即可覆盖，未知类型默认不迁移。
- 测试：装配用例改用真实 `FileCronJobStore` / `GatewayDbCronJobStore` 实例并保留传入值断言；
  工厂与数据库 store 用例移除能力属性断言。

## 检视修订（2026-12-26 第一轮：换行收敛）

MR !1312 第二条检视意见要求"非必要不换行"。

- 变更：`CronStartup.__init__` 签名与 `_run` 的 `range(...)` 恢复单行；本次改动引入的测试调用与断言去掉可合并的折行，
  只保留单行会明显过长的调用。
- 当前有效范围：纯格式收敛，该轮的参数、迁移判定与启动屏障行为不变。
- 拒绝的方案：把全部调用压成单行——个别调用单行超过 150 字符，属于必要折行，保留原有续行形态。

## 检视修订（2026-12-26 第二轮：迁移判定下沉）

MR !1312 第三条检视意见要求不新增 `migrate_legacy_model_selection` 成员变量，判断时直接使用
`isinstance(store, FileCronJobStore)`。

- 变更：`CronStartup` 去掉 `migrate_legacy_model_selection` 构造参数与实例成员，`_run` 改为
  `isinstance(self.store, FileCronJobStore)`；`assemble_services()` 不再传迁移开关，也不再导入
  `FileCronJobStore`。
- 当前有效范围：文件存储执行启动迁移；etcd、企业数据库及其他 store 不迁移；装配层不再解释迁移语义，
  判定只发生在启动屏障内。
- 测试：需要迁移的用例改用 `FileCronJobStore` 子类替身（保留 `isinstance` 判定，方法由用例注入）；
  不迁移用例改用非文件替身，并更名为 `test_non_file_store_starts_without_reading_store`；
  装配用例断言不再传入迁移开关。
- 与设计的关系：设计第 3 节选择协议能力声明并排除 `isinstance`，第一轮已按意见改为类型判断，
  本轮把判断下沉到 `CronStartup`；设计正文仍未改写，契约以 `S_01_cron-store-capabilities` 为准。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25；V-01、V-02、V-03 | 工作区候选；Windows、Python 3.14 | `python -m pytest tests/unit_tests/gateway/test_cron_factory.py tests/unit_tests/gateway/test_cron_db_store.py tests/unit_tests/gateway/test_control_startup_priority.py tests/unit_tests/gateway/test_startup_review_regressions.py --no-cov -q -o log_cli=false -k "factory or empty_cron or legacy_cron or failed_migration or request_timeout or cancelled_waiter or disabled_legacy or scheduler_failure or closed_startup"` | 20 passed，44 deselected；覆盖三类 store 的能力值、迁移启动顺序、重试、超时、取消和禁用的直接启动 | 未执行真实文件/etcd/数据库进程级迁移 |
| 2026-12-25；V-04 | 工作区候选；Windows、Python 3.14 | 运行新增的装配捕获用例 `test_service_assembly_preserves_selection_storage_order_and_single_instances` | 未通过：基线在导入 `auth_revocation.service` 时触发 Python 3.14 对 `finally` 内 `return` 的语法拒绝；该代码不在本次差异中 | 需在 CI 的受支持 Python 版本或基线修复后重验 |
| 2026-12-25；R-01 | 检视修订候选；Windows、Python 3.14 | 与 V-01～V-03 相同的 `-k` 定向命令 | 20 passed，44 deselected；与初始实施一致 | 未执行真实文件/etcd/数据库进程级迁移 |
| 2026-12-25；R-02 | 检视修订候选与基线 `4de530f18`；Windows、Python 3.14 | `python -m pytest tests/unit_tests/gateway/test_cron_*.py test_startup_review_regressions.py test_control_startup_priority.py test_application_assembly_contract.py --no-cov -q` | 候选与基线同为 6 failed、693 passed，失败集合一致，无新增失败 | 6 项为基线既有失败，含装配用例的 Python 3.14 语法阻断 |
| 2026-12-25；R-03 | 检视修订候选；Windows、Python 3.14 | 直接构造三类 store 校验 `isinstance(cron_store, FileCronJobStore)` 与属性移除 | file=True、etcd=False、db=False；三类 store 均无 `migrate_legacy_model_selection` 属性 | 装配用例端到端断言仍被基线语法问题阻断，需 CI 验证 |
| 2026-12-26；R-04 | 换行收敛候选；Windows、Python 3.14 | 与 V-01～V-03 相同的 `-k` 定向命令 | 20 passed，44 deselected；与 R-01 一致 | 未执行真实文件/etcd/数据库进程级迁移 |
| 2026-12-26；R-05 | 换行收敛候选与 PR head `9a4bf244a`；Windows、Python 3.14 | 同一组四个文件全量 `--no-cov -q` | 候选与 PR head 同为 29 failed、35 passed，失败集合一致，无新增失败 | 29 项为本地缺少 `openjiuwen.core.extension.conflicts` 的既有失败 |
| 2026-12-26；R-06 | 第二轮检视候选；Windows、Python 3.14 | 与 V-01～V-03 相同的 `-k` 定向命令（`disabled_legacy` 改为 `non_file_store`） | 20 passed，44 deselected；迁移路径改由 `FileCronJobStore` 子类替身触发 | 未执行真实文件/etcd/数据库进程级迁移 |
| 2026-12-26；R-07 | 第二轮检视候选与 PR head `1acae8f8f`；Windows、Python 3.14 | 同一组四个文件全量 `--no-cov -q` | 候选与 PR head 同为 29 failed、35 passed，失败集合一致，无新增失败 | 29 项为本地缺少 `openjiuwen.core.extension.conflicts` 的既有失败 |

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
| 设计 `D-20261225-1152-cron-store-migration-capability` 与当前实现不一致 | 设计第 3 节选择协议能力声明并明确排除 `isinstance`，本次按检视意见改为类型判断 | 设计正文未改写，避免把实施结果回填设计；当前契约以 `S_01_cron-store-capabilities` 为准 | 回 `jw-design` 更新或替代该设计后重新同步索引 |
