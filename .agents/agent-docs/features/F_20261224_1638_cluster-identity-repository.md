---
id: F_20261224_1638_cluster-identity-repository
title: 集群身份读取直接使用配置域已注入的仓储
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/config]
files:
  - agent_gateway/config/cluster_identity.py
  - tests/unit_tests/gateway/test_cluster_identity_service.py
designs: []
design_note: 配置域内部去除对管理面路由包的反向依赖，不改变装配、数据格式或准入契约。
---

# 集群身份读取直接使用配置域已注入的仓储

## 依据与决策

这是配置域读取路径的新决策。[企业用户面认证实施记录](F_20261205_1754_enterprise_user_plane_auth.md)
和[用户面认证规约第 4 节](../specs/enterprise/S_01_user_plane_auth.md)中实例标识的来源和不可用语义不变。
本次没有单独设计或设计偏差，不改 API、用户文档或 spec。

`start_gateway_storage` 已经注入 `cluster_identity` 仓储。原先冷加载和用户面
`current_instance_id` 缓存过期时仍须经 Manager 的 `require_enterprise_repository` 查找该仓储。
这会执行 `manager_config/__init__.py`，加载 HTTP 路由及反过来引用身份缓存的管理面写服务。
现在 `reload_cluster_identity_from_db` 直接调用配置域的 `get_enterprise_record_repository`，
每次刷新重新取已装配的实例，不缓存仓储、不直连数据库，也不改 Manager 的装配或写入口。

未注入时在原异常边界内使用 `StorageUnavailableError`，告警与读库失败一样保留旧值并更新时间戳；
首次失败仍是未加载状态，下次读取可立即恢复。成功读到空表才清除旧身份并标为已加载。
30 秒缓存仅针对本实例身份，不改变授权视图的按请求读取。

## 验证与限制

2026-12-24，`c65c808157f6` 上的本次候选，Windows、仓库 `.venv` Python 3.14.0。
通过 `PYTHONPATH` 使用 `pyproject.toml` 锁定的 core `c08d6f8a5`、protocol `3d70ab8a9`、
runtime foundation `a359e1eac` 源码。测试入口为 `python -m pytest -q --no-cov -o log_cli=false`。

- `tests/unit_tests/gateway/test_cluster_identity_{service,purge,sync_context}.py` 共 13 项通过，
  包括独立进程读到已注入身份后确认未加载 `manager_config`，以及真实仓储配合模拟 `PersistentStore`
  验证单行键、缓存命中、过期、空表、异常及重新注入。
- 扩展单测（含以上用例）：`tests/unit_tests/` 下 `config`、`storage`、`enterprise/user_plane_auth`、
  `channel/test_web_handshake_user_plane.py` 和 `gateway/test_{cluster_identity_*,config_poll_*,config_repository_order3,application_assembly_contract,enterprise_user_plane_entries,web_http_user_plane,ag_ui_user_plane,enterprise_link_mtls,gateway_lazy_exports}.py`，
  549 通过、6 失败。单独重跑 `test_enterprise_link_mtls.py`，干净基线与候选均 22 通过、同 6 项失败：
  2 项证书缺少 Authority Key Identifier，4 项 WebSocket 未收到关闭帧。
- `tests/integration/gateway/test_{enterprise_static_network,gateway_lifecycle_trace,ag_ui_shared_store}.py`：
  4 通过，28 项因未配置专用 MariaDB / PostgreSQL 跳过。
- 独立进程对照：企业版临时 SQLite，内存瞬态后端，开启 SessionMap、关闭 overlay 以排除轮询。
  建表后用 SQLite 直接写入 `one`，执行 `start_gateway_storage`，再外部更新为 `two`、强制过期、
  外部删行并重载。两版 `current_instance_id()` 依次返回 `one`、`one`、`two`、空串，
  `teardown_gateway_storage_repositories` 后均无仓储。冷加载前两版都未加载 Manager 配置包，
  冷加载后 `sys.modules` 中该包及子模块基线 71 个、候选 0 个。该计数仅描述此路径，不代表整个网关启动耗时。
- `scripts/check_no_jiuwenswarm_import.py --include-tests` 对照基线新增 0 处。未运行全仓测试、
  黑盒 ST 或外部 Manager 联调。身份缓存、仓储装配或管理面包初始化变化时应重跑上述对照。
