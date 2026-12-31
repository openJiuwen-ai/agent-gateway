---
id: D-20261229-0928-enterprise-storage-rollback
title: 企业存储装配失败与取消回滚设计方案
type: D
slug: enterprise-storage-rollback
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: [用户]
approved-date: 2026-12-29
created: 2026-12-29
updated: 2026-12-29
domain: storage
modules: [storage_assembly, enterprise/db, config_poll, application]
files:
  - agent_gateway/storage_assembly/setup.py
  - agent_gateway/storage_assembly/db_connection.py
  - agent_gateway/enterprise/db/database.py
  - agent_gateway/config_poll/scheduler.py
  - agent_gateway/application/services.py
tags: [startup, rollback, cancellation]
scope: 从存储装配开始到上下文交接，及其配对释放；不回滚持久化数据或重排整个应用的停机顺序。
related: [D-20261218-1209-ag-ui-shared-thread-store]
---

# 企业存储装配失败与取消回滚设计方案

## 1. 设计定位

网关启动到一半被取消时，谁来收回已经连上的数据库和已经注入的仓储？
建议由创建它们的存储装配层负责，直到成功返回上下文。应用只接手确实拿到的资源。
这里的「回滚」是撤销进程内的装配，不是撤销数据库事务。

## 2. 背景、目标与范围

### 2.1 当前行为

`app_gateway` 经 `application.single.run_single` 进入 `application.services._assemble_services`。
企业版先初始化 Redis，再等待 `start_gateway_storage`。只有等待返回后，应用才登记 `cleanups["storage"]`。
此时还没有创建 `MessageHandler`，也没有开放 Web 监听。以下窗口不能靠外层的回滚顺序修复：

| 位置与触发条件 | 当前可见状态 | 目标 |
| --- | --- | --- |
| `Database.ensure_ready` 在连接或逐表注册时失败 | `create_handler` 已缓存对象，但 `GatewayDbConnection` 尚未拿到就绪句柄 | 清除本次新建的未就绪句柄，下一次能重新初始化 |
| `setup_gateway_storage_repositories` 构造 memory 仓储失败 | SessionMap、channel、permissions、logging 已能从进程入口读到 | 所有工厂成功后才写入口 |
| `start_gateway_storage` 在审计、集群身份或脱敏冷加载期间被取消 | 企业表等仓储已注入，应用没有上下文可清理 | 撤销本次注入、释放本次连接，原样传出取消 |
| 两个上下文先后装配，旧上下文后退出 | `Database.current()` 是同一实例；现有 teardown 无条件停止轮询、清空入口并关闭库 | 禁止第二个全局发布者，过期清理不能影响新一轮 |
| 两开关全关且无绑定要求，随后其他服务失败 | `start` 返回 `None`，应用仍登记 teardown；该函数先清全局，再对 `None` 调用 `shutdown` | 没有上下文就不登记清理 |

### 2.2 边界

覆盖 `start_gateway_storage`、完整 setup、仅 SessionMap 的兼容 setup、调用方传入上下文的
`wire_enterprise_persistent_repositories[_async]` 及其配对释放。只调整应用层的空值交接。
不改企业准入、表结构、数据格式、Redis 客户端归属、配置轮询的表序和快照算法。
不接管 `TeamStoreActor` 的独立连接、其他进程或整个应用的退出流程。

## 3. 约束与确认结论

- **已核实**：进程入口各存一份对象，企业表入口是按名称索引的字典。冷加载从这些入口读取。
  `config_poll.db` 每轮取 `PersistentStore`；AG-UI、Cron 的 DB 调度和 `storage/backends/db/reader.py`
  还会直接调用 `Database.current().ensure_ready()`。仅比较 `StorageContext` 身份不能证明数据库归属。
- **适用前提**：服务图在同一事件循环内启动、运行、停机。正常入口在存储交接后才启动依赖它的服务，
  释放前先停用这些服务。工作区单实例锁不等同于进程内重复调用保护。仓内没有找到第二套 CLI 装配流程；
  对外导出的同步桥接和嵌入入口仍需兼容，不推断外部使用者只有一种。
- **已确认**：同一进程只允许一个全局发布者，冲突时抛 `StorageUnavailableError`，
  先释放再重试；允许复用已就绪数据库，不夺取原持有者的关闭权。若宿主需要多套配置同时生效，
  必须先为消费者引入查找范围，不能以全局覆盖模拟隔离。
- **已确认**：回滚保证限于装配资源。已经应用的审计设置、身份缓存与脱敏规则仍由原模块管理，
  不还原历史快照；重试按原顺序重读。跨租户或换库重启不能依赖本方案清除这些业务缓存。

## 4. 总体方案与设计取舍

### 4.1 方案概览

装配层为一次调用保留一份记录，直到对应的 teardown 完成。它只记自己获得的资源和写入的对象，
不充当业务查询入口。数据库和轮询器各自判断能否释放，装配层不读它们的私有字段。

```mermaid
flowchart TD
    A[解析版本和开关] -->|不需要上下文| N[返回 None]
    A -->|需要上下文| B[登记装配身份]
    B -->|已有发布者| X[拒绝新调用]
    B -->|成功| C[准备连接并校验绑定]
    C -->|只校验绑定| G[交接上下文]
    C -->|需要仓储| D[构造全部目标仓储]
    D --> E[同步写入并记录对象身份]
    E -->|直接 setup| G
    E -->|企业启动| F[依次冷加载并按需启动轮询]
    F --> G
    C -->|失败或取消| R[按归属清理]
    D -->|失败| R
    E -->|写入失败| R
    F -->|取消或致命错误| R
    R --> P[重抛原始异常]
    G -->|对应 teardown| T[按同一记录清理]
```

「写入」使冷加载能读到仓储；「交接」才把清理义务转给调用方。两者之间可能挂起。
方案保证失败返回时的资源状态，不承诺其他代码在冷加载期间看不到已完整写入的仓储。

### 4.2 关键决策

| 决策 | 依据与代价 | 对应验证 |
| --- | --- | --- |
| D-01 装配层集中准备、发布和撤销 | 工厂不再决定全局写入顺序。新增仓储时在同一处声明构造、读取和写入，清理从本次写入记录反推。代价是拒绝重叠装配 | V-02、V-04、V-06 |
| D-02 数据库按句柄归属释放，轮询按启动身份停止 | 单例存在不代表连接已建立，`start()` 成功返回也不代表新建了轮询任务。各自需要区分新建、借用和过期释放 | V-01、V-05、V-07 |
| D-03 以返回为交接点 | 不把半成品交给应用，不在服务层复制存储内部步骤。取消需要等待清理，可能延长失败返回时间 | V-03、V-08、V-09 |

### 4.3 替代方案与排除理由

| 候选 | 本次不选的原因 | 重新评估条件 |
| --- | --- | --- |
| R-01 捕获异常后直接调用现有 teardown | 会停止既有轮询、清空无关注入并关闭共享句柄，`ctx` 还可能不存在 | 仅在所有资源都可证明为本次独占时成立 |
| R-02 保存整份全局快照，失败时覆盖回去 | 挂起期间新注入的对象会被冲掉；快照也不能恢复断开的连接 | 所有写方统一使用有版本的状态容器时再评估 |
| R-03 让冷加载显式接收仓储，最后一次性发布 | 能缩短全局可见窗口，但要同步调整审计、身份、脱敏及其回退路径，仍不能撤销已应用的业务状态 | 若要求交接前完全不可见，再单独设计读取与应用的分离 |

## 5. 详细设计

### 5.1 入口和状态归属

沿用 [setup.py](../../../../../agent_gateway/storage_assembly/setup.py) 和包入口的导出、参数及成功返回值。
`start` 与 `setup` 共享同一个内部装配过程，不嵌套创建两份记录。

| 入口 | 何时成功交接 | 失败时谁负责 |
| --- | --- | --- |
| `start_gateway_storage(cfg)` | 个人版直接返回 `None`；企业版完成必要的绑定校验、仓储注入和可选初始化后返回 | 装配层处理返回前的一切失败；应用只登记非空结果 |
| `setup_gateway_storage_repositories(cfg)` | 写入所选入口后返回，不冷加载、不启轮询；全关返回 `None` | 装配层 |
| `setup_session_map_repository(cfg)` | 只写 SessionMap，不附加企业表；开关关闭返回 `None` | 装配层；沿用 `teardown_session_map_repository` 配对 |
| `wire_enterprise_persistent_repositories_async(ctx, cfg)` 及同步包装 | 个人版不操作；企业版为传入的 `ctx` 接线，成功后仍由调用方显式 teardown | 只撤销本次增量；不关闭调用方传入的 `ctx` |

拟在 `storage_assembly/setup.py` 内部用 `_StorageAssembly` 表示一次装配，持有唯一身份、
`ctx`、本次创建的 DB 适配器（如有）、已写入的绑定、接手的轮询器及唯一清理任务。
沿用 `StorageContext.persistent()` / `shutdown()`，不让 `storage` 基础层识别版本或导入装配层。
不把记录塞进 `StorageContext` 的私有字段。状态只存在于进程内：

| 状态 | 允许的操作 | 下一状态 |
| --- | --- | --- |
| 空闲 | 需要上下文时先占位，再创建资源；纯跳过不占位 | 准备中 |
| 准备中 | 准备 DB 和仓储；只做绑定时可直接交接 | 已注入、已交接或清理中 |
| 已注入 | 仅启动入口继续冷加载、启动轮询；直接 setup 即可交接 | 已交接或清理中 |
| 已交接 | 接受匹配上下文的释放，或同一上下文显式补接线 | 清理中；补接线结束仍为已交接 |
| 清理中 | 重复释放等待同一任务，不允许下一轮抢占 | 确认撤销后回到空闲，否则进入清理受阻 |
| 清理受阻 | 记录无法确认终态的任务或绑定，拒绝新装配；不对新对象重放旧清理 | 由宿主重启进程恢复 |

占位、匹配和换状态用短同步临界区；不在其中等待 I/O 或调用工厂。与其他装配冲突时立即失败，
不排队等待旧网关退出。同步桥接可能另起线程，不能跨循环等待旧任务；跨循环并发修改明确拒绝。
同一上下文补接线期间也需占位，竞争的写操作明确失败。同循环释放先等待补写完成再清理，
避免应用退出时漏掉这一轮；不允许释放与补写交错。
`None`、未知或已经完成释放的上下文不能触发全局清理，也不替外部调用者关闭私建的上下文。

### 5.2 准备和发布

1. 沿用 `_storage_flag` 的配置优先、环境变量次之、默认开启规则。每轮只确定一次开关，
   轮询也使用同一结果。下表仅适用于企业版 `start` 和完整 setup。
2. 按现有 edition 工厂准备上下文，等待 `ctx.persistent()`，再在局部构造所有目标对象。
   每一项绑定记录其 getter、setter 和目标对象；企业表沿用 `ENTERPRISE_RECORD_STORE_NAMES`，
   按名称使用单项 getter/setter，不用会清空整个字典的批量替换或清空入口。
3. 首次写入前统一核对目标槽位。若已有其他来源的对象，拒绝覆盖；不在目标集合内的槽位保持原样。
   同一上下文补接线时复用已登记且身份吻合的对象，只补缺项，不用新对象覆盖旧绑定。
   独立 `wire` 遇到同一个 `PersistentStore` 可以借用，不把该槽记为本次新增。调用方仍负责
   在原有借用者退出后再 teardown；仅调用 `ctx.shutdown()` 不能替代撤销接线。
4. 在同一事件循环内同步写入，中间不 `await`。每次调用 setter **前**登记拟写对象，
   即使 setter 写后抛错也能按身份撤销。撤销时逐项逆序检查 `get() is installed`，
   仍属于本次才置空。补接线失败只退到本次开始前的记录长度。
   这不是跨线程事务；业务模块直接调用 setter 不获得并发写入保证。

| SessionMap | repositories | 注入范围 | `start` 额外动作 |
| --- | --- | --- | --- |
| 关 | 关 | 无 | `load_gateway_link_profile()` 返回非空时仍建上下文并强制校验；否则返回 `None` |
| 开 | 关 | SessionMap、企业表 | 三项冷加载，不启动轮询 |
| 关 | 开 | 四个配置仓储、PersistentStore、企业表 | 三项冷加载，按原策略启动轮询 |
| 开 | 开 | 上一行再加 SessionMap | 同上 |

普通 `Exception` 仍按原边界处理：审计、身份、脱敏各自尽力加载，互不阻断；
轮询配置或启动异常只告警。不得把数据库、工厂、绑定校验、发布冲突或 `CancelledError`
并入这些降级分支。个人版显式 setup 仍用文件后端，不能因引入记录而提前加载企业 DB 依赖。

### 5.3 数据库：连接归属与就绪

保留 `Database.current()` 的单例身份。`GatewayDbConnection` 的实例锁只能保护一个适配器，
跨适配器的判定放到 `Database`。以下为仓内协作接口草案，不扩展 `PersistentDbConnection` 协议：

| 目标签名 | 行为 |
| --- | --- |
| `async def acquire_storage(self, owner: object, *, log_prefix: str = "") -> DBHandler` | 在 `_ready_lock` 下复用已有就绪句柄或完成首次初始化，按本次打开的唯一令牌登记使用者 |
| `def publish_storage(self, owner: object) -> None` | 新建句柄交接时同步解除暂用状态；只认当前令牌，对借用者不改变原归属 |
| `async def release_storage(self, owner: object) -> None` | 在同一锁下移除该令牌。仅在最后一个适配器释放且该句柄由适配器新建时断连；旧令牌无效 |

`Database.ensure_ready` 和 `acquire_storage` 共用锁内初始化逻辑，不能嵌套获取同一把锁。
新建连接在初始化、连接或逐表注册失败时，由数据库在放开锁前尝试断连，清除该句柄及
`tables_registered`，再传播原错。已经存在但尚未就绪的外部句柄不能当作本轮新建资源销毁；
对来源不明的半初始化状态明确拒绝，交给其创建者先关闭。仅创建了 `Database.current()` 空对象不算占用。

新建句柄在交接前只供本轮适配器使用。其他 `ensure_ready`、适配器获取及同步的 `handler` /
`create_handler` 路径不能绕过暂用状态取到它；异步调用先经过就绪锁，仍在暂用时快速报错，不等待冷加载回调。
锁内建连使用内部构造路径，不经受保护的公开方法递归进入。关闭时先标记不可借用，再等待断连，
不能从原 `ensure_ready` 快速路径返回正在关闭的句柄。
`close` / `release` 与获取串行，活动令牌存在时拒绝外部强制释放，不能先清 `_current`。
原来由直接调用者初始化的就绪句柄保持外部所有，最后一个借用者退出也不关闭它。
成功交接后才进入的 Cron、AG-UI 等直接消费者仍依赖服务图的停机顺序，不为每次查询计数。

装配工厂在建立 `DbPersistentBackend` 时保留所建 `GatewayDbConnection` 的引用，
不从 backend 反查连接。每次打开使用独立令牌，先获取再按原规则校验 link profile，
校验通过才缓存适配器的 `_handler`。校验失败或被取消时适配器释放已取得令牌。
由装配层创建的连接延迟到交接时才发布；独立使用的适配器在自身校验通过时即发布。
`close()` 只释放自己实际持有的令牌并清本地引用；重新打开重新绑定 `Database.current()`。
不改变多副本禁用 SQLite、绑定验证失败中止启动或已有表的处理规则。

### 5.4 轮询与清理

仅当启动路径需要配置仓储时获取调度器。拟由 `ConfigPollScheduler` 在现有 `_lifecycle_lock`
内提供 `async def start_owned(self, owner: object) -> bool` 和
`async def stop_owned(self, owner: object) -> None`，复用原 `start()` / `stop()` 的任务管理逻辑。
禁用或已在运行时返回 `False`，不接管原任务；确实新建时才写入任务及对应身份并返回 `True`。
旧身份不得停止后来重启的任务。创建任务失败不能留下 `_running=True` 或未关闭的协程。
原无参接口和返回值不变，普通 stop 清除对应身份。

装配记录在等待启动前就保存调度器和本轮身份。等待锁时被取消也可以安全调用 `stop_owned`。
启动抛普通异常时先收回可能已创建的本轮任务，再沿用告警策略；未接触轮询的路径不在退出时现取单例。
外部已有的轮询仍由外部管理，不承诺它能与另一套配置并行消费同一个全局 store。

```mermaid
sequenceDiagram
    participant App as 应用
    participant S as 存储装配
    participant P as 配置轮询
    participant DB as 数据库
    App->>S: start_gateway_storage
    S->>DB: 获取新句柄或借用就绪句柄
    S->>S: 校验、准备、注入、冷加载
    S->>P: 按需以本次身份启动
    alt 返回前失败或被取消
        S->>P: 仅停止匹配的任务并等待退出
        S->>S: 逆序撤销仍匹配的绑定
        S->>DB: 经上下文释放本次令牌
        S-->>App: 原始异常或取消
    else 成功
        S->>DB: 确认交接
        S-->>App: 返回上下文
        App->>S: 后续失败或停机时按上下文释放
        S->>S: 复用同一清理顺序
    end
```

交接前用 `BaseException` 边界触发清理，**不改变**内部各项只捕获普通异常的策略。
交接确认、状态更新、返回之间不再挂起。失败与正常释放使用相同清理步骤：

1. 先阻止重入。用有强引用的单个任务执行清理，等待方用 `asyncio.shield` 等到任务终态；
   再次取消只记录，不丢下后台任务。区分等待方被取消和清理任务已经取消，后者不可无限重等。
2. 停止本轮轮询，逆序撤销本轮绑定，再对自建上下文调用 `shutdown()`。即使未到
   `_persistent_ready=True` 也要尝试释放。每步独立处理清理异常和 `CancelledError`，继续其余步骤。
   获取 DB 尚未返回令牌时由数据库负责清理，不能指望上下文找回不存在的令牌。
   DB 初始化和绑定校验的局部清理也遵循第 1 步的等待规则，在释放锁前完成。
3. 最后核对身份再解除占位。保留原始启动异常及其回溯；首次失败是取消就继续传播取消。
   正常 teardown 期间收到取消则完成清理后传出取消。清理异常按组件和阶段脱敏记录；
   正常释放延续轮询停止失败告警、上下文关闭错误向调用方传播的边界。
   不能确认任务已停或本轮绑定已撤时保留冲突保护，拒绝下一次装配并提示重启，不能报告清理成功。

## 6. 影响面与实施顺序

| 顺序 | 位置 | 责任及核对点 |
| --- | --- | --- |
| 1 | [database.py](../../../../../agent_gateway/enterprise/db/database.py)、[db_connection.py](../../../../../agent_gateway/storage_assembly/db_connection.py) | 将初始化、关闭和借用判定归到数据库，适配器只持有一次打开的令牌；核对 `test_db_connection_lifecycle.py` 与 mTLS 夹具 |
| 2 | [scheduler.py](../../../../../agent_gateway/config_poll/scheduler.py) | 在原启停锁内识别本轮创建的任务；核对 `test_config_poll_loop.py` 和 `test_config_poll_scheduler_wiring.py` |
| 3 | [setup.py](../../../../../agent_gateway/storage_assembly/setup.py) | 集中开关、局部构造、注入、交接和清理；复用 `routing/session_map_access.py`、各配置域与 `storage/access.py` 的公开读写口 |
| 4 | [services.py](../../../../../agent_gateway/application/services.py) | 仅当 `storage_ctx is not None` 登记回滚；核对后续服务失败与正常停机各只释放一次 |

以上按同一根因一起验证，不要求分多个 PR。测试从真实装配入口进入，替换外部依赖或单个故障点，
避免把整个 setup 替掉而跳过归属判断。现有只提供 `ensure_ready` / `close` 的数据库替身需改为
真实 `Database` 配合可控 handler 或匹配新协作接口的替身，不在生产路径探测测试替身。

确认并实施后，在 `specs/storage` 单独维护装配与释放契约；实施和故障证据分别归入关联 F/B。
本次不改同步桥接规约、企业认证策略或 AG-UI 选库规则。若确认新的嵌入调用限制，同步中英文架构说明。

## 7. 兼容与迁移

正常单实例启动、配置优先级、返回的上下文对象、现有 getter 和文件路径不变。变化集中在重入和释放：
不再支持用第二次 setup 覆盖运行中的全局入口，不能用任意上下文清空全进程状态；
外部直接创建的数据库由外部显式关闭。同步包装保留原桥接方式，不新增跨循环共用数据库的承诺。
不删除已建表、已写记录、用户会话或配置文件。回退时先停服务再整项回退代码，无数据逆迁移。

## 8. 验证设计与通过条件

以下是开发阶段的验收计划。每轮记录入口对象身份、任务终态、断连次数及原异常，
用 `asyncio.Event` 卡住指定步骤，不依赖固定等待。SQLite 用独立临时目录，测试结束显式释放。

| ID | 场景和入口 | 通过条件 |
| --- | --- | --- |
| V-01 | 从 `start` 注入初始化、连接、第 N 张表失败或取消；在同进程、同循环、同一个库重试 | 本轮未就绪句柄不再缓存，已提交的表和预置行保留；解除故障后实际读写成功，不能只统计 `close` |
| V-02 | 依次在 memory、企业表工厂和已写入后抛错的 setter 注入故障 | 工厂阶段无部分注入；setter 阶段已写项全部撤销，未触及项身份不变，传播原错 |
| V-03 | 分别在三项冷加载挂起时取消；对照各自抛普通异常 | 取消后检查全部 getter 和 `list_injected_store_names()`，不残留本次绑定；普通异常继续执行后续项并成功返回 |
| V-04 | A 在准备、冷加载、运行或清理中时启动 B；A 释放后启动 B，再迟到释放 A | 竞争者失败且不修改 A；合法重启后 B 能真实查询，A 的旧清理不清 B。预置其他对象或在挂起期间替换单项时也不删除它 |
| V-05 | 直接预开数据库、两个独立适配器借用、临时句柄未交接时尝试直读；含无效绑定 | 外部句柄在失败和正常退出后仍可用；适配器自建句柄在最后一个令牌退出时只断开一次；临时句柄不可绕过校验 |
| V-06 | 覆盖两开关四种组合、个人版无 Runtime Foundation、兼容 setup、同一上下文补接线成功与失败 | 符合第 5 节矩阵；全关仍按 profile 要求验证，绑定不符启动失败，修正后重试；补接线失败不关调用方上下文 |
| V-07 | 轮询已运行、禁用、等锁中取消、创建任务失败、外部停后重启 | 只停止本轮实际创建的任务，待其退出才撤 store；旧身份不能停新任务，创建失败后可正常再启 |
| V-08 | 通过 `assemble_services` 让存储返回 `None`、抛错或正常返回，随后模拟其他服务失败 | 前两者没有应用侧存储清理；非空结果只清一次。预置 store 和轮询不因空结果遭清理，原始失败传回 |
| V-09 | 清理期间再次取消、某一清理步骤抛错、并发重复 teardown | 后续步骤仍执行，无无人等待的清理任务；原始异常优先。无法确认撤销时不得放行新装配 |

单测覆盖故障与竞态，真实临时 SQLite 检查连接和数据副作用；回归应用装配、配置仓储、轮询、
企业绑定、集群身份、AG-UI 与 Cron。按仓库守卫核对反向依赖。MariaDB / PostgreSQL
需在专用环境分别验证连接池释放和重试；未执行时不能用 SQLite 代表网络库结果。

## 9. 风险与已知限制

- `init_all_tables` 逐表执行。Runtime Foundation 的 SQLAlchemy handler 在共享 `Base` 上动态定义映射，
  再次注册同名类可能触发 `SAWarning`。V-01 要区分两种条件：在独立进程以普通运行策略记录警告并核对
  同进程重试的真实数据；在仓库 `filterwarnings=error` 条件下对照基线重开同一库，严格模式下的异常
  也必须回滚。若警告阻止严格模式重试，单列限制并回到设计评估，不改全局警告策略、跳过建表或绕过绑定。
- `Database.close()` 当前会记录并吞掉普通断连异常。清空本地引用与驱动实际断连是两种结果；
  需要分别观察，不能承诺驱动故障时物理连接一定已回收。阻塞不返回的驱动、强杀进程或关闭事件循环
  不在协作式取消保证内。
- 全局入口不提供多租户隔离。外部直接改写入口、持有已经撤销的仓储继续调用、在服务存活期间跨循环
  强行关闭数据库不属于支持的并发模型。若发现真实依赖这些行为的宿主，需重新确认兼容策略。

## 10. 评审与修订

2026-12-29：用户确认本方案，接受第 3 节的单发布者与回滚边界，授权开发、测试、检视和正式 PR 交付。

## 11. 参考与交接

这是一个独立的资源归属决定，不替代以下既有约束：

- [架构与单实例边界](../../../../../docs/zh/explanation/architecture.md)、
  [同步存储桥接](../../../specs/storage/S_01_async-bridge.md)。
- [集群身份读取](../../../features/F_20261224_1638_cluster-identity-repository.md)、
  [企业用户面认证第 4 节](../../../specs/enterprise/S_01_user_plane_auth.md)、
  [配置轮询顺序](../../../features/F_20261224_1947_config-poll-table-order.md)。
- [AG-UI 共享线程存储设计](../../active/D-20261218-1209-ag-ui-shared-thread-store/design.md)
  及[当前入口规约](../../../specs/ag_ui/S_01_http_ingress.md)仍决定线程存储选择和故障语义。

以本设计标识、D-01 至 D-03 和 V-01 至 V-09 交接开发。关联实施归档按本设计标识在 features 中查找。
