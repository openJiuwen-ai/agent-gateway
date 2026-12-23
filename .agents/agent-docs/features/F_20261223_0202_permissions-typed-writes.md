---
id: F_20261223_0202_permissions-typed-writes
title: 删除 permissions_config 仓库无调用方的类型化写方法
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/config/permissions]
files:
  - agent_gateway/config/permissions/repository.py
designs: []
design_note: 纯删除零调用方的类型化写方法与其私有校验助手，不改在用路径、导出或契约，按 jw-coding-flow 评估无需独立设计。
---

# 删除 permissions_config 仓库无调用方的类型化写方法

2026-12-23，Refs #121。`agent_gateway/config/permissions/repository.py` 在 `PermissionsConfigRepository` 上实现了 11 个类型化写方法
（`set_enabled` / `set_owner_scopes` / `set_deny_guidance` / `replace_tools` / `update_tool` / `delete_tool` /
`create_rule` / `update_rule` / `_delete_list_item` / `delete_rule` / `delete_approval_override`）以及只服务于它们的
3 个私有校验助手与 3 个取值常量。这些方法由 `f888af4d2`（2026-11-03，"同步jiuwenswarm仓企业版特性到agent-gateway"）
从母仓同步进来，此后 `1d6039837`（2026-11-24）、`d3f1236d6`（2026-12-10）、`4b0ba8071`（2026-12-22，"share list-item delete
between rules and overrides"）又先后重构过它们，但网关侧从未接线：Web 的 `permissions.*` 方法全部转发目标 AgentServer，
`app_web_handlers.py` 的转发函数注释明确写着 "Gateway never falls back to local state"。读代码时这些方法会让人误以为
网关仍在本地维护 tools / rules / approval_overrides 写路径。

本轮删除确认零引用的类型化写方法、只被它们使用的私有助手与常量，以及随之失去用途的导入：
生产代码 −239、插入 0（`git diff --numstat` 口径，1 个文件）。

## 删除内容

| 范围 | 删除 | 说明 |
| --- | --- | --- |
| `PermissionsConfigRepository` 方法 | 11 个 | `set_enabled`、`set_owner_scopes`、`set_deny_guidance`、`replace_tools`、`update_tool`、`delete_tool`、`create_rule`、`update_rule`、`_delete_list_item`、`delete_rule`、`delete_approval_override` |
| 模块级私有助手 | 3 个 | `_validate_tools_map`、`_normalize_rule_tools`、`_normalize_rule_severity_action` |
| 模块级常量 | 3 个 | `_VALID_PERM_LEVEL`、`_VALID_RULE_SEVERITY`、`_RULE_MUTABLE_KEYS` |
| 导入 | 3 项 | `uuid`、`typing.Any`、`SectionDocument`（仅被上述方法的签名使用） |

## 保留的路径（逐个核实仍在用）

- `PermissionsConfigRepository` 类、`__init__`（`store` / `codec` / `instance_id`）、`PERMISSIONS_CONFIG_STORE_NAME` 与
  `__all__` 未改动；整段读写仍由基类 `SectionDocumentRepository` 的 `get` / `get_body` / `upsert` / `upsert_body` /
  `merge` / `mutate` / `replace` / `delete` 承载。
- `agent_gateway/config/permissions/__init__.py` 的导出（`PERMISSIONS_CONFIG_STORE_NAME`、`PermissionsConfigRepository`、
  `SectionDocument`、`YamlSectionCodec`）未改动，其中 `SectionDocument` 本来就从 `agent_gateway.config.section` 导入。
- `access.py`（`set_/get_/clear_permissions_config_repository`、`schedule_permissions_config`）与
  `storage_assembly/setup.py::create_permissions_config_repository`、`storage_assembly/layouts.py` 的
  `permissions_config` 槽位均未改动，生产装配行为不变。
- Web 侧 `permissions.tools.*` / `permissions.rules.*` / `permissions.approval_overrides.*` / `permissions.owner_scopes.*`
  的注册与 E2A 转发未改动；这些方法本来就由 AgentServer 侧实现（`tests/manifest/gateway_test_manifest.json` 记录的
  `jiuwenswarm.common.config.update_permissions_owner_scopes_in_config` 即母仓侧符号）。

## 核实方式（删除无效路径前）

- **gateway 全仓**：`rg -w` 逐名复核 11 个方法、3 个助手、3 个常量，覆盖 `agent_gateway/`、`tests/`、`docs/`、`.agents/`、
  `scripts/`、`st_test/`、`examples/`——除 `repository.py` 自身的定义与内部调用外零命中；同名的 `set_enabled` /
  `update_rule` 命中全部属于 `extensions_v2/management/registry.py`、`common/extension_packages.py`、`cron/db_schedule.py`、
  `common/protocol_compat.py` 等无关模块。
- **母仓**：两个 jiuwenswarm 检出（`a693d6a0c8d7e3f76b7886677ffdb18b7763334f`、
  `4771ebb77e88c2a8082595d6bd061eb56e24938a`）对 `PermissionsConfigRepository` 与全部 11 个方法名零命中，母仓侧没有这套仓库。
- **动态注册**：没有 `importlib` / 字符串方法名 / `getattr` 形式的引用；`app_web_handlers.py` 的 `permissions.*` 注册表
  全部指向 E2A 代理，不落到本地仓库。
- **文档与规约**：`docs/` 与 `.agents/agent-docs/` 没有任何 spec 或用户文档描述这些方法；`docs/zh/reference/gateway-web-api.md`
  描述的 `permissions.*` 均为 E2A 代理。

## 决策

- **连同私有助手与常量一起删除**：`_validate_tools_map` / `_normalize_rule_tools` / `_normalize_rule_severity_action` 与
  `_VALID_PERM_LEVEL` / `_VALID_RULE_SEVERITY` / `_RULE_MUTABLE_KEYS` 只被被删方法使用，只删方法会立刻制造新的孤儿。
- **保留类与构造签名**：仓库仍由 `storage_assembly` 生产装配、`access.py` 暴露进程入口，整段读写能力由基类提供，
  删掉类会改变装配与导出面。
- **不新增测试**：删除零调用方代码没有可观察行为可测；正确性由零引用核实 + 导入冒烟 + 现有用例与全量回归不变证明。
- **不恢复、不改变任何在用行为**：本轮只清理遗留实现；Web 的 permissions 能力仍由 AgentServer 侧提供。

## 验证

- **导入冒烟**：`from agent_gateway.config.permissions import PermissionsConfigRepository, PERMISSIONS_CONFIG_STORE_NAME` 成功；
  实例公开属性只剩基类继承的 `delete` / `get` / `get_body` / `merge` / `mutate` / `replace` / `upsert` / `upsert_body`。
- **定向运行** `pytest tests/unit_tests/config tests/unit_tests/gateway/test_config_section_upsert_body.py
  tests/unit_tests/gateway/test_config_repository_order3.py tests/unit_tests/gateway/test_application_assembly_contract.py`：83 passed。
- **全量单测** `pytest tests/unit_tests --no-cov -n 4`：候选 9900 通过 / 47 失败 / 38 跳过 / 7 错误（9992 项）；
  基线 junit 9992 项、53 项失败或错误，候选 54 项。junit 逐项比对 baseline-only 0、candidate-only 1
  （`extensions_v2/test_gateway_file_transfer::test_import_preparation_refuses_a_target_changed_while_waiting[reload]`）。
  两棵树各隔离复跑该用例 3 次：候选 3 次均失败（`[reload]` / `[disconnect]` / `[disconnect]`），
  基线 3 次也均失败（`[disconnect]` / `[reload]` / `[reload]`），失败参数在两棵树之间漂移，属既有抖动家族。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **环境**：Windows、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。未运行 integration 与 `st_test`。

## 遗留

- 被删方法属于 `PermissionsConfigRepository` 的公开方法名，仓内、母仓、文档与规约均无消费方；仓外扩展包理论上可以
  继承或调用该类，若存在这类仓外调用方，本 PR 会移除其可用方法——评审时如认为该扩展点需要保留，请拒绝本 PR。
- `permissions_config` 仓库本身在生产装配但当前没有读取方（`get_permissions_config_repository()` 只有测试调用），
  是否继续保留整套 `config/permissions` 装配属于产品决策，不在本轮范围。
