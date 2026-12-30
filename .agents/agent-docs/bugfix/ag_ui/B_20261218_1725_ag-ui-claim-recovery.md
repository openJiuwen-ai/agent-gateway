---
id: B_20261218_1725_ag-ui-claim-recovery
title: AG-UI 未派发请求的占用恢复与主备选库
type: B
author: "Yukuan Jia"
author_email: "jiayukuan@huawei.com"
modules: [agent_gateway/channel_manager/protocol/ag_ui, agent_gateway/storage_assembly, agent_gateway/southbound/control, agent_gateway/southbound/orchestration/delegated, agent_gateway/routing]
files:
  - agent_gateway/channel_manager/protocol/ag_ui/backend.py
  - agent_gateway/channel_manager/protocol/ag_ui/db_store.py
  - agent_gateway/channel_manager/protocol/ag_ui/http.py
  - agent_gateway/storage_assembly/ag_ui.py
  - agent_gateway/southbound/control/runtime.py
  - agent_gateway/southbound/orchestration/delegated/router.py
  - agent_gateway/routing/e2a_proxy.py
  - tests/unit_tests/gateway/test_ag_ui_dispatch.py
  - tests/unit_tests/gateway/test_ag_ui_db_store.py
  - tests/unit_tests/gateway/test_ag_ui_assembly.py
  - tests/unit_tests/gateway/test_ag_ui_lifecycle.py
  - tests/integration/gateway/test_ag_ui_shared_store.py
designs: [D-20261218-1209-ag-ui-shared-thread-store]
---

# AG-UI 未派发请求的占用恢复与主备选库

[#8607](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8607) 的[跨副本续跑设计](../../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md)要求其他副本能接手已持久化的工具等待点。以下三种故障都会阻止原工具批次继续处理。

## 派发前复核权限或首次选路失败

副本 A 留下待审批工具。副本 B 校验历史成功后，Runtime 在为本次 `chat.send` 选择首个目标时失败。HTTP 层已经进入流式调用，原处理会向未收到请求的宿主发送取消，并把历史标为不完整。

委托路由只为 AG-UI 标记派发前的权限复核取消、首次选路失败或取消。AG-UI 核对请求号与受理状态，保留原待办和去重记录。在可发送错误帧时，先按令牌保存并释放，再发送 `RUN_ERROR`。断连时在清理路径释放。若已尝试发送，读取响应失败或重选路失败均不能据此释放。

`test_ag_ui_dispatch.py` 在 ASGI 发送错误帧时从另一实例读取状态，覆盖无可用 Pod、配置错误、无效地址。复核 Agent 权限和首次选路期间分别模拟断连和执行超时，确认没有误发 `chat.interrupt` 且其他副本可用新 runId 续跑。另以宿主响应丢失与重选路失败验证执行结果未知时仍保留保护。

## 占用提交成功但回执超时

数据库已提交占用和运行登记，调用方还没拿到令牌。存储超时在内部取消协程，原先只处理普通异常的回查没有执行。

取消路径用受保护的独立时限联查两表。原始键、运行记录、令牌、当前执行者及快照都匹配时，按令牌条件释放当前请求，保留运行登记并传递原取消。回滚、已有后继或回查失败时禁止代替其他请求解锁。客户端收到存储超时后不能推断该运行号仍可重用。

`test_ag_ui_db_store.py` 和共享库集成测试在真实事务提交后暂停回执，验证另一连接能用新运行号继续，旧运行号被拒绝，原待办仍在且没有触发宿主。负向用例覆盖回滚、后继已占用和回查不可用。

### 2026-12-30：让取消发生在提交之后

Linux / Python 3.11.5 的 !1507、!1509 和 !1527 均在
`test_claim_timeout_after_commit_preserves_pending_and_allows_retry` 的 `committed.is_set()` 失败。
HTTP 层的 0.5 秒时限覆盖整个占用操作，慢写可能在事务返回前收到取消。此时同样返回 503，
但没有覆盖已提交、未收到回执的恢复路径。三个分支的该测试及 AG-UI 实现与 `8b1b408d1` 一致。

仅在测试的第一次 `_write` 中用 AnyIO 屏蔽外层取消，真实写入返回后记录提交，解除屏蔽并等待回执。
这样无论外层时限在写入前后到期，取消都在等待回执时交给 `claim`。检视后保留原 0.5 秒的测试存储时限，
另用 3 秒保护整个故障注入，保护时限到期即失败。回查和释放写入不受替身保护。
单纯增加存储超时仍依赖机器速度，直接抛出 `TimeoutError` 会进入普通异常恢复，不能验证真实取消。

Windows / Python 3.11.18、3.14.0：在独立实验中让首次写入多等 0.65 秒，基线均复现原断言失败，
修正后每个版本重复 10 次全部通过。两版本各运行 `tests/unit_tests/gateway/test_ag_ui*.py`，各 309 项通过。
3.11 另按正常时序重复 25 次通过；临时禁用释放时，另一连接检出残余占用；
将测试存储时限改为 60 秒时，保护时限触发，响应不再是预期的 503，测试失败。
未设置专用数据库地址，MariaDB、PostgreSQL 共 28 项集成测试跳过。未改生产时限和恢复逻辑。

## 已声明的主备或分布式部署误用本地文件

仅检查环境变量和副本数会漏掉配置文件声明及主备模式。企业版同时读取 Gateway 已解析的部署声明、环境变量和副本数。只要其中任一项要求共享存储，就在 WebChannel 开始监听前拒绝本地库。Redis 健康状态不参与选择。

`test_ag_ui_assembly.py` 覆盖环境配置、仅文件声明、Redis 降级、单副本和副本数缺失，另验证企业单机和个人版可以继续使用本地文件。

## SQLite 驱动差异导致重复运行判定失败

流水线使用 `pysqlite3-binary` 替代标准库 `sqlite3`。重复登记运行号时，驱动没有导出 `SQLITE_CONSTRAINT_PRIMARYKEY`，读取该常量触发的 `AttributeError` 掩盖了原始约束异常。本地复现时驱动仅返回通用约束错误码 19，无法据此确定冲突列。

SQLite 登记运行号时使用 `ON CONFLICT (run_key) DO NOTHING`。若未插入记录，先回滚，再核对已有记录的线程和原始运行号。只有两者一致才返回 `DUPLICATE_RUN`。其他唯一约束异常继续向上传递。PostgreSQL 和 MySQL 系列保留原有错误码判断。

用 `pysqlite3` 在修复前复现流水线的 6 项失败，修复后逐项通过。`test_ag_ui_db_store.py` 补充了缺少扩展常量和其他列唯一约束冲突两项回归。`test_ag_ui_dispatch.py` 在读取流时模拟异常，验证响应丢失和重选路失败时均只尝试一次 `chat.send`，且保留待办和占用。

## 兼容性

个人版 SQLite 工作线程已开始写入时，上层再次取消也须等待写入完成再清理。企业 AG-UI 显式请求区分权限拒绝和依赖不可用，既有 WebChannel 的 `session.archive` 继续返回原错误码和响应体。详见[实施与验证记录](../../features/F_20261218_1455_ag-ui-shared-thread-store.md)。
