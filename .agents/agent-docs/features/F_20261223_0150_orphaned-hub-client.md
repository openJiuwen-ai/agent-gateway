---
id: F_20261223_0150_orphaned-hub-client
title: 删除已无调用方的 Gateway SkillHub 客户端模块
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/extensions_v2]
files:
  - agent_gateway/extensions_v2/management/hub.py
  - tests/unit_tests/gateway/extensions_v2/test_management_hub.py
designs: []
design_note: 纯删除无调用方的模块与其单测，不改在用路径、导出或契约，按 jw-coding-flow 评估无需独立设计。
---

# 删除已无调用方的 Gateway SkillHub 客户端模块

2026-12-23，Refs #121。`agent_gateway/extensions_v2/management/hub.py`（283 行）实现 Gateway 域扩展包的 SkillHub 查询、
下载与校验（host 白名单、50MB 上限、SHA-256 校验、ZIP 魔数、路径分量校验）。`dbee51823`（2026-11-24，
"feat(extensions): System plugin supports bundle packages"）重写 `extension_package_handlers.py`（+134/−984）时删掉了
唯一的调用方 `_resolve_hub_packages` 及 `query_gateway_package` / `download_package` 导入，此后整个模块没有任何生产引用，
只剩自己的单测在 import。它与在用的 `GatewayPackageManager`、安装记录和事件链路混在同一个 `management` 包里，
读代码时容易误以为 Hub 安装链路仍然存在。

本轮删除确认零引用的模块与单测：生产代码 −283、测试 −61（`git diff --numstat` 口径，2 个文件）。

## 删除内容

| 文件 | 删除 | 说明 |
| --- | --- | --- |
| `agent_gateway/extensions_v2/management/hub.py` | 整个模块（−283） | `HubUnavailable` / `HubDownloadError` / `HubPackage`、`hub_base_url` / `_validate_hub_http_url` / `_get_data` / `query_gateway_package` / `download_package` / `_safe_path_component` / `_allowed_hosts` / `_host_matches` / `_assert_download_url_allowed` |
| `tests/unit_tests/gateway/extensions_v2/test_management_hub.py` | 整个文件（−61） | 只覆盖被删模块的 URL / host 白名单校验 |

## 保留的路径（逐个核实仍在用）

- `agent_gateway/extensions_v2/management/__init__.py` 只导出 `GatewayPackageManager`，未导出 hub。
- `TEAM_SKILLS_HUB_BASE_URL` / `TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS` 仍由
  `common/config_panel/config_set_handlers.py`（配置面板键映射）、`dotenv_early.py`（.env 白名单）以及 skills 市场透传方法
  （`docs/zh/reference/gateway-web-api.md`）使用，与本模块无关，保留。
- `install_state.py` 的 `origin="hub"` 记录字段与 `registry.py` 的 `EXTENSION_DOMAIN_MISMATCH` 判定均未改动。

## 核实方式（删除无效路径前）

- **gateway 全仓**：`rg -w` 对 `query_gateway_package` / `download_package` / `HubPackage` / `HubUnavailable` /
  `HubDownloadError` / `hub_base_url` / `management.hub` 全仓（含 `docs/`、`scripts/`、`tests/`、`st_test/`、`examples/`）
  确认除被删两个文件外零命中。
- **母仓**：两个 jiuwenswarm 检出（`a693d6a0c8d7e3f76b7886677ffdb18b7763334f`、
  `4771ebb77e88c2a8082595d6bd061eb56e24938a`）对上述符号与 `extensions_v2.management.hub` 零命中。
- **依赖面**：`.venv/Lib/site-packages` 与钉住的 agent-core 源码树零命中。
- **导出面 / 文档**：无 `__all__` 导出；`agent_gateway/extensions_v2/docs/`、`.agents/agent-docs/` 与用户文档都没有引用该模块，
  文档里的 Hub 描述均属 skills 市场透传方法（AgentServer 侧实现）。
- **动态注册**：没有 `importlib` / 字符串模块名 / `getattr` 形式的引用。

## 决策

- **整模块删除而不是只删两个入口函数**：`query_gateway_package` / `download_package` 的私有依赖（`_get_data`、
  `hub_base_url`、白名单与校验助手）只被这两个函数使用，只删入口会立刻制造新的孤儿。
- **连同单测一起删除**：该测试只覆盖被删模块的校验逻辑，保留会引用不存在的模块。
- **不新增测试**：删除没有可观察行为可测；正确性由零引用核实 + 导入冒烟 + 现有用例与全量回归不变证明。
- **不改文档**：`TEAM_SKILLS_HUB_*` 环境变量与 skills 市场契约仍由在用路径承载，文档无需调整。
- **能力现状如实记录**：Gateway 域扩展包的 Hub 安装链路自 `dbee51823` 起已无调用方；本轮只清理遗留实现，
  不恢复、不改变任何在用行为。若后续要重新接入，需要从历史恢复该模块或重新实现。

## 验证

- **导入冒烟**：`agent_gateway.extensions_v2.management` 仍只导出 `GatewayPackageManager`；`management.registry` 可导入。
- **定向运行** `pytest tests/unit_tests/gateway/extensions_v2`：候选 1181 passed / 10 failed / 1 skipped；
  基线 1182 passed / 11 failed / 1 skipped。候选的 10 项失败全部落在基线失败集合内
  （`test_gateway_file_transfer` 的路径拒绝与 `[disconnect]`、`test_gateway_package_data` 的 Windows 符号链接权限
  `WinError 1314`），本轮只删 hub 模块，与之无关。
- **全量单测** `pytest tests/unit_tests --no-cov -n 4`：候选 9898 通过 / 47 失败 / 38 跳过 / 7 错误（9990 项）；
  基线 junit 9901 通过 / 46 失败 / 38 跳过 / 7 错误（9992 项，少的 2 项是被删单测）。junit 逐项比对 baseline-only 0、
  candidate-only 1（`extensions_v2/test_gateway_file_transfer::test_import_preparation_refuses_a_target_changed_while_waiting[reload]`）。
  两棵树各隔离复跑该用例 3 次：候选 1 失败 2 通过 / 3 通过 / 2 失败 1 通过，基线 3 通过 / 1 失败 2 通过 / 3 通过，
  失败参数在 `[reload]` / `[disconnect]` 之间漂移，属既有抖动家族。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。未运行 integration 与 `st_test`。

## 遗留

- Gateway 域扩展包的 Hub 安装链路当前无实现（自 `dbee51823` 起）；是否恢复属于产品决策，不在本轮范围。
- `extensions_v2/management` 其余模块未做死代码审查。
