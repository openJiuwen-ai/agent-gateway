---
id: F_20261229_0957_assembly-edition-isolation
title: 统一应用装配测试的版本输入
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application]
files: [tests/unit_tests/gateway/test_application_assembly_contract.py]
designs: []
design_note: 单个参数化测试的输入隔离，沿用真实版本闸门和已有行为断言。
---

# 统一应用装配测试的版本输入

2026-12-29。应用装配的 12 个参数组合现在以同一 `edition` 设置测试环境和 `DeploymentProfile`。
在导入前设置环境，避免包级替身被惰性导入的模块留存。保留原有服务替身、启动顺序与选库断言；
不靠预加载工厂固定执行顺序。根因、取舍和复现命令见[故障记录](../bugfix/application/B_20261229_0957_assembly-edition-isolation.md)。
这是独立的测试隔离决定，不替代[Cron 工厂分层](F_20261224_1721_cron-layered-store-factory.md)
或[启动迁移判定](../specs/runtime/S_01_cron-store-capabilities.md)，不改变生产代码、接口或文档契约。

## 验证

Windows、Python 3.14.0，基线 `7c541de9b` 与本记录所在候选使用相同环境运行 `python -m pytest --no-cov -q -o log_cli=false`。

| 范围 | 基线 | 候选 |
| --- | --- | --- |
| 装配参数组后运行 `test_gateway_factory_picks_store` | 12 通过、1 失败 | 13 通过 |
| 独立进程反序执行同一组 | 未执行 | 13 通过 |
| 下述组合回归 | 557 通过、同一选库断言失败 | 558 通过 |

先跑 `tests/unit_tests/storage`，随后按名称排序执行 `tests/unit_tests/gateway` 下
`test_` 后以 `ag_ui`、`application_assembly_contract`、`cluster_identity`、`config_poll`、
`config_repository_order3`、`cron_db`、`session_map_repository_wiring`、`storage_config_write_lock` 开头的文件，
最后运行 `test_enterprise_link_mtls.py` 的绑定强制与关闭两组存储用例。
反向导入守卫含 tests，对照既有 6 处基线新增 0 处。

验证仅覆盖当前用例的模块加载顺序和本地组合；未连接真实集群。版本入口、Cron 惰性导出或装配夹具改变后重跑两种顺序。
