---
id: F_20261224_1721_cron-layered-store-factory
title: Cron 目录分层与统一存储工厂实施与决策归档
type: F
author: d-0771
author_email: dingyichen1@huawei.com
modules: [agent_gateway/cron, agent_gateway/runtime/cron, agent_gateway/application, agent_gateway/enterprise]
files:
  - agent_gateway/cron/factory.py
  - agent_gateway/cron/model_adapter.py
  - agent_gateway/cron/policy.py
  - agent_gateway/enterprise/config/manager_config/core/application_config/cron_policy.py
  - agent_gateway/cron/domain
  - agent_gateway/cron/storage
  - agent_gateway/cron/delivery
  - agent_gateway/runtime/cron
  - agent_gateway/application/services.py
designs: []
design_note: 基于已确认的目录分层、工厂收敛与接口兼容方案实施，未在仓内另建独立设计提案。
---

# Cron 目录分层与统一存储工厂实施与决策归档

## 关联依据与范围

- 基线：当前上游代码基线（`8a6bd8aef756d5ba23a63e75f50e5c9cc7571f32`）。
- 本次交付范围：定时任务目录分层、存储工厂收敛、配额数值规整、领域模型纯化、内部与测试导入切换以及基线契约测试。控制器创建/更新流程重构和调度算法调整不在本次范围内。
- 交付目录直接达到最终包结构，不保留 `runtime/cron` 子模块兼容壳。各层迁移提交按内容相似度直接呈现文件重命名，避免先引入兼容文件、后续再删除造成的中间新增/修改噪声。

## 决策归属与取舍

本次记录承载目录分层和存储装配的实施事实与取舍，不替代后续控制器或调度器重构记录。下列基线语义在迁移中保持不变：

- TLS 预检只保留在 DeploymentProfile 的静态配置校验中，不迁回服务装配函数，也不在存储工厂重复执行；保持原有调用时机和异常优先级。
- 企业配额在已托管配置存在时采用配置值；未托管、读取异常或托管值无效时按当前上游语义返回 `None`（不限制）。`coerce_max_jobs_per_user` 的数值规整默认值为 5，`_parse_managed_limit` 的无效值返回 `None`，两者不合并。
- 模型构造统一使用 `build_cron_job`，不恢复已删除的历史构造方法或表达式转换接口。
- `jobs_of_user`、`purge_job`、etcd 安全读取以及 DB 任务删除后的关联意图令牌清理行为保持原语义。

## 实际实现

- `cron/domain/` 收纳模型、表达式和创建/更新纯规则。子包入口不做装配或批量重导出。领域模型解析只接收调用方注入的配置和登录目录查询回调，不直接读取配置文件或登录缓存。
- `cron/storage/` 收纳 Store 协议、File/etcd/DB 后端、条件认领 SQL 和文件迁移。`cron/delivery/` 收纳钉钉路由与直播帧 fanout。原有 `cron/db_store.py`、`cron/db_schedule.py`、`cron/live_bus.py` 已物理移除，相关 import、字符串 patch 和日志捕获名称同步切换到规范路径。
- `runtime/cron/` 只保留 `__init__.py`，显式导出原有的 4 个 SDK 符号；`runtime/__init__.py` 同样保留这 4 个符号并直接从新位置导入。`agent_gateway.cron` 的 9 个 `__all__` 导出不变。包级 `from agent_gateway.runtime.cron import CronJob` 等 SDK 用法继续有效，旧的 9 个子模块深路径导入抛 `ModuleNotFoundError`。
- `cron/__init__.py` 对 Controller、Scheduler 和存储工厂入口按名称惰性导出，避免仅导入模型或存储协议时拉起控制与调度重链。导出列表保持不变，`__dir__` 同时包含全部声明导出以兼容属性枚举；`TYPE_CHECKING` 下保留显式导入，使包级导入的调用方继续获得准确静态类型。
- `cron/factory.py` 是唯一的存储构造与选库实现。`create_store_from_settings(settings)` 只根据已解析 settings 构造 File（在线程中执行一次文件迁移）或 Etcd；`create_gateway_cron_store(config=None)` 依次处理亲和配置、企业 DB 闸门和 File/etcd 分支。显式传入 `{}` 不回读全局配置；非亲和非企业分支读取全局配置失败时沿用 `{}` 兜底（默认落到本地 File store，不向上抛该配置读取异常），亲和分支配置读取失败仍原样传播。
- `services.py` 注册的 `cron_store_factory` provider 指向规范 `agent_gateway.cron.factory` 模块。装配过程仍从 `agent_gateway.cron` 包获取 store 工厂、Scheduler 和 Controller，保留既有装配 patch 边界；其他 `load_cron_store_settings` 引用也切到规范模块。
- `coerce_max_jobs_per_user` 暂时直接放在管理面 `cron_policy.py`，靠近其唯一生产调用点 `_row_to_dict`，保留默认 5 的数值规整行为，不再单独建立配额模块或由顶层 `policy.py` 重导出。运行时 `_parse_managed_limit` 继续保留在顶层 `policy.py`，托管值无效时返回 `None`，两套默认值逻辑互不合并。
- 顶层 `cron/model_adapter.py` 提供兼容原签名的 `resolve_cron_model`/`validate_cron_model`，通过按需延迟导入的配置与登录查询回调提供给领域纯函数；空值在领域层单点规范化后直接返回，配置或 Zen 命中时不导入登录目录模块，登录目录模块自身的 ImportError 也在领域容错边界内捕获。保留 `config → zen → login` 查找顺序、`allow_refresh=False` 和 monkeypatch 时机，Controller 从该适配模块获取模型解析入口。
- `scheduler.py` 仅调整导入路径并保留延迟导入时机，相对当前上游基线没有业务逻辑差异。

## 与常见迁移方案的偏差及影响

- 未设置开发期子模块兼容壳，直接完成所有仓内正向旧深路径引用迁移。这样每个迁移 commit 本身即可呈现 rename，源码目录和最终交付包保持一致；代价是旧子模块路径立即失效，不能依赖过渡期兼容导入。
- `cron_store_factory` provider 由原 File/etcd 专用工厂切换为 Gateway 统一选库入口，不只是注册模块路径变化：普通个人版仍按配置选择 File/etcd；企业版改为按统一规则选择 DB；非法亲和配置由统一入口拒绝；企业版缺 DB host 按 Gateway 原错误优先级抛错。依赖原 runtime 工厂选库语义的消费方在升级时需要单独验证。已通过注册表取得 provider 并实际调用 File 与企业 DB 分支的测试验证。
- 旧 `runtime.cron.models` 下的环境相关模型解析包装不再作为子模块成员存在，统一由 `cron.model_adapter` 提供。这些函数不属于包级 `__all__` SDK，但依赖该深路径的外部测试需要随依赖版本升级同步修改导入。
- 下游在切换到包含本次目录变更的版本时，需要同步迁移其仍引用 `runtime.cron.<submodule>` 的测试导入和 patch；包级 SDK 导入不受本次移除影响。下游生产代码若仅导入 `cron.controller` 等保留路径，无需改业务流程。

## 实际执行与证据

所有测试均在独立源码归档、冻结依赖锁文件和全新 `.venv` 中执行；最终提交代码树与已验证代码树一致。

| 验证范围 | 环境与方法 | 实际结果 | 边界说明 |
| --- | --- | --- | --- |
| 分组回归 A–G | Python 3.11，冻结 `uv sync` 环境 | A 110、B 215、C 61、D 229、E 20、F 1、G 106 passed，返回码均 0 | B 组另有参数化用例被原命令 `-k cron` 过滤 |
| core 与完整 B 文件 | core 全量；B 组目标文件不带 `-k cron` | core 723 passed；B 文件全量 505 passed | 参数化重复旧路径合并后，相比早期版本减少 1 个重复实例 |
| 包导出与负向导入 | 源码目录外，6 种首个包导入排列 | 三包 `__all__` 不变，4 个 runtime SDK 类型与规范类对象 `is` 相同；9 个旧子模块均抛 `ModuleNotFoundError` 且 `name` 精确匹配 | 覆盖解释器缓存之外的独立进程场景 |
| wheel 干净安装 | `uv build` 构建 wheel 后安装到全新虚拟环境，在源码目录外运行 | 安装后 `runtime/cron` 只有 `__init__.py`；9 个旧子模块负向断言、6 种导入顺序全部通过；构建不改变锁文件 | 验证真实打包产物而非源码目录 |
| 账户清理与关联回归 | 撤销账户清理专项及 DB/etcd 删除测试 | 撤销清理专项 39 passed；DB 同 ID、A4P 意图令牌清理和账户清理相关测试通过 | 覆盖后台重试、安全读取失败与资源清理 |
| basedpyright | 1.40.3，统一指定同一解释器，按规则与归一化位置对照基线 | 已扫描核心范围基线 90 项到候选 90 项，新增指纹 0；额外变更生产文件局部基线 40 项到 40 项，新增指纹 0；包级导出类型探针确认 Controller/Scheduler 为具体类类型、工厂为原异步函数签名，非法关键字参数触发 reportCallIssue | 历史错误保持原样，不做无关清理 |
| import 与代码约束 | 仓内 import 顺序检查、方法长度与注释扫描 | 新增/修改导入顺序违规 0；新增函数均在 150 行以内；代码注释无外部文档编号引用 | 历史超长方法仅改 import |

## 已知边界

- 发布前的真实三部署集群验收和下游仓库升级依赖后的联调需独立执行，不能用本地单元或集成测试替代。
- 非亲和 etcd 多副本重复触发、归属检查不等于跨节点原子认领等原有边界未在本次结构调整中改变。
