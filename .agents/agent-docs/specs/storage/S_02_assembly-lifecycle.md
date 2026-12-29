---
id: S_02_assembly-lifecycle
title: 存储装配与释放规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [storage, storage_assembly, enterprise/db, config_poll, application]
files:
  - agent_gateway/storage/cleanup.py
  - agent_gateway/storage_assembly/setup.py
  - agent_gateway/storage_assembly/lifecycle.py
  - agent_gateway/storage_assembly/db_connection.py
  - agent_gateway/enterprise/db/database.py
  - agent_gateway/config_poll/scheduler.py
  - agent_gateway/application/services.py
---

# 存储装配与释放规约

## 入口与交接

- `start_gateway_storage(cfg)` 仅在企业版进行装配。`setup_gateway_storage_repositories(cfg)`
  也适用于个人版文件后端，不执行冷加载和配置轮询。两者都用返回的非空 `StorageContext`
  调用 `teardown_gateway_storage_repositories(ctx)`。应用只为已成功返回的非空结果登记清理。
- `session_map_repository` 与 `repositories` 分别控制 SessionMap 与四项配置仓储加全局 store；
  配置优先于环境变量，默认均开启。企业版任一开启时还注入企业表。全关返回 `None`，
  但企业 `start` 有 link profile 时仍须验证绑定并返回上下文，不能跳过验证。
- `setup_session_map_repository` 仅按第一个开关注入 SessionMap，用 `teardown_session_map_repository` 释放。
  `wire_enterprise_persistent_repositories_async` 及其[同步包装](S_01_async-bridge.md)在企业版为
  传入的上下文补充配置、store 和企业表。失败只撤销增量，不关闭传入的上下文。成功后仍须配对 teardown。

## 归属与并发

单进程只允许一个发布者。创建、发布、冷加载、运行与清理期间，另一发布者收到 `StorageUnavailableError`。
同一上下文交接后可顺序补接线，已登记且身份吻合的入口复用。手工接线可借用同一 store，不获得撤销权。
不覆盖其他来源的对象。所有工厂成功后再同步注入，每次写之前登记对象；逆序撤销只清除身份仍匹配的项。
企业表按名称处理。新增仓储须同时声明构造、读取和写入，不能新增独立的全局清空路径。

宿主在同一事件循环内启停。并发写入被拒绝，同循环释放等待正在进行的补接线。未知、空或已释放的上下文不触发清理。
外部直接调用 setter 不具备事务隔离；交接前冷加载可以看到完整注入的仓储。

## 数据库、轮询与失败

- `Database` 串行处理初始化、获取和断连。新建句柄在校验和交接前不可被其他入口借用。
  初始化失败要在释放锁前尝试断连并重置就绪状态；来源不明的未就绪句柄由原创建者关闭。
  每次适配器打开有独立令牌；只有最后一个使用者释放且连接由适配器创建时才断连。
  外部预开的就绪连接由外部关闭；活动令牌存在时外部 `close` / `release` 被拒绝。
  交接后的直接读者依赖宿主先停用消费者再释放数据库，不按查询计数。
- 审计、集群身份、脱敏按顺序尽力加载；仅开启配置仓储才尝试启动轮询。普通加载或轮询启动错误可降级，
  取消、绑定失败和发布冲突不得降级。只停止本次实际创建且身份匹配的轮询任务。
- 启动失败和正常释放都依次停止轮询、撤销绑定、关闭上下文。重复释放等待同一清理任务，
  等待者被取消仍须等到终态。启动原错优先；正常释放的上下文关闭错误传给调用者。
  无法确认任务已停或绑定已撤时拒绝再次装配，需重启进程。清除本地引用不证明驱动故障下物理断连成功。
- 不撤销已提交的表、数据或已应用的业务缓存，不保证阻塞驱动和强制终止下的清理。

## 验证入口

见[故障与复现](../../bugfix/storage_assembly/B_20261229_0950_enterprise-storage-rollback.md)。
回归覆盖 `test_storage_assembly_rollback.py`、`test_db_connection_lifecycle.py`、
`test_application_assembly_contract.py`、`test_config_poll_scheduler_wiring.py`、
`test_enterprise_link_mtls.py` 和 `tests/integration/gateway/test_storage_assembly_sqlite.py`。
