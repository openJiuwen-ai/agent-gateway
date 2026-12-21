---
id: D-20261218-1209-ag-ui-shared-thread-store
title: AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案
slug: ag-ui-shared-thread-store
status: in-development
stage: active
approved-date: 2026-12-18
type: D
author: "Yukuan Jia"
author_email: "jiayukuan@huawei.com"
reviewers: []
created: 2026-12-18
updated: 2026-12-18
domain: storage
modules: [channel_manager/protocol/ag_ui, channel_manager/web, storage_assembly, config/enterprise/tables, enterprise/user_plane_auth, message_handler, routing]
files: []
tags: [ag-ui, enterprise, hitl]
scope: 共享会话映射、线程互斥、端侧工具等待点及企业用户面身份路由
related: []
---

# AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案

[JiuwenSwarm #8607](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8607) · P0 实施范围 · 2026-12-18

**范围确认。** 2026-12-18 首次确认在 agent-gateway 的 develop 基线上交付共享存储、原子释放、装配和对应测试。同日完成企业身份独立评估后，确认将第 3.3 节的身份路由一并纳入 P0。历史 SQLite 自动迁移和异常占用管理工具都在本次范围外。

**建议把客户端收到的 `RUN_FINISHED` 作为可续跑的承诺。** 例如 ERP 收到两个待审批的工具调用，第一轮结束后即使原 Gateway Pod 立刻退出，用户也能在另一个 Pod 提交完整的审批结果，继续原会话。审批等待期间无需占用数据库连接，也不占用线程执行权。

首版复用企业 Gateway 的 MariaDB 或 PostgreSQL，个人版保留原 SQLite。沿用现有 AG-UI 1.0 请求体和 SSE 事件，不要求 Ingress 做粘性路由。范围限于**已经提交的轮次和应用侧工具等待点**。运行中的 SSE 迁移、宿主原生审批界面、未知执行的自动重放及外部工具的全局恰好一次执行均不在本次承诺内。

## 1. 需求和设计取舍

| 评审点 | Issue 的建议 | 本方案的决定与依据 |
| --- | --- | --- |
| 持久化 | 抽象存储，优先数据库，可选 Redis | 采用共享关系库。快照、占用和去重在同库提交。首版不引入第二套 Lua 脚本、持久化和故障切换规则 |
| 首次并发 | 先查行加锁，最后 upsert | 改为先确保线程行存在，再锁行判定。两个 Pod 首次看到空线程时，不能让后写者覆盖先写者的执行权 |
| 结束事件 | 复用现有 save | 将保存最终快照与释放占用合为一次条件更新。提交成功后再发送结束事件 |
| 部署 | 按版本和配置选后端 | 分布式企业版从单副本开始就用共享库。数据库不可用时明确报错，避免各 Pod 各自写入本地文件 |
| 异常占用 | 记录时间和 Pod，考虑强制解锁 | 记录执行者、开始时间和当前请求。超时只告警，需核实原执行结果后才可有条件地解除占用 |
| 企业路由 | 以 principal 隔离 | 存储层接收稳定的身份作用域。企业 runtime 模式还须确保会话创建、历史、执行和取消使用同一组可信路由字段 |

### 当前实现的三个约束

1. [Gateway 的 HTTP 入口](https://gitcode.com/openJiuwen/agent-gateway/blob/2e839fe15310793efcfadf231c2f5ca93a8ec9c6/agent_gateway/channel_manager/protocol/ag_ui/http.py#L108) 在未注入存储时打开 `agent/.checkpoint/ag_ui.sqlite3`。[部署模板](https://gitcode.com/openJiuwen/agent-runtime/blob/f38bd81822926a324131939c196ac1451613a157/deploy/jiuwenswarm-ee/templates/gateway.template.yaml#L65) 只共享 `profile/`，默认路径落在 Pod 的临时卷。单纯增加路由亲和无法保障重建后的状态。
2. [流结束逻辑](https://gitcode.com/openJiuwen/agent-gateway/blob/2e839fe15310793efcfadf231c2f5ca93a8ec9c6/agent_gateway/channel_manager/protocol/ag_ui/http.py#L339) 先保存 `pending`，再向客户端发送终帧，最后在 `finally` 释放占用。客户端已经看到成功时，新请求仍有机会遇到 `THREAD_BUSY`。扩展直接回复路径也有同样的顺序。
3. [ThreadStore](https://gitcode.com/openJiuwen/agent-gateway/blob/2e839fe15310793efcfadf231c2f5ca93a8ec9c6/agent_gateway/channel_manager/protocol/ag_ui/store.py) 明确保留结果未知的执行权。Gateway 进程退出与下游停止执行是两个独立事实。审批可能已经生效，不能通过 TTL 到期推断可以重试。

## 2. 两次请求如何衔接

```mermaid
sequenceDiagram
    participant C as ERP
    participant A as Gateway A
    participant D as Gateway 共享库
    participant B as Gateway B
    participant H as AgentServer
    C->>A: POST thread T, run R1
    A->>D: claim(T,R1) 登记请求 Q1
    A->>H: 首次创建 session S，使用稳定 create_token
    A->>D: 保存 S，保留 Q1
    A->>H: chat.send(S,Q1)
    H-->>A: accepted
    A->>D: 保存已接收的输入引用，保留 Q1
    H-->>A: 端侧工具调用
    A-->>C: TOOL_CALL_START / ARGS / END
    H-->>A: waiting_client_tools 与完整中断映射
    A->>D: 同一事务保存消息引用、pending，清空 active
    D-->>A: COMMIT 成功
    A-->>C: RUN_FINISHED
    Note over C,D: 等待审批，可重启 A
    C->>B: POST T, R2，历史 + 整批 tool 结果 + state
    B->>D: claim(T,R2) 取得 S、pending 和新请求 Q2
    B->>H: history.get(S) 核对消息引用
    B->>H: chat.send(S,Q2) 携带原生中断答案
    H-->>B: accepted
    B->>D: 消费旧 pending，保存新增引用，保留 Q2
    H-->>B: completed 或下一批 waiting_client_tools
    B->>D: 原子保存终态并释放 Q2
    D-->>B: COMMIT 成功
    B-->>C: RUN_FINISHED
```

客户端以 `RUN_FINISHED` 为本轮完成信号，单个 `TOOL_CALL_END` 只表示该调用参数结束。第二次 POST 保持相同身份和 `threadId`，使用新 `runId`，保留原消息 ID、角色和顺序，只追加整批 `role=tool` 结果，并显式携带最新 `state`。不混发新用户输入，不使用 AG-UI `resume`。

[输入适配器](https://gitcode.com/openJiuwen/agent-gateway/blob/2e839fe15310793efcfadf231c2f5ca93a8ec9c6/agent_gateway/channel_manager/protocol/ag_ui/adapter.py#L114) 继续校验完整批次并以调用 ID 查出 `interrupt_id`，构造 `source=client_tool_interrupt` 和 `answers`。缺项、重复、未知结果仍返回 `409 TOOL_RESULTS_MISMATCH`，历史不符仍返回 `409 HISTORY_MISMATCH`，均不得丢弃原待办。

## 3. 存储边界与装配

### 3.1 接口

沿用 `attach_ag_ui_routes(..., store=...)`。由 WebChannel 在装配时注入实例，HTTP 层负责协议校验、宿主交互和 SSE 顺序。存储实现负责事务、去重和所有权校验。建议在 `ag_ui/store.py` 定义以下异步协议，域对象仅表示内部数据形状。

```python
class ThreadStoreProtocol(Protocol):
    async def claim(self, key: ThreadKey, run_id: str) -> Claim: ...
    async def load(self, key: ThreadKey) -> tuple[Snapshot, str | None]: ...
    async def save(self, claim: Claim, snapshot: Snapshot, *, release: bool = False) -> None: ...
```

- `Claim` 携带不可变的线程键、服务端新生成的 `request_id` 和本次读出的快照。写入权限仅来自该令牌。只读 `load` 用于核验和诊断，不允许据此直接执行。
- 个人版保留同步 `ThreadStore(path)`、原表及现有注入方式，增加薄异步适配器。SQLite 的每次完整事务在同一工作线程内完成，若异步调用被取消，先确认本次写入结果再清理。旧同步调用方不必改成 `await`。
- 企业版新增 `DbThreadStore`，复用 [Gateway DB 初始化](https://gitcode.com/openJiuwen/agent-gateway/blob/2e839fe15310793efcfadf231c2f5ca93a8ec9c6/agent_gateway/enterprise/db/database.py) 和 [Runtime 的事务接口](https://gitcode.com/openJiuwen/agent-runtime/blob/a359e1eacacd7de75f229040c43ddc59d006e266/foundation/openjiuwen_runtime/foundation/db/sqlalchemy_handler.py#L119)。用 `handler.get_table()` 和 `async with handler.get_engine().begin() as conn` 在同一连接上完成每次事务。独立提交的通用 CRUD 接口无法保证两表一起回滚。复用已有连接池与关闭流程，个人版不导入企业驱动。

### 3.2 后端选择

建议新增 `AGENT_GATEWAY_AG_UI_STORE_BACKEND=auto|db|sqlite`，默认 `auto`，只在启动时解析。测试和嵌入式调用可直接传入存储实例。官方镜像在开始接流量前完成配置和表结构检查。

| 运行环境 | auto 的选择 | 配置错误的处理 |
| --- | --- | --- |
| 个人版 | 原路径 SQLite，保留 `store_path` | 首版显式指定企业 db 时提示不支持 |
| 企业分布式，或已知多副本 | 共享 Gateway DB，包含当前仅 1 个 Pod 的分布式部署 | 显式 SQLite、缺少共享库、实际 handler 为 SQLite、表不可用均拒绝就绪 |
| 企业单机 | 已配置共享库时用 db，明确使用本地 SQLite 的单机形态沿用 SQLite | 显式 db 缺配时启动失败。单机 SQLite 不承诺 Pod 漂移恢复 |

[企业 ConfigMap](https://gitcode.com/openJiuwen/agent-runtime/blob/f38bd81822926a324131939c196ac1451613a157/deploy/jiuwenswarm-ee/templates/gateway-env.configmap.template.yaml#L10) 已注入 `DEPLOYMENT_MODE=distributed`、`GATEWAY_DB_*` 和 `GATEWAY_PG_SCHEMA`。建议标准模板显式设为 `db`。当前 `GATEWAY_REPLICAS` 用于渲染 Deployment，模板没有把它注入进程。不能只依据它或 Redis 是否存在选库。启动时核实最终方言、库名和 schema，所有副本从同一可读写主库读写。运行中断库不降级到本地文件。

### 3.3 企业身份和路由（2026-12-18 追加确认）

[当前入口](https://gitcode.com/openJiuwen/agent-gateway/blob/2e839fe15310793efcfadf231c2f5ca93a8ec9c6/agent_gateway/channel_manager/protocol/ag_ui/http.py#L62) 从握手中取 `user_id`，未配置认证时使用 `anonymous`。[AG-UI 后端](https://gitcode.com/openJiuwen/agent-gateway/blob/2e839fe15310793efcfadf231c2f5ca93a8ec9c6/agent_gateway/channel_manager/protocol/ag_ui/backend.py#L24) 当前显式传入的是用户 ID。[企业委托路由](https://gitcode.com/openJiuwen/agent-gateway/blob/2e839fe15310793efcfadf231c2f5ca93a8ec9c6/agent_gateway/southbound/orchestration/delegated/router.py#L230) 需要可信的组织、机器人和用户三元组。其余中间件是否在目标部署补齐字段，需通过真实请求验证。

1. 企业 runtime 使用 WebChannel 的 `user_plane_enabled()` 和 `decide_user_plane_http`。每个 POST（含回填）只认证一次平台会话。把多值请求头、query 和 2 MiB 上限内的原始 JSON 顶层声明交给同一个门禁核对。要求组织和机器人，保留现有无组织语义。个人版及其他模式沿用原握手和存储键。
2. 在访问线程和执行扩展前，用已有 Agent 授权器按 chat.send 预检。只依赖下游授权会让扩展直返绕过资源检查，且提前消耗 runId。接受每轮额外一次资源读取，保留下游对实际操作的再次授权。拒绝或不可用时直接返回 401、403 或 503，禁止匿名回退。
3. 从一次判定中只取可信用户、组织、机器人和组织列表。按版本化三元组和 threadId 定位线程，runId 在该线程内去重。凭据、权限列表和路由地址均不落入线程。令牌刷新后同一身份可续跑，切换用户、组织或机器人不得读取原审批。
4. 复用 `build_message_metadata`，确保真实用户、routing 和 user_groups 一致地传给创建、历史分页、消息、定向取消及可能发生的 session.get_metadata 查询。业务参数不能替换路由。由现有 Runtime 负责授权、实例选择和工作空间。仅明确派发前拒绝可以安全释放并保留原待办，执行结果未知时沿用保守策略。
5. 验收包括真实信封解析、撤权、跨副本工具回填、部署模式兼容、认证扩展与跨域预检。身份中心、Manager 和宿主的真实环境联调需和本地模拟验证分开记录。

企业用户面规约将 AG-UI 列为受保护的 HTTP 入口。预检额外允许组织、机器人和用户声明头。`state`、`forwardedProps` 和未核验的请求头不能指定已认证身份。

## 4. 数据模型与并发控制

### 4.1 两张新增企业表

逻辑线程键为 `(scope, threadId)`，逻辑去重键为 `(scope, threadId, runId)`。沿用每个逻辑 Gateway 独立数据库的部署约定。若多个逻辑 Gateway 共库，将稳定实例标识纳入 scope，禁止使用 Pod 名。按 [企业表注册约定](https://gitcode.com/openJiuwen/agent-gateway/blob/2e839fe15310793efcfadf231c2f5ca93a8ec9c6/agent_gateway/config/enterprise/tables/table_init.py) 新增两份 `TableDefinition`，保留预留列和原有表结构。

| 表 | 关键字段 | 约束和含义 |
| --- | --- | --- |
| `ag_ui_threads` | `thread_key`、`key_json`、`snapshot_json`、`active_request_id`、`revision`、`claimed_at`、`owner_pod`、`updated_at` | `thread_key` 主键。空 active 表示无执行者。revision 每次写递增。时间和 Pod 仅用于排障 |
| `ag_ui_runs` | `run_key`、`thread_key`、`run_id_json`、`request_id`、`created_at` | `run_key` 主键，按 `thread_key` 建索引。线程有效期内保留已登记的运行，不单独按 TTL 删除 |

当前校验仅要求线程和运行 ID 非空。为避免长字符串复合索引和排序规则改变 ID 语义，建议把版本化、固定字段顺序的 JSON 数组无损编码为 UTF-8，对两个逻辑键分别计算 SHA-256 摘要，取小写十六进制字符串作为长度为 64 的索引键。原值保存在长文本中，命中后精确复核，不裁空格、不折叠大小写。摘要相同但原值不符时拒绝操作并报警。

`snapshot_json` 使用框架的 `longtext`，含 `schema_version`、`create_token`、`session_id`、有序消息引用、`pending=[{id, interrupt_id}]` 和 `blocked`。保留消息引用中的 `local`、`tool_call_id` 和对应请求 ID。Gateway 无需复制消息正文、审批结果、工具参数、应用状态或凭据。宿主负责真实对话历史和中断。快照不可解析或版本不支持时停止推进并报警，禁止当新线程处理。

### 4.2 claim 的原子边界

初始空线程尤其容易出现竞争。若 A、B 都查询到空行，且分别带 R1、R2，两条运行记录互不冲突。此时无条件 upsert 当前执行者可能让两者都进入宿主。行锁锁住的是查到的行，不能依赖不同数据库对空结果的锁行为。参见 [PostgreSQL 行锁](https://www.postgresql.org/docs/current/explicit-locking.html#LOCKING-ROWS) 和 [MariaDB FOR UPDATE](https://mariadb.com/docs/server/reference/sql-statements/data-manipulation/selecting-data/for-update)。

在同一短事务内按以下顺序执行。

1. 以线程主键尝试插入初始行，包含稳定 `create_token`。已存在时保持原值。PostgreSQL 用 [ON CONFLICT DO NOTHING](https://www.postgresql.org/docs/current/sql-insert.html)，MariaDB/InnoDB 用 [ON DUPLICATE KEY UPDATE](https://mariadb.com/docs/server/reference/sql-statements/data-manipulation/inserting-loading-data/insert-on-duplicate-key-update) 仅将主键赋为自身。不能覆盖已有快照或 active。
2. 按主键 `SELECT ... FOR UPDATE`，复核逻辑键。先判 active，再判 blocked，最后判重复运行。按顺序返回 409 `THREAD_BUSY`、`HISTORY_INCOMPLETE`、`DUPLICATE_RUN`。因此同一 run 仍在执行时以 busy 优先。
3. 在锁内登记新 run 及唯一的服务端 `request_id`，写 active、所属 Pod、时间并递增 revision。只将运行键的确切重复映射为 `DUPLICATE_RUN`。主键冲突后先回滚，再核对原键。其他完整性异常按存储故障处理。
4. 提交后返回 Claim。任何一步失败整体回滚，抢占失败者可以重用自己的 runId。**一旦 claim 成功，后续输入校验失败也保留该 runId**，修正请求应换新 runId。仅对确认已回滚的死锁、序列化失败做有限次事务重试，不重试下游执行。

### 4.3 保存和释放

保存时用下列条件更新，`next_active` 在中间保存时保持原令牌，在释放时置空。释放同时清空占用诊断字段。revision 递增使内容相同的保存也实际修改一行。

```sql
UPDATE ag_ui_threads
SET snapshot_json = :snapshot, active_request_id = :next_active,
    revision = revision + 1, updated_at = :now,
    owner_pod = :next_owner, claimed_at = :next_claimed_at
WHERE thread_key = :thread_key AND active_request_id = :request_id
```

只有一行更新才成功。旧执行者不得写入或释放后来者的线程。同一请求内部的保存必须串行等待。持有数据库行锁的时间仅涵盖当前事务，模型调用、SSE 输出和人工审批均不持锁。

## 5. 提交、断线和恢复

| 时点 | 持久化动作 | 后续行为 |
| --- | --- | --- |
| 首次建会话 | 用稳定 `create_token` 创建会话，写回 `session_id`，保留 active | 保存成功方可派发聊天，后续轮次复用原会话 |
| 历史或输入校验失败、宿主明确拒收 | 释放本次 active，保留原消息引用和 pending | 允许修正后用新 runId 提交 |
| 宿主确认 `accepted` | 追加本轮输入引用并清空已消费的旧 pending，保留 active | 在此前不能提前消费审批批次 |
| 宿主确认 `completed` 或 `waiting_client_tools` | 校验最终投影与宿主中断集合一致，追加输出引用，保存下一批 pending 或空列表，原子释放 active | 确认提交成功才发送 `RUN_FINISHED`。扩展直接回复也按此顺序完成，成功后 `finally` 不再写库 |
| 已派发后断线、超时或宿主结果不明 | 按原 `session_id + request_id` 定向取消，记录 `blocked=true` | 确认停止后释放，下一轮得到 `HISTORY_INCOMPLETE`。未确认时保留 active，下一轮得到 `THREAD_BUSY` |
| 提交成功后终帧发送失败 | 保留已提交的快照和 run 记录 | 不撤销、不取消已成功的运行，不重放。客户端若缺失完整历史，需先对账 |
| Gateway 突然退出 | 已提交的等待点无 active，可由其他副本直接读取。未完成的执行保留占用 | 进入下述排查流程，不能据 Pod 消失就认定宿主已停止 |

[宿主代码](https://gitcode.com/openJiuwen/jiuwenswarm/blob/54a9ca18986d76b9380f9b630313060e923dc407/jiuwenswarm/server/runtime/agent_adapter/interface_deep.py#L20863) 的一条执行路径会在发出等待状态前提交会话，并提供待办映射。共享 ThreadStore 只能恢复 Gateway 一侧。真实部署仍须按相同作用域和 session 路由到可读取原历史及中断的宿主。若宿主丢失状态，明确失败，禁止悄悄创建第二个会话。

**故障处理。** `claim` 或终态提交期间的任务取消要做有时限的清理保护。存储故障发生在开流前时建议返回 503，开流后尽力发 `RUN_ERROR`。若 COMMIT 回执丢失，从主库按该请求重新核验去重记录、active、快照及版本。无法证明提交结果时保留现场，不发送成功事件，不盲目释放或重新派发。禁止因旧请求清理失败而取消新请求。

**残留占用。** 建议提供受控的诊断和处置命令，按线程、原 request_id 和 revision 核对当前占用。超时仅触发告警。确认原执行者已退出或被隔离后，查证宿主历史和目标执行结果。能完整重建终态时以相同条件补写并释放，已确认停止但历史不完整时设 blocked 并释放。仍不确定时维持占用。条件变化立即中止，记录操作者、依据和处理结果。没有可靠查询接口时由运维核验，首版不开放无条件解锁 HTTP API。

## 6. 交付与切换

1. **协议层先行。** 抽出异步适配器，统一原生结束、扩展短路、请求准备失败、断线和响应未启动时的清理，补充终帧竞态测试。保留 SQLite 文件、既有接口和错误优先级。
2. **企业库与身份接入。** 注册表，增加事务实现、启动配置和就绪检查。复用 WebChannel 用户面认证与 Runtime 委托路由。同步 Gateway 中英文接入指南和 Runtime 企业版数据库表结构说明。
3. **初次切换。** 先盘点所有旧 Pod 的 SQLite。暂停 AG-UI 新请求，排空执行，保留旧 Pod 直至完成导出。对仍有效的线程，按可信身份映射一次性导入快照和全部 run 记录。多份数据冲突、身份不明、有残留 active 的线程逐个核验，不按最后写入时间合并。无存量时可跳过导入。
4. **验证和回退。** 对账线程数、运行记录数、待办映射和抽样历史，确认所有接流量实例都读写同一库后再放量。首次切换禁止旧 SQLite 实例与新 DB 实例同时处理同一批线程。共享库产生新写入后只能回退到兼容该库的镜像，或先停流完成反向迁移。后续兼容版本支持正常滚动升级。

建议监控 claim 延迟、冲突原因、占用时长、条件更新失败、取消未确认和快照大小。审批等待时间单独统计，避免把正常长审批当成残留锁。指标标签不含用户、线程或请求 ID，日志不记录审批正文和凭据。

## 7. 验收计划

| 验证层 | 操作 | 通过条件 |
| --- | --- | --- |
| 现有行为 | 复跑 `tests/unit_tests/gateway/test_ag_ui_store.py` 和 `test_ag_ui.py`，再共用契约用例测三种库 | 个人版无新增外部依赖，旧文件可读，创建令牌稳定，断线和历史错误语义不变 |
| 终帧竞态 | 在 A 向 ASGI 发送 `RUN_FINISHED` 时暂停清理，立即让 B 回填。再在同一时点终止 A | B 直接完成，宿主只建一个 session。B 完成后重发同一 run 返回 `DUPLICATE_RUN`。旧 A 不得写回 B 的状态 |
| 双库并发 | MariaDB、PostgreSQL 分别以 10 个独立连接同时抢同一新线程和已有空闲线程，首个成功者保持占用直到其他请求结束 | 各 1 成功、9 个 `THREAD_BUSY`。失败者的 runId 未被消耗。不同线程能并行，旧令牌不能写回或解锁 |
| 回滚与故障 | 在登记 run 后、更新线程前注入失败。另测 COMMIT 回执丢失、断库、取消未确认和旧进程晚到 | 确认回滚后可重试，无孤立 run。结果未知时无自动重放、假成功或本地库回退 |
| 数据和隔离 | 长 ID、大小写和尾空格、超过 64 KiB 快照、相同 ID 不同作用域、撤销权限 | 不截断、不串会话。未获准访问不改变线程 |
| 端到端 | 关闭粘性路由，先定向 A→B，再随机路由执行 20 轮多工具审批。覆盖等待期间滚动重启、单副本重建及第三轮普通对话 | 每轮记录实际 Pod 和宿主会话，确认真正跨 Pod。20 轮全部复用各自原会话，回填匹配原中断，第三轮历史通过，无重复执行 |
| 部署与升级 | 检查分布式单副本、扩容、单机、缺配、混版本及导入冲突 | 选库符合第 3 节，错误配置不接流量。冲突记录保留待核验 |

## 8. 联调前需明确的部署信息

- ERP 入口是否能在每轮传递平台凭据、组织和机器人声明，目标 AgentServer 能否按原 session 恢复待办。
- 是否有需要跨首次升级保留的存量审批。若旧 Pod 已销毁且没有可恢复备份，新增存储无法复原已丢失的映射。

本方案对照 [JiuwenSwarm 54a9ca1](https://gitcode.com/openJiuwen/jiuwenswarm/blob/54a9ca18986d76b9380f9b630313060e923dc407/pyproject.toml)、[Gateway 2e839fe](https://gitcode.com/openJiuwen/agent-gateway/tree/2e839fe15310793efcfadf231c2f5ca93a8ec9c6) 和 [Runtime f38bd81](https://gitcode.com/openJiuwen/agent-runtime/tree/f38bd81822926a324131939c196ac1451613a157)。主仓依赖锁定的 Gateway 为 `c90c20b`，同样存在终帧与释放分开的逻辑。上游新版增加了 `load` 和事件投影，发布时需统一验证实际镜像、依赖版本和扩展路径。
