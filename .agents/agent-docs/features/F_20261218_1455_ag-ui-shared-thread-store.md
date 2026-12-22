---
id: F_20261218_1455_ag-ui-shared-thread-store
title: AG-UI 共享线程存储与跨副本续跑
type: F
author: "Yukuan Jia"
author_email: "jiayukuan@huawei.com"
modules: [agent_gateway/channel_manager/protocol/ag_ui, agent_gateway/channel_manager/web, agent_gateway/storage_assembly, agent_gateway/config/enterprise/tables, agent_gateway/extensions/runtime_management_extension, agent_gateway/message_handler, agent_gateway/routing, agent_gateway/southbound/control, agent_gateway/southbound/orchestration/delegated]
files:
  - agent_gateway/channel_manager/protocol/ag_ui/http.py
  - agent_gateway/channel_manager/protocol/ag_ui/identity.py
  - agent_gateway/channel_manager/protocol/ag_ui/backend.py
  - agent_gateway/extensions/runtime_management_extension/agent_authorization.py
  - agent_gateway/routing/e2a_proxy.py
  - agent_gateway/southbound/control/runtime.py
  - agent_gateway/southbound/orchestration/delegated/router.py
  - agent_gateway/message_handler/message_handler.py
  - agent_gateway/channel_manager/protocol/ag_ui/store.py
  - agent_gateway/channel_manager/protocol/ag_ui/db_store.py
  - agent_gateway/channel_manager/web/web_connect.py
  - agent_gateway/storage_assembly/ag_ui.py
  - agent_gateway/config/enterprise/tables/ag_ui_models.py
  - agent_gateway/config/enterprise/tables/table_init.py
  - tests/unit_tests/gateway/test_ag_ui_assembly.py
  - tests/unit_tests/gateway/test_ag_ui_db_store.py
  - tests/unit_tests/gateway/test_ag_ui_dispatch.py
  - tests/unit_tests/gateway/test_ag_ui_lifecycle.py
  - tests/unit_tests/gateway/test_ag_ui_identity.py
  - tests/unit_tests/gateway/test_ag_ui_ingress.py
  - tests/unit_tests/gateway/test_ag_ui_routing.py
  - tests/unit_tests/gateway/test_ag_ui_user_plane.py
  - tests/integration/gateway/test_ag_ui_shared_store.py
designs: [D-20261218-1209-ag-ui-shared-thread-store]
---

# AG-UI 共享线程存储与跨副本续跑

2026-12-18，依据 [JiuwenSwarm #8607](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8607) 和[已确认的 P0 范围](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md)，在 Gateway develop `05e61212e` 上实施。[入口规约](../specs/ag_ui/S_01_http_ingress.md) 和[接入指南](../../../docs/zh/AG-UI.md) 记录当前行为。变更保留原请求体、SSE 事件和个人版 SQLite 契约。

## 实施决策

- WebChannel 在监听前根据部署声明、副本数和 Gateway 数据库配置自动选库并检查企业表。就绪实例放在 `app.state.ag_ui_store`，应用构建和路由注册保持原签名。AG-UI 不提供单独的存储开关，避免同一部署的副本因配置不同而分散写入。个人版不导入企业数据库驱动，原同步接口由工作线程适配。
- 复用 Runtime Foundation `a359e1ea` 的表定义、连接池和 SQLAlchemy 事务。通用逐条 CRUD 无法将运行登记与线程占用一起回滚。两表使用版本化 JSON 键的固定长度摘要，精确复核原值，规避数据库索引长度和排序规则差异。先创建可加锁的线程行，避免空行并发。只重试明确回滚的事务冲突。
- 终态快照与释放在同一条条件更新内完成，详见[终帧竞态复盘](../bugfix/ag_ui/B_20261218_1455_ag-ui-terminal-release.md)。claim 的 COMMIT 回执丢失时，联查两表核对本次令牌、原始键及快照。终态保存异常时，回读已释放且含本次请求的完整快照。证据不足时不派发或不发成功帧。
- Runtime 的 PostgreSQL handler 使用 `asyncpg`。仅在企业版和测试 extra 增加该驱动，锁文件只保留对应条目。

## 共享存储阶段验证（身份适配前）

2026-12-18 在 Python 3.12、PostgreSQL 16.2、MariaDB 10.11.18 下使用本分支工作区。按集成测试文件头说明分别设置 `AG_UI_TEST_POSTGRESQL_URL` 和 `AG_UI_TEST_MARIADB_URL`，只指向可丢弃的测试库。未设置 URL 时对应实库用例会跳过。

```bash
uv sync --offline --extra enterprise --extra test
.venv/bin/python -m pytest --no-cov -o log_cli=false -q -q --tb=short \
  tests/unit_tests/gateway/test_ag_ui*.py \
  tests/unit_tests/gateway/test_web_http_edition_mount.py \
  tests/unit_tests/gateway/test_config_repository_order3.py \
  tests/unit_tests/channel/test_web_channel_dual_protocol.py \
  tests/unit_tests/storage tests/unit_tests/enterprise \
  tests/integration/gateway/test_ag_ui_shared_store.py
```

- 上述范围 945 项通过，含每库 8 项真实数据库契约用例。10 个并发请求争用新建或空闲线程均仅一个成功。覆盖败者重试、过期写入、事务回滚、丢失提交回执、长键、大快照和工具审批跨实例回填。
- 两个临时库分别使用生产装配函数 `build_ag_ui_store()`，在企业分布式模式下执行完整 `Database.ensure_ready()`，检查全部 40 个注册表定义对应的表存在，验证占用、释放和回读。
- 本机两个独立 Uvicorn 进程共用真实数据库，按 A → B → A 路由首轮工具等待、逆序整批回填和下一轮消息。每库 20/20 个线程复用各自的会话，20 次重复请求均被拒绝。每库一轮在等待期间重建首进程。该实验预注册两张表并使用模拟认证与共享宿主，验证 HTTP、SSE 和数据库行为。

### 全量单测与基线对照

另以相同 Python 3.12 环境运行 `.venv/bin/python -m pytest --no-cov -o log_cli=false -q -q --tb=short tests/unit_tests`，9209 项通过、17 项跳过、3 项失败。两个失败模块在本分支和 `git archive 05e61212e` 导出的原始基线上分别复跑，均为 41 项通过、3 项失败，断言一致。

| 用例 | 两个版本的结果 |
| --- | --- |
| `tests/unit_tests/channel/test_base_ws_channel_outbound_queue.py:293` | 慢连接触发限额后，检查快连接时收到的事件列表仍为空，期望已有 chat.final |
| `tests/unit_tests/gateway/test_message_normalize_boundary.py:87` | 流式模式 count=1 和 count=2 下待交付计数均为 2，期望为 1 |

本次保留这些基线行为。上述全量单测和定向回归有重叠，不能相加。另已在本地执行 `uv lock --check --offline` 及 `git diff --check`。

## 企业用户面身份路由

同日追加确认，将企业身份路由纳入 P0。企业 runtime 每次 POST 都由 WebChannel 的 `decide_user_plane_http` 核对平台会话、组织和实例准入。实例准入通过后，AG-UI 单独校验 `group_id` 和 `bot_id`，再按 `chat.send` 预检 Agent 资源权限。上述检查都在线程占用和业务扩展之前完成。即使扩展直接应答也会检查权限。既有握手扩展可以额外拒绝请求，不能替代平台身份。

- 线程键按版本、组织、Agent 和用户有序编码，配合 threadId 隔离状态。凭据和组织列表均不持久化。令牌刷新后可续跑，其他身份无法消费原工具结果。
- `session.create`、`history.get`、`chat.send`、`chat.interrupt`（定向取消） 和模型查询触发的 `session.get_metadata` 复用已核验用户、路由与组织列表。由 Runtime 再校验具体操作并选择目标和工作空间。
- 入口拒绝不会占用线程或消耗 runId。占用后若下游明确在派发前拒绝，释放占用并保留待办，重试须使用新 runId。执行已受理或结果不明时沿用原处理策略。
- 个人版与企业非 runtime 配置保留原握手、匿名和线程键规则。个人版沿用已有 SQLite 文件。

### 合并验证

- 在上一阶段命令中增加 WebChannel 用户面 HTTP 和握手、入口覆盖、E2A 代理、Runtime 准入及会话模型与登录测试，共 1196 项通过。包含 MariaDB 和 PostgreSQL 各 9 项真实数据库契约测试。
- 在未安装 openjiuwen-runtime、asyncpg 和 aiomysql 的个人版环境中运行 AG-UI、SQLite、路由与 WebChannel 双协议测试，184 项通过，14 项企业装配测试按条件跳过。
- 在两种数据库上分别启动两个独立的本机 WebChannel 进程，测试令牌刷新、双工具逆序回填、审批等待期间进程重启和第三轮对话。每库 20 个线程均复用各自原会话，60 次执行，20 次重复请求均被拒绝。测试使用真实 E2A 及 Runtime 委托路由逻辑，模拟身份中心、授权数据源、远端路由服务与 AgentServer。
- 全量单测 9264 项通过、17 项跳过、3 项失败。失败用例与上表一致。各组测试有重叠。

## P1 修复与复测

2026-12-18 根据[未派发请求的占用恢复与主备选库复盘](../bugfix/ag_ui/B_20261218_1725_ag-ui-claim-recovery.md)补齐首次选路失败、数据库占用回执超时和部署模式判定。另验证 SQLite 写入时连续取消和既有 WebChannel 的拒绝响应。仅企业 AG-UI 请求新的权限错误映射。

- AG-UI、企业用户面、E2A 代理、Runtime 准入与路由、会话和 WebChannel 定向回归共 1696 项通过，包含双库集成契约。单独复跑 `tests/integration/gateway/test_ag_ui_shared_store.py`，PostgreSQL 16.2 与 MariaDB 10.11.18 各 13 项通过。
- 在不含 openjiuwen-runtime、aiomysql 和 asyncpg 的个人版环境运行 `test_ag_ui*.py`、`test_web_channel_dual_protocol.py` 和 `test_lifecycle_handlers.py`，331 项通过，21 项因缺少企业 Runtime 跳过。
- 两个独立 WebChannel 进程共用一个真实数据库。每库分别在分布式和主备模式完成 20 个线程的 A → B → A 续跑，每种模式各 60 次成功执行、20 次首次选路失败、1 次登记提交后超时、41 次重复运行被拒绝。覆盖刷新令牌、等待审批期间进程重启、双工具逆序回填。主备实验使用配置声明、单副本设置和模拟 Redis 不可用，验证拒绝 SQLite，并通过 Gateway 全部 40 张表的注册流程。身份中心、授权数据、远端 Manager 与 AgentServer 使用替身。
- 每库三轮实验包含一次中间版本验证和两次最终版本验证。只读复核 60 个线程、60 个独立会话、243 条运行登记，所有实验线程都无未释放占用、未完成待办或 blocked 状态。
- 全量范围为 pytest 默认的 `tests/`，关闭覆盖率。Python 3.12.12 默认事件循环下，`test_a_watch_that_is_never_answered_fails_to_open` 单独运行 20 秒仍未退出，develop 与本分支一致。将其单独用 uvloop 运行，两边均通过。其余用例 9973 项通过、17 项跳过、7 项失败。合计 9974 项通过、17 项跳过、7 项失败。定向回归与全量有重叠。
- 在 `git archive 05e61212e` 导出的基线使用相同虚拟环境复测，7 项失败均能复现。除前述 3 项单测外，集成测试 `test_gateway_message_trace.py:563` 的三项 queue_full 场景等待 dropped_frames 超时，`test_gateway_perf.py:46` 的 AgentOS 单流探测返回 remote_error。

### 自动选库验证

2026-12-22 在未设置 AG-UI 专用存储参数的环境中，相关回归 2267 项通过，真实 PostgreSQL 契约 13 项通过。两个 WebChannel 进程共享 PostgreSQL，分别声明主备和分布式部署，均以单副本配置模拟 Redis 不可用。两种模式均拒绝 SQLite，分别完成 20 个线程的跨进程续跑，包含审批期间重启。身份中心、远端 Manager 和 AgentServer 使用替身。个人版独立环境保留旧配置值时 328 项通过，26 项因缺少企业依赖跳过。

### 公共接口兼容性复测

恢复 WebChannel 构建接口和用户面公共门禁后，定向回归 2727 项通过、2 项因依赖未启用跳过。个人版独立环境 359 项通过、26 项因无企业 Runtime 跳过。PostgreSQL 实库契约 13 项通过。主备和分布式模式下各 20 个线程完成双进程续跑，外部服务使用前述替身。授权取消的复现见[占用恢复记录](../bugfix/ag_ui/B_20261218_1725_ag-ui-claim-recovery.md)。

本分支与 develop `c263b6c4f` 的原始锁文件均因缺少同一项基线约束未通过 `uv lock --check --offline`。在两个临时目录分别离线重新解析后，依赖差异只有企业和测试 extra 的 `asyncpg`。本次保留这一项差异，未提交基线的其他锁文件更新。

## 范围偏差和遗留

真实企业身份中心、Manager、Runtime、AgentServer 和 Kubernetes 集群仍需联调。旧 SQLite 数据及未完成审批须在切换前另行处理。未提供历史数据自动迁移、异常占用管理工具或外部工具重放。Runtime 的企业表文档由独立补丁配套。
