# Gateway 扩展运行时规约

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 | spec |
| 编号 / slug | `S_01 / gateway-extension-runtime` |
| 所属模块 | `jiuwenswarm/gateway/extensions_v2/` |
| 设计依据 | [详细架构](../designs/extensions-v2-architecture.md) |
| 最近一次修订日期 | 2026-12-29 |
| 契约状态 | 已实现；本文是 Gateway 扩展对外契约的唯一维护位置 |

本文维护 Gateway 扩展运行时的对外契约：入口函数、事件数据类、路由语义、错误码、配置键与不变量。具体实现方案与决策历史见对应 feature 文档。

## 1. 入口契约

| 入口 | 签名 | 语义 |
| --- | --- | --- |
| `init_gateway_extensions` | `async (channel, config=None) -> GatewayRuntime \| None` | 装配并启动；已装配时返回同一实例；禁用或失败返回 `None` |
| `intercept_gateway_frame` | `async (ws, req_id, method, params, headers=None, *, request_context=None) -> tuple[bool, dict]` | 返回 `(visited, params)`；`visited=True` 表示已处置，原生分发必须跳过 |
| `authenticate_gateway_handshake` | `async (channel, *, path, headers=None, query=None, remote_addr="", channel_id="web", transport="websocket") -> GatewayHandshakeOutput \| None` | Upgrade 前询问 `gateway.handshake`；`None` 表示无 V2 意见，调用方保持 V1 决策；不置 `_extensions_active` |
| `intercept_gateway_http` | `async (*, channel=None, method, params, headers=None, session_id=None, request_id="", routing=None, user_id=None, connection_id="", channel_id="web", outbound=None) -> tuple[bool, dict, str \| None]` | HTTP 业务分发询问 `gateway.request`；返回 `(handled, params, verified_user_id)`，`handled=True` 表示已注入合成帧；运行时未装配且提供 `channel` 时优先调用其 `start_extensions()` 装配，`deny` 注入失败会抛 `GatewayHttpDenyInjectionError` |
| `notify_gateway_disconnect` | `async (ws, session_ids=None) -> None` | 对齐 WebChannel 断连回调，向运行时传递会话集合并清理该连接的 connection 作用域状态；不抛异常 |
| `notify_gateway_connect` | `async (ws) -> bool` | 向运行时声明连接；返回是否真正下发，未激活时返回 `false` 且不标记已声明 |
| `apply_gateway_connect` | `async (ws, **kwargs) -> GatewayConnectOutput \| None` | 触发 `gateway.connect`；`None` 表示无运行时或异常，调用方按原生路径处理 |
| `intercept_gateway_response` | `async (ws, **kwargs) -> GatewayResponseOutput \| None` | 出站帧入队前触发 `gateway.response`；`None` 表示 `forward` |
| `filter_gateway_raw_frame` | `async (ws, *, size_bytes, preview="", remote="") -> GatewayFrameOutput \| None` | JSON 解析前触发 `gateway.frame`；`None` 表示 `allow` |
| `intercept_gateway_stream` | `async (connection_id, **kwargs) -> GatewayStreamOutput \| None` | 流式块扇出前触发 `gateway.stream`；`None` 表示 `forward` |
| `intercept_gateway_reconnect` | `async (ws, **kwargs) -> GatewayReconnectOutput \| None` | 重连注册前触发 `gateway.reconnect`；`None` 表示 `allow` |
| `observe_gateway_heartbeat` | `async (*, connection_id="", interval_ms=None, payload=None) -> None` | 心跳广播前触发 `gateway.heartbeat`，只观察，不改变广播 |

这些入口均幂等或 fail-open：任何异常都不得阻断 Gateway 的原生路径；`http_pre_route` 中间件是唯一例外，保持 fail-closed。

## 2. 配置契约

配置位置：`extensions.gateway`。

| 键 | 类型 | 默认 | 约束 |
| --- | --- | --- | --- |
| `enabled` | bool | `true` | `false` 时整体不装配 |
| `install_dir` | str | `extension_pkgs` | 与 AgentServer 共享的安装目录；相对路径基于用户工作目录，解析为绝对路径 |
| `data_dir` | str | `extension/gateway` | Gateway 包存储与数据目录的根；相对路径基于用户工作目录，解析为绝对路径；启动时不创建 |
| `http.allowed_hosts` | list[str] | `[]` | 空表示拒绝一切出站请求；条目为 `host` 或 `host:port` |
| `http.timeout_ms` | int | `3000` | 上限 `5000`；非法值回落默认 |
| `http.max_body_bytes` | int | `1048576` | 上限 `4194304`；非法值回落默认 |
| `http.follow_redirects` | bool | `false` | 非布尔值回落 `false` |
| `uploads.max_bytes` | int | `536870912` | 一次文件导入的总大小；上限 `4294967296`；非法值回落默认，见 [S_10](S_10_application-settings.md) |

配置读取异常时不抛错，等价于空配置。
客户端浏览器能力随包安装激活直接可用，无需额外授权配置；详见 [浏览器接入规约](S_06_local-browser-bridge.md)。

## 3. 包契约

应用先准备文件，Gateway 只加载自己的插件。`PreparedPackages` 读取安装记录中的 `schema_version: 2`，沿用已选版本和开关，并向 Core 登记本次允许使用的内置目录。Gateway 无需导入 JiuwenSwarm，也不解压应用随附的 ZIP。

- 内置系统插件始终开启，不出现在管理查询中。新装普通系统插件与内置 ID 冲突时拒绝安装。已有普通副本重名时，管理查询只返回普通副本及冲突原因，后台同步不得替换或停止内置实例。
- 已迁移的工作区即使没有配置 `report_path`，启动时也使用安装记录中的开关和版本，优先加载已登记的只读内置副本。没有运行报告时，只能确认本地依赖，跳过依赖 AgentServer 或本地依赖启动失败的插件。
- 迁移保留已有插件的开关。迁移后新上传的普通系统插件默认开启，忽略包内的 `enable: false`。未迁移的工作区仍按清单决定是否开启。
- 运行中开启普通插件时，若依赖内置插件，Gateway 必须通过 Core 的运行报告确认该依赖已就绪且版本匹配。仅有安装记录不能证明插件正在运行。
- 普通系统插件的开关、上次启用的版本和冲突记录通过 Core 的 `InstallState` 更新。后台同步、冲突处理、恢复操作均须保留其他模块的字段。未迁移的工作区沿用原有清单和冲突文件。
- 在已迁移的工作区中，关闭组合包或切换版本只释放 Gateway 成员的运行实例，保留该版本的成员开关。同步时在同一事务内确认父包仍未启用且不处于 `pending`，再释放成员占用。即使占用已释放，也将残留的 `pending` 或 `active` 状态改为 `disabled`。用户在冲突处理中明确关闭的成员保持关闭。
- 安装记录不存在时按空记录处理。读取失败时中止本轮同步。开启或安装后保存开关失败时，先撤销本次发布的处理器，再按实际运行状态写入报告。

启动冲突未解决时，两个宿主仍要区分加载和停止操作。Gateway 自己尚未完成启动时，延后容器同步。Gateway 已启动、仅另一端还在等待时，可以卸载台账标为正在卸载的副本，或停止已明确关闭且安装目录、ID、版本都匹配的运行实例。此时不加载新成员，不把备用副本切为生效版本。停止遇到占用时，按现有同步策略重试。

冲突查询和处理失败时，客户端只收到对应语言的提示。查询失败不能当成没有冲突，操作目标已变化时提示重新选择。后台扫描或恢复失败会记录日志并重试，连续异常时逐步延长等待，最长间隔 30 秒。正常的开启和关闭请求无需等待后台重试。

包管理器开始停机时停止安排冲突重试，取消并等待已有后台恢复任务结束后，运行时才释放处理器。
直接关闭包管理器也要回收该任务。停机本身不清除仍待处理的暂存候选或开启请求。

同一 ID 下，未被选中的备用副本不影响已明确选中的目标。新安装包仍须与已安装的插件核对归属，不能用一次升级把另一宿主的同名插件替换掉。

两个宿主共用 `select_conflict_packages` 选择副本。启动时先取应用选定的版本。没有版本选择时才按同一 ID 的最高版本判断是否开启。运行中按实际加载的副本检查依赖，用户主动开启时只检查选中的目标。安装台账中尚未加载、已关闭或加载失败的副本不能充当已就绪的依赖。安装和开启预检通过后才改变已有实例，未提交的试算结果不写入公开快照。

Gateway 先启动时，读取两域的合法清单和组合包成员，检查是否有冲突。共同的启动计划包含两域已启用的成员，Gateway 只加载本域成员。生成启动计划后，Gateway 解除对端成员的临时注册。首次启动接纳的独立 Gateway 包如果缺少安装记录，成功加载或确认已关闭后补记，避免第一次同步误关刚加载的插件。运行中不重新扫描新增目录。

例如 Gateway 插件 A 依赖 AgentServer 插件 B。若 B 的声明和依赖符合条件，B 已列入启动计划、所属进程尚未就绪，Gateway 可按配置等待，默认最长 300 秒。若 B 本身缺少依赖，则暂停启动并显示冲突。两个宿主都完成启动处理后再恢复容器同步。此时重新开启 A 若发现 B 未就绪，直接返回冲突，开关操作不使用启动依赖等待时间。

任一宿主尚未完成启动冲突处理时，Web 上传安装、市场安装和本地 CLI 安装均拒绝新请求，不下载、不暂存、不改动已安装副本。返回简短中英文原因（中文为“请先处理启动时发现的插件冲突。”），不附错误码。安装接口可通过 `locale=zh/en` 选择语言，省略时为中文。入口和包管理锁内均复查共享启动状态；只有冲突处理内部的恢复流程可以继续执行。重启遗留候选不参与启动依赖判断，也不会抢占同 ID 启动副本的关闭选择；两域启动都完成后，再检测和恢复这些候选。启动失败保留等待标记，显式禁用 Gateway 扩展时才清除本域遗留的启动标记。

Gateway 与 AgentServer 共用 Core 的冲突诊断快照，各自写入所属域的问题；Gateway 汇总两域供前端连接或重连后查询。只有启动快照中的安装目录和合法管理安装进入受管集合，运行中直接复制目录不会自动加载或出现在查询中。合法启用包在加载前检测宿主版本、依赖可用性、依赖版本和依赖环；冲突时暂停本轮加载，新安装候选保存在安装目录外。界面通过稳定问题 ID 选择关闭或卸载一个受管插件，Gateway 复核后处理所选版本，再重新检测并继续。关闭包仍校验基本声明、身份、入口文件和宿主域，跳过宿主版本、依赖条件与依赖环，不导入插件代码；再次启用时完整检查。诊断原因以当前语言的简短 `message` 发送，不向前端传内部错误码，也不增加面向插件的诊断 Ops 或普通事件。后续扩展能力涉及冲突检测时，应复用现有 Core 检测及诊断快照。

弹窗展示所选插件所属组合包的名称、版本和卸载范围。单独安装的副本与组合包成员即便 ID 和版本相同，也按实际路径区分。关闭只影响所选成员。卸载已安装的成员时，Gateway 将请求交给 AgentServer 卸载对应版本的整个组合包。若用户刚提交的新版本仍在暂存中，则仅取消这次安装，保留原有运行版本。暂存取消后保留操作标识，其他页面可结束等待。过期的待开启请求不会切换到同 ID 的其他版本。

新用户复制工作区后，Gateway 与 Swarm 在打开 SDK 报告前运行 `prepare_copied_extension_workspace`。宿主将安装记录和恢复历史中的旧目录改成本用户目录，清除旧进程的待处理状态和连接信息。Core 负责备份与重建无进程持有的旧报告。宿主启动时把当前安装目录记入已有的冲突快照，以便复制时漏掉报告也能识别旧目录。如果报告和快照都不存在，准备函数不创建文件，也不推测旧目录。新增持久状态时应明确目录复制规则，避免子用户访问父目录。

两个宿主同时准备复制后的工作区时，拿到迁移锁后再读取安装记录中的目录标记。标记已指向当前目录时跳过迁移，保留当前启动的内置插件和冲突记录。

复制时，快照格式损坏可以用安装报告确认旧目录。安装台账或恢复历史格式损坏时，跳过损坏文件，继续迁移可读记录。恢复开关和上次启用的版本时，跳过缺少有效 ID 或版本的普通插件记录。若有进程仍持有旧报告，或发生读取权限等系统错误，停止本次迁移，不能把未迁移的父目录当作新用户目录使用。

| 项 | 要求 |
| --- | --- |
| 目录 | `<install_dir>/<package_id>/<version>/manifest.json`，或 `<install_dir>/<package_id>/manifest.json` |
| `schemaVersion` | 必须为 `1` |
| `package_type` | 必须为 `extension`；值为 `plugin` 的包归 Agent 插件 |
| `package.id` | 非空标识符 |
| `package.version` | 非空字符串 |
| `package.domain` | 必填；`gateway` 才由 Gateway 加载，只允许 `agentserver` / `gateway` |
| `extensions` | 入口模块声明，字段见系统插件包指南；每个模块的无参 `create_extension()` 返回扩展对象，再同步调用其 `register(registrar)` |
| `ui` / `client` | 可选映射，缺省为空；声明贡献和请求绑定，详见 [浏览器接入规约](S_06_local-browser-bridge.md) |
| Handler 层级 | 只能是 USER；登记按包事务化，任一声明失败则整包回滚并报 `FAILED`，不会半注册 |

版本选择：同一 `package.id` 取最高版本目录。

入口工厂与 `register` 均为同步函数；处理业务事件的 Handler 可以是异步函数。
`registrar.register_event_handler(event_type, handler, match_pattern="*", handler_level="user")`
返回包内 Handler ID。`match_pattern` 可为映射，支持 `target.package_id` 等点路径；`"*"` 表示匹配全部输入。
Handler 接收 `(event, ops, next_handler)`，事件输入位于 `event.event_input`；调用
`await next_handler(event)` 继续事件链。不在工厂或注册阶段取得连接相关 Ops，Ops 随实际 Handler 调用发放。

### 3.1 包存储与数据目录

| 能力 | 接口 | 位置 |
| --- | --- | --- |
| 持久化键值 | agent-core `ops.store.get/set/delete/keys`，经 `store.*` 事件链执行，按调用包隔离 | `<data_dir>/store/<package_id>.json` |
| 包数据目录 | `ops.data.root() -> Path`，仅活动包可用，首次调用时创建 | `<data_dir>/packages/<package_id>/` |
| 数据素材 | `ops.ui.asset_url(path, source="data")`，见 [浏览器接入规约](S_06_local-browser-bridge.md) | 包数据目录的 `public/` |
| 导入与导出 | `FileImport` 导入写入 `.uploads/<凭据>/`，Handler 返回后删除；`ops.ui.download(path, *, filename=None)` 导出数据目录内的文件，见 [S_10](S_10_application-settings.md) | 包数据目录 |
| 宿主设置 | 开场的安装顺序、用户顺序与停用记录，卸载时删除该包的记录，见 [S_10](S_10_application-settings.md) | `<data_dir>/host/splash.json` |

`runtime.start()` 在 `ops.build` 前把 `JsonStore(<data_dir>/store)` 绑定到总线，停机时解除绑定。
生命周期：重载、升级（安装更高版本）与停机保留；经管理门面卸载时先删除该包的存储与数据目录，
再删除安装副本；删除数据失败时返回 `EXTENSION_DATA_WRITE_FAILED` 并保留安装副本，再次卸载可重试。
包数据目录及其上级不得为符号链接。

存储调用与 `ops.data.root()` 只接受包**当前激活**交给 Handler 的 Ops：Handler 运行中可用，Handler 返回后
由它派生的后台任务也可继续使用；激活被释放（重载替换、卸载、停机）后，这些 Ops 的数据调用返回 `EVENTS_OPS_INVALID`。
卸载在该包任一激活仍有 Handler 运行（包括重载后仍在运行的旧激活）、或仍有存储、数据目录调用或宿主导入文件操作在途时返回 `EXTENSION_PACKAGE_BUSY`，
不注销 Handler、不删除数据，可稍后重试；不等待在途调用结束。检查先于关闭开场，关闭开场期间新出现的在途调用
在注销前还会再检查一次。包通过 `ops.data.root()` 得到的路径
直接读写文件不经过上述计数，包须在自己的后台任务里自行收尾。设计与验证见 [F_09](../features/F_09_package-store-and-data.md)。

### 3.2 包释放与浏览器通知

卸载独立备用副本时，Gateway 将实际删除目录作为 `removal_root` 传给 Core。若同 ID、同版本的组合包成员正在运行，只有两个目录互不包含时才允许保留该成员并删除独立副本。不能通过备用副本卸载入口删除正在运行的实例。正常卸载运行实例仍检查其他插件对它的依赖。

包被释放（卸载、重载、发布失败前的替换）时，运行时除注销 Handler 外，还向浏览器发送该包各应用级实例的清除帧
（原因 `released`，并预留该版本号，之后的渲染从更高版本开始），并删除该包的外观部件、向受影响的连接下发重新合成的外观快照（[S_08](S_08_appearance.md) 第 5 节）。
这些通知在释放后异步发送；声明 `client` 的包其清除帧携带被释放激活的代次，浏览器仍持有该声明时才能接受，随后再撤回
`client.declarations`（[S_06](S_06_local-browser-bridge.md)）。Web 管理入口的 import / install / reload / enable 与本机 CLI 的 install / reload / enable
成功后，先等待释放通知发出并同步声明，再广播 `extensions.v2.installed`，已挂载的槽位据此重新发送 `ui.ready`。
包管理响应以 `ui_notified` 单独标明通知是否送达；通知失败不改写已提交的安装结果。设计与验证见 [F_11](../features/F_11_controlled-appearance.md)。
管理门面卸载、重载或覆盖安装一个活动包之前，先以 `removed` 关闭它正在播放的开场并通知 `ui.closed`
（[S_10 第 5 节](S_10_application-settings.md)）；包释放同时作废它的导入与下载凭据并删除临时导入目录。
`application.presentation` 同样使用实例清除通知：Web Client 释放入口并关闭对应的原生形态窗口，恢复仍在运行的工作台。
其沙箱、会话动作与窗口代次契约见 [S_11](S_11_application-presentation.md)；不增加 AgentServer 的桌宠事件或 Ops。

重载与安装新版本分两步切换。准备（`prepare`）校验新版本，并逐个试注册它的 Handler：试注册使用不执行插件代码的占位 Handler，
在同一个同步步骤中注册后立即注销，因此没有事件链能匹配到它，准备期间新版本不在总线上。准备成功后才关闭旧版本正在播放的开场，
再由提交（`commit`）在同一个同步步骤中先注册新版本的全部 Handler、后注销旧版本，与 agent-core `replace_published` 相同：
提交前匹配的事件链只含旧版本，提交后匹配的只含新版本，一条事件链不会同时经过两个版本。校验、试注册或关闭开场期间失败时放弃新版本
（`abort`，释放其模块），旧版本继续运行，开场与浏览器状态不受影响；提交时注册失败同样放弃新版本、旧版本照常运行，只是旧开场已经关闭。
安装时复制的新副本删除，重载保留原有副本。`publish()` 等同于不带中间步骤的两步，提交失败时同样放弃。

提交点是开始关闭旧版本的开场：准备阶段不等待，失败或取消都不会留下变化；从提交点起，操作保证收尾，即提交，或在提交失败、
运行时已停机时放弃。调用方被取消时（包括重复取消）仍等待收尾真正结束，再把第一次取消抛给调用方，收尾本身的失败写入日志，
做法与 agent-core `run_file_operation` 相同。安装只在新版本真正提交后保留新副本，否则无论失败还是取消都删除它，
因此下次启动不会启用一个没有提交的版本。卸载从同一提交点起同样保证收尾，但收尾不等于卸载成功：关闭开场会运行包自己的 `ui.closed`，
期间新开始的调用使注销前的第二次忙检查返回 `EXTENSION_PACKAGE_BUSY`，此时开场已经关闭，包继续运行，Handler 与数据都保留，可以重试卸载。

准备项由运行时登记，只能提交或放弃一次。停机终止全部准备项，此后既不能提交已有准备项，也不能新建准备项（都返回 `EXTENSION_LOAD_FAILED`），
不会留下“有激活记录、没有 Handler”的状态。

与 AgentServer 的差异：AgentServer 已开始的管理操作被取消时，报告保留“结果未知”，由调用方查询当前状态后再决定（AgentServer F_11）；
Gateway 过了提交点会先完成收尾再抛出取消，调用方收到的仍是取消，结果以查询到的包状态为准。

通过 Web 的 `extensions.v2.set_enabled` 重新启用独立 Gateway 包时，AgentServer 的受理回执允许 Gateway
开始核实目标副本。成功回执依据同一包 ID、版本的本域加载结果，或同时匹配的已激活记录与运行时副本。
`pending_conflict` 表示尚未批准开启，直接返回给前端展示弹窗。只有正常受理、已经进入加载流程的 `pending` 才等待加载回执，最长 30 秒，配置更短时取更短值。加载失败回传具体原因，到期仍无法确认时，回执错误码为
`EXTENSION_ENABLE_TIMEOUT`。等待超时不取消宿主的加载，不改写安装状态，可通过查询取得后续结果。

组合包管理请求转发期间，Web 管理入口和本机 CLI 安装入口在轮询本域成员同步时持有各自的转发任务。
处理器被取消时，先取消并等待转发任务真正结束，再传播取消；这不代表 AgentServer 已撤销操作。
独立 Gateway 包启用回执路径不创建额外转发任务。见[本机 CLI 取消记录](../../../../.agents/agent-docs/bugfix/extensions_v2/B_20261228_2139_cli-install-forwarding.md)。

运行时停机先停止接收本域成员同步，再取消并等待本实例的后台恢复与重试。迟到的后台请求以取消结束；
新发起或仍在排队的直接同步返回空列表，不读取安装台账。已经进入同步的 Web 或 CLI 请求自行收尾，
不再启动重试。运行时只等待其同步临界区退出，再关闭安装报告、释放处理器，不取消或等待整个转发请求。

## 4. 事件契约

| 事件 | 输入 | 输出 | CORE 默认 |
| --- | --- | --- | --- |
| `gateway.request` | `GatewayRequestInput` | `GatewayRequestOutput` | 校验 method，`forward` |
| `gateway.message_normalize` | `NormalizeInput` | `NormalizedMessages` / `Rejected` / `Dropped` / `DirectResponse` | 调用原生转换一次；扩展可接管、改写、丢弃或直接应答，受信上下文不可替换 |
| `gateway.handshake` | `GatewayHandshakeInput` | `GatewayHandshakeOutput` | CORE 显式返回无意见：`handled=false`、`allow=true`，调用方沿用 V1 握手钩子 |
| `gateway.connect` | `GatewayConnectInput` | `GatewayConnectOutput` | `allow`；处理器提供的 `context` 写入连接上下文，`welcome` 按连接下发一次（[S_12](S_12_gateway-transport-events-and-ops.md)） |
| `gateway.response` | `GatewayResponseInput` | `GatewayResponseOutput` | `forward`；`replace` 为整帧替换，`drop` 丢弃（S_12） |
| `gateway.frame` | `GatewayFrameInput` | `GatewayFrameOutput` | `allow`；JSON 解析前触发，只暴露大小与来源（S_12） |
| `gateway.stream` | `GatewayStreamInput` | `GatewayStreamOutput` | `forward`；`replace` 以原 payload 为基底合并 `delta`（S_12） |
| `gateway.reconnect` | `GatewayReconnectInput` | `GatewayReconnectOutput` | `allow`；可拒绝或改绑 `bind_session_id`（S_12） |
| `gateway.heartbeat` | `GatewayHeartbeatInput` | 无 | 观察后忽略，不改变广播（S_12） |
| `ui.render` | `UiRenderInput` | `UiRenderOutput` | 校验并下发 |
| `ui.ready` / `ui.click` / `ui.select` / `ui.change` / `ui.press_enter` / `ui.search` / `ui.clear` | `UiActionInput` | `UiActionOutput` | 默认未接管；浏览器分派器在触发前校验当前实例及动作 |
| `ui.closed` | `UiActionInput` | `UiActionOutput` | 通知真实容器已关闭；开场见 S_09，应用形态的版本与容器序号校验见 S_11 |
| `gateway.disconnect` | `GatewayDisconnectInput` | 无 | 通知插件连接结束，再清理连接资源 |
| `ui.appearance` | `UiAppearanceInput` | `HostActionOutput` | 核对调用包当前激活与浏览器连接，设置或撤回其外观部件并下发合成快照；`HostActionOutput.shown` 列出调用包生效的部件（[S_08](S_08_appearance.md)） |
| `ui.download` | `UiDownloadInput` | `HostActionOutput` | 核对激活与连接，签发一次性下载（[S_10](S_10_application-settings.md) 第 7 节） |
| `ui.splash.preview` | `UiSplashPreviewInput` | `HostActionOutput` | 核对激活、开场声明与连接，请求预览（[S_09](S_09_startup-splash.md) 第 3.3 节） |

后三项是宿主动作：包经 `ops.appearance.apply`、`ops.ui.download`、`ops.splash.preview` 触发新链。调用方由 Ops 方法从调用的 Ops 解析（后台任务中同样有效），作为该链的 `trigger_context` 传给 `bus.trigger`，只有 CORE 能读取；输入只携带 `package_id`，供 USER Handler 匹配与查看，与调用方不一致或链路没有调用方时 CORE 拒绝。CORE 拒绝时返回 `status="rejected"` 与 `INVALID_ACTION`，USER Handler 可以拒绝或接管。`ops.ui.render` 同样以 `trigger_context` 携带调用方；它引起的渲染、错误与清除帧标注调用方的激活代次，宿主自行发送的帧（释放、淘汰、停机）标注当前代次。

应用形态由插件通过 `ops.ui.render` 发布 `autoStart=true` 的声明，关闭时使用 `CLEAR`；显示与关闭通知的契约见 [S_11](S_11_application-presentation.md)。

所有事件名满足 `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$`；重复注册同名事件返回 `EVENTS_REGISTRATION_INVALID`。

## 5. `gateway.request` 路由与触发点契约

| `route` | 必填字段 | 运行时行为 |
| --- | --- | --- |
| `forward` | 无 | 使用 `params` 继续原生分发 |
| `local` | 无 | 交给 Gateway 内置方法表应答 |
| `consume` | `response` | 以成功结果应答，跳过原生分发 |
| `deny` | `error` | 以失败结果应答，跳过原生分发 |
| 其他 | — | 等同 `forward` |

`params` 冻结为只读映射；`session_id` 从 params 的 `session_id` 提取；`headers` 来自浏览器帧的 `request_context.headers`，键统一小写。

完整 `request_context` 独立保留，不合并进 `params`。`webui.dispatch` 同样先经过 USER 请求策略；
继续处理的应用级 UI 包 application 交互由 BUILTIN 浏览器分派器消费。插件拒绝或自行应答的请求不会触发 UI 动作。
HTTP 接入将合法的默认 `forward` 结果继续交给原接口，不要求 `handled=true`。具体范围见 [浏览器接入规约](S_06_local-browser-bridge.md)。

### 5.1 触发点与作用域

| `entry` | 触发位置 | 说明 |
| --- | --- | --- |
| `ws_frame`（默认） | 业务 WS 帧进入原生分发前 | `transport="websocket"` |
| `http_pre_route` | 应用级 HTTP 中间件，路由匹配前 | 冻结的 FastAPI 中间件；失败返回 503，不继续放行 |
| `http_dispatch` | HTTP 业务分发：会话绑定后、租户头信任判断前 | `transport="http"`；见 5.2 |

`routing` 只包含连接建立时缓存的 `group_id`、`bot_id`、`gateway_id`，从不取自 `params`（`chat.send` 的 `group_id` 是会话 id），也不含 `user_id`；
`user_id` 使用独立字段。`request_id` 透传调用方请求标识，HTTP 前置中间件取 `X-Request-Id`。

### 5.2 HTTP 业务分发（`http_dispatch`）

| 结果 | 运行时行为 |
| --- | --- |
| `forward` / 未提供结果 | 使用返回的 `params` 继续原生 HTTP 分发 |
| `consume` | 向该请求的 outbound 注入 `{"type":"res","id":<request_id>,"ok":true,"payload":...}`，注入成功后跳过原生分发 |
| `deny` | 注入 `{"type":"res","id":<request_id>,"ok":false,"error":...,"code":...}`，注入成功后跳过原生分发 |
| `local` | HTTP 下无对应原生形态，回落原生分发 |
| `consume` 注入失败（outbound 缺失、已关闭或队列满） | 回落原生分发，`handled` 保持 false |
| `deny` 注入失败（outbound 缺失、已关闭或队列满） | 抛 `GatewayHttpDenyInjectionError`，请求转 5xx；不回落原生执行 |
| 链超时或异常 | 回落原生分发 |

`deny` 的注入失败是 fail-closed：拒绝已成立，合成帧发不出去时以 5xx 结束，不能让原生分发执行被拒绝的业务。
`consume` 只是扩展自行应答，注入失败与 `forward` 等价，回落原生。

合成帧在 outbound 注册后注入，调用方按 `type=="res" and id==request_id` 匹配，与原生响应使用同一通道。
`accept_frame` 返回 `bool`，outbound 已关闭或队列满时返回 false，运行时据此判定注入失败。
SSE 请求在合成帧注入后由分发层关闭 outbound，队列以 `[res, None]` 结束。
只有当处理器返回 `identity_source="verified"` 且 `user_id` 非空时，才覆盖该请求的 `X-User-Id`；其他取值维持 `client_trust`；
覆盖时同步回填 `routing.user_id` 与 metadata，保证 `Message.user_id` 和 `metadata.user_id` 一致。
`intercept_gateway_http()` 在运行时未装配时优先调用通道的 `start_extensions()`（与握手入口共用同一生命周期，
只启动运行时、不消费首帧 connect 通告），无通道时退回按需装配，装配失败回落原生分发。
实现与验证见 [F_02](../features/F_02_gateway-request-and-auth-gate.md) 第 4.1、4.2 节。

## 6. 扩展鉴权职责

鉴权由 `gateway.request` 的 USER handler 完整负责，包括凭据校验、匿名请求范围、拒绝结果和登录视图。
宿主提供规范化 `headers` 和完整 `request_context`，不把 Authorization 头存在视作认证成功。
没有鉴权扩展时按原生访问流程继续；普通包的安装与卸载不切换登录要求。

`gateway.handshake` 是握手阶段的同一职责：扩展可在 `accept()` 前拒绝、放行并声明连接身份。
它与渠道既有的 V1 握手钩子叠加，规则固定为：`handled=true` 且 `allow=false` 直接 401、不运行 V1；
`handled=true` 且 `allow=true` 仍运行 V1 作为第二道门禁，绑定 V2 身份时最终身份取 V2，否则保持 V1；仅 `bind_connection_identity=true` 且 `user_id` 非空才绑定；
未绑定的 `user_id` 不写入 `authenticated_user_id` / `verified_user_id`；
`handled=false`、超时或异常完全保持 V1 行为。未订阅该事件时握手与升级前一致。
总线为洋葱式链，`trigger` 只返回最外层处理结果；多个包同时订阅同一事件时外层可覆盖或丢弃内层结果，本规范不定义合并语义。

USER handler 返回 `deny` 或 `consume` 时，内层 UI 分派器及 CORE 均不执行；
调用 `next_handler` 时，客户端能力包的 application 交互仍由独立的 BUILTIN 浏览器分派器校验和消费。
平台不提供内置认证门禁、专属认证配置、包鉴权标记或登录状态查询方法。
删除与迁移记录见 [F_02](../features/F_02_gateway-request-and-auth-gate.md)，握手挂点实现见 [F_17](../features/F_17_gateway-handshake.md)。

## 7. 本地方法契约

`GatewayLocalRouter` 初始方法表为空，宿主可通过 `register(method, handler)` 登记本地方法。
`local` 路由只执行已登记的方法；扩展包可直接用 `consume` 返回自身业务应答。

未知方法（包括已移除的 `auth.status`）：`ok=false`，
`error={"code": "ROUTE_UNSUPPORTED", "message": "no gateway builtin for method: <method>"}`。

## 8. 错误码

| 码 | 产生位置 | 含义 |
| --- | --- | --- |
| `BAD_REQUEST` | `gateway.request` CORE | `method` 缺失或非字符串 |
| `ROUTE_UNSUPPORTED` | 本地方法表 | 声明 `local` 但无对应内置方法 |
| `EVENTS_REGISTRATION_INVALID` | agent-core Events | 事件类型非法或重复注册 |
| `EVENTS_OPS_INVALID` | agent-core Events；Gateway 存储与数据调用 | Ops 命名空间或方法重复注册；已释放激活的 Ops 调用存储或 `ops.data.root()` |
| `EXTENSION_PACKAGE_BUSY` | 管理门面卸载 | 包仍有 Handler 或数据调用在途，本次卸载未做任何修改 |

渲染与 HTTP 的错误码分别在 S_02 与 S_05 维护。

## 9. 不变量

1. 每个进程只有一个 `GatewayAssembly`；`shutdown_gateway_extensions` 之后可重新装配。
   初始化未返回时，由装配层负责回滚。运行时启动或渠道钩子注册失败、装配被取消时，撤下本次实例并等待其关闭操作结束后才允许重新装配。
   普通装配失败返回 `None`，取消仍向调用方传播；可选 CLI 启动的普通异常不影响运行时。
   见[装配中断记录](../../../../.agents/agent-docs/bugfix/extensions_v2/B_20261228_2133_extension-install-rollback.md)。
2. `ops.build` 只在 `runtime.start()` 内执行一次，先于任何包发布。
3. `runtime.active` 只统计 USER handler。
4. 帧拦截超时 5 秒；超时或异常按 `forward` 继续。
5. 停机会注销 USER 和普通 BUILTIN handler 并清空进程内状态存储（`UiStateStore`）；包存储与数据目录保留。
   注册时逐项记录 ID。`ops.build` 成功前，启动回滚也注销已登记的构建处理器；成功后这些处理器由本轮总线冻结，
   即使后续启动失败也不能再逐项注销。见[构建处理器停机记录](../../../../.agents/agent-docs/bugfix/extensions_v2/B_20261229_2158_extension-build-lifetime.md)。
   装配层在锁内摘除本轮引用并等待本机 CLI 关闭，在锁外关闭本轮运行时；前一步失败不跳过后一步。
   摘除后调用方取消不打断这两步，结束后优先传播首次取消，否则传播首个关闭错误。
   等锁期间取消不摘除资源。见[停机中断记录](../../../../.agents/agent-docs/bugfix/extensions_v2/B_20261229_2145_extension-shutdown-drain.md)。
6. `extensions_v2` 不 import `jiuwenswarm.extensions_v2`，也不 import AgentServer 业务模块。
7. connection 作用域状态在 socket 关闭时清除；session 与 global 由写入方或停机清理。
8. 包只能通过 Handler 的包身份访问自己的存储与数据目录，不能指定其他包。
9. 包存储与数据目录只在卸载时删除；删除失败不删除安装副本。
10. 包释放后，浏览器不再显示该包的应用级实例与外观；原激活的渲染 Ops 不能在 Handler 外或等待实例锁之后重建实例。
    释放、关闭与容量淘汰时发送的清除帧版本号不会被之后的渲染复用，发送失败也不能回退已退休实例的版本（S_02）。
11. 每次加载包（启动、安装、重装、重载）都使用新的模块名：在同一路径重装同一版本也执行新的代码，不复用上一次加载缓存在
    `sys.modules` 中的同包子模块。本次加载创建的模块在激活释放（卸载、重载替换、停机）且该激活的在途 Handler 调用全部结束后
    从 `sys.modules` 移除，包括入口导入的同包子模块；加载或发布失败时立即移除。每次发布都对应一次新的加载
    （启动、安装、重载都会重新加载）；不支持重复发布同一次加载：那样做时，旧激活空闲后仍会移除这次加载的模块。
    移除只解除 `sys.modules` 的引用，仍被其他对象引用的模块不会被强制回收。
12. 卸载成功之后，该包已释放激活的 Ops 不能再写入存储或创建数据目录；数据调用取消后，其后台文件操作真正结束前仍计为在途。
    宿主导入的准备与接收同样计数，取消后仍等待文件线程、句柄关闭与临时文件清理；有调用在途时卸载返回 `EXTENSION_PACKAGE_BUSY`
    且不注销 Handler、不删除数据。已释放的激活不再开始新的 Handler 调用：释放前已收集该 Handler 的事件链会跳过它。
13. 激活身份只有一个来源：每次发布创建的激活记录。浏览器声明、素材地址与下行帧中的 `activation_generation` 由它派生；
    运行时的活动包列表与 USER Handler 计数也由它派生，包是否参与应用级界面在发布时确定并记在激活上。宿主判断激活是否仍然有效
    只有一个依据：它是否仍是该包已发布的激活；导入与下载凭据持有激活本身，代次字符串只在浏览器边界（声明、素材地址、下行帧）使用。
    已释放激活的 Ops 调用宿主动作时，在事件链开始前即被拒绝。
    宿主操作的调用方从 Ops 解析，作为事件链的 `trigger_context` 只交给 CORE：USER Handler 改写事件输入不能改变调用方，
    链内启动的嵌套事件链与后台任务也不继承调用方。停机时激活记录清空，派生的代次随之失效。
14. 重载或安装新版本失败（校验、Handler 试注册或切换前的任一步）时，正在运行的版本保持不变：不关闭它的开场、不撤销它的外观与界面、
    不作废它的凭据；提交时注册失败也保持旧版本运行，只是旧开场已经关闭。一条事件链只经过同一包的一个版本。
    过了提交点（开始关闭旧开场）的安装、重载与卸载即使被取消（包括重复取消）也保证收尾，收尾结束后调用方才收到取消；
    安装副本只在新版本提交后保留；卸载收尾时第二次忙检查仍可能拒绝卸载，此时开场已关闭、包继续运行。
    停机后不能提交已有准备项，也不能新建准备项。卸载删除包数据前只等待本包导入目录的后台删除，其他包的浏览器通知或文件清理不会拖住卸载。
15. `gateway.handshake` 默认无意见；`handled=true` 且 `allow=false` 的拒绝短路 V1，`allow=true` 仍执行 V1；
    只有 `bind_connection_identity=true` 且 `user_id` 非空才把该身份绑定到连接；凭据/身份类单值头重复时握手入口直接 401。
16. `gateway.request` **事件输入**的 `routing` 只含连接建立时缓存的 `group_id`、`bot_id`、`gateway_id`，不含 `user_id`，不取自 `params`；
    `http_pre_route` 中受信任的 `X-User-Id` 放入独立 `user_id` 字段而非 `routing`；
    verified 身份覆盖时，适配器在自身 routing/metadata 中回填 `user_id=verified`。
17. `http_dispatch` 默认 fail-open：链超时或异常按原生分发继续；`consume` 仅在合成帧成功注入后跳过原生分发，
    注入失败回落原生；`deny` 注入失败抛 `GatewayHttpDenyInjectionError` 转 5xx，绝不回落原生执行被拒绝的业务；
    `accept_frame` 在 outbound 已关闭或队列满时返回 false，视为注入失败；SSE 合成应答后关闭 outbound 结束流；
    只有 `identity_source="verified"` 且 `user_id` 非空才覆盖 `X-User-Id`。`http_pre_route` 保持 fail-closed。

## 10. 验证索引

| 契约 | 用例 |
| --- | --- |
| 入口幂等、降级与装配中断后的清理和重试 | `test_gateway_request.py`、`test_gateway_extension_runtime_lifecycle.py` |
| 握手挂点、V1/V2 合并与连接身份绑定 | `test_gateway_auth_points.py` |
| `entry`/`routing`、HTTP 业务分发合成帧与 verified 身份覆盖、演示包端到端 | `test_gateway_auth_points.py`、`test_auth_demo_packages.py` |
| 渠道断线钩子（WebChannel 与 GatewayServer 的调用方式）释放连接状态 | `test_gateway_request.py` |
| 同版本重装加载新代码与释放后清理模块（不变量 11） | `test_gateway_package_management.py` |
| 四路由 | `test_gateway_request.py` |
| 扩展鉴权与匿名请求内传 | `test_gateway_request.py`、`test_gateway_package_management.py` |
| application 槽位交互与请求策略 | `test_gateway_browser_bridge.py` |
| 本地方法表 | `test_gateway_request.py` |
| 渲染与槽位契约 | `test_gateway_ui_render.py`（契约细节见 [S_02](S_02_ui-render.md)） |
| 出站 HTTP 白名单与预算 | `test_gateway_http_fetch.py`（契约细节见 [S_05](S_05_http-fetch.md)） |
| 组合包管理转发任务的取消收尾 | `test_management_sync.py` |
| 包存储、数据目录、数据素材与卸载清理；在途调用与已释放激活的数据调用（不变量 12） | `test_gateway_package_data.py` |
| 版本切换：准备与提交、一条事件链只经过一个版本、提交点后的取消收尾、停机终止准备项（第 3.2 节、不变量 14） | `test_gateway_application_settings.py`、`test_gateway_package_data.py` |
| 应用级 UI 包与素材路由 | `test_gateway_application_assets.py` |
| 包释放通知、受控外观与重载广播 | `test_gateway_appearance.py`、`test_gateway_package_management.py`（契约细节见 [S_08](S_08_appearance.md)） |
| 宿主方法、开场偏好、导入与导出 | `test_gateway_application_settings.py`、`test_gateway_file_transfer.py`（契约细节见 [S_10](S_10_application-settings.md)） |


## 本机扩展管理 CLI

Gateway 装配完成后创建本机管理入口，关闭运行时时撤销入口。

- **包管理：** `extensions_v2/management/local_cli.py` 在本机查询 Gateway 状态；安装、重载和卸载经 E2A 转发给 AgentServer，不导入其业务模块。
- **宿主归属：** 安装入口校验本机 ZIP 路径，要求 AgentServer 等待所有成员结果，同时轮询本域成员同步。单次同步失败不能代替转发结果。
- **界面通知：** 管理操作转发成功后同步本域成员，实际加载后的通知见第 3.2 节。
- **访问权限：** 访问密钥与实例标识由宿主生成，只供当前操作系统账号使用。Web 登录和认证继续使用原有规则。

公共命令和退出码见本机 CLI 契约（jiuwenswarm 仓 `jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md#5-本机-cli`），
实施与验证见 F_31（jiuwenswarm 仓 `jiuwenswarm/extensions_v2/docs/features/F_31_extension-cli.md`）。
