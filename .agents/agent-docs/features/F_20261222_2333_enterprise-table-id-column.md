---
id: F_20261222_2333_enterprise-table-id-column
title: 企业版表定义共用自增整数主键列
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/config/enterprise/tables]
files:
  - agent_gateway/config/enterprise/tables/columns.py
  - agent_gateway/config/enterprise/tables/a2a_models.py
  - agent_gateway/config/enterprise/tables/a4p_cron_intent_token_models.py
  - agent_gateway/config/enterprise/tables/application_config_models.py
  - agent_gateway/config/enterprise/tables/cron_job_models.py
  - agent_gateway/config/enterprise/tables/instance_resource_models.py
  - agent_gateway/config/enterprise/tables/quota_models.py
  - agent_gateway/config/enterprise/tables/session_map_models.py
  - agent_gateway/config/enterprise/tables/team_quota_models.py
  - agent_gateway/config/enterprise/tables/template_models.py
  - tests/unit_tests/enterprise/test_table_id_column.py
designs: []
design_note: 声明式列定义去重，表结构逐字段不变、无公开契约与数据形态变化，按 jw-coding-flow 评估无需独立设计。
---

# 企业版表定义共用自增整数主键列

2026-12-22，Refs #121。`config/enterprise/tables` 里 37 张表带同一个自增整数主键列
`ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False)`，其中 26 处逐字内联在
8 个模块（`template_models` 16、`a2a_models` 3、`quota_models` 2、`a4p_cron_intent_token_models` /
`cron_job_models` / `instance_resource_models` / `session_map_models` / `team_quota_models` 各 1），
另外 11 处来自 `application_config_models` 自己的私有工厂 `_id_column()`。同一个列约定散在 9 个文件里，
而且已经出现"一半用工厂、一半内联"的中间状态。

现在新增 `columns.py::id_column()`（沿用原工厂的语义：每次调用返回新实例），9 个模块改为
`from .columns import id_column`；`application_config_models` 的本地工厂删除、11 处调用改名。
生产代码 +74/−185（`git diff --numstat` 口径），测试 +180（6 个新用例）。表结构零变化。

## 保留的差异（显式未统一）

| 位置 | 规则 | 说明 |
| --- | --- | --- |
| 37 张带自增整数主键的表 | `id` / `integer` / `primary_key` / `autoincrement` / `not nullable` | 本轮收敛为 `id_column()` |
| 10 张字符串主键表（`key_models` 3 张、`team_control` / `team_quota` / `team_swarmflow` 的 `*_id` 主键等） | `primary_key=True` 但类型、列名不同 | 语义不同，保留原样 |
| `with_reserve_columns` 追加的 `reserve1`~`reserve5` | 上游 `RESERVE_COLUMN_DEFINITIONS` 的共享实例 | 上游行为，本轮不动 |
| 包外 5 处测试夹具（`test_config_poll_revision.py` 4 处、`test_db_contract.py` 1 处） | 逐字写出同一列 | 测试不依赖生产助手，保留原样 |

## 决策

- **助手放包内新模块 `columns.py`**：`table_init.py` 会 import 所有表模块，助手不能放进 `table_init.py`
  （会形成循环 import）；`columns.py` 只依赖上游 `table_def`，不 import 包内任何模块。
- **用函数而不是模块级常量**：上游 `ColumnDefinition` 是可变 dataclass，多张表共享同一列对象时，
  任一处改属性会串到所有表；原工厂的注释已经写明这一点，本轮保留该保证（测试里断言两张表不共享实例）。
- **名字去掉下划线**：`_id_column` 只在本模块内用；现在跨模块导入，用 `id_column` 并在 `columns.py`
  里声明 `__all__ = ("id_column",)`。包 `__init__.py` 的导出面不变，仍只有 `ALL_TABLE_DEFINITIONS`
  与 `init_all_tables`。
- **调用点统一成 `id_column(),`**：内联块有三种排版（7 行展开、2 行、单行），全部替换为同一行，
  缩进与所在列表位置不变；`application_config_models` 的 11 处 `_id_column()` 一并改名，
  避免包内出现两个名字。

## 拒绝的方案

- **共享一个 `ID_COLUMN` 常量**：省掉 37 次构造，但把可变对象交给 37 张表共享，
  与原工厂"每次返回新实例"的意图相反。
- **把 id 列并入 `with_reserve_columns`**：那是上游 `openjiuwen_runtime` 的 API，改不了也不该改。
- **顺手统一字符串主键表**：列名与类型都不同（`id` / `policy_id` / `team_id` / `lease_id` 等），
  强行统一会改变表结构。
- **改包外测试夹具**：测试自己构造表定义是合理的独立样本，引入生产助手反而增加耦合。
- **把助手放到 `agent_gateway/storage/` 等包外位置**：只有这个包在用，放包内最贴近调用点。

## 验证

- **差分对照**：基线 worktree（`bf6309cd7`）与候选 worktree 各起一个进程，import 包内全部模块并收集所有
  模块级 `TableDefinition`（含列表 / 元组内的），逐字段 dump（列的类路径与 8 个字段、索引、
  `get_primary_key()`、`get_column_names()`），再比较 JSON。47 张表、709 列、4 个比较段 0 处不一致；
  两边的 `shared_id_columns` 都为空（没有任何两张表共享 id 列对象）。唯一的信息性差异是候选多出
  `columns` 模块本身。
- **相关单测**：新增 `tests/unit_tests/enterprise/test_table_id_column.py` 6 项通过（定向与全量均通过）：
  `id_column()` 的字段契约、每次返回新实例且互不影响、37 处自增主键列都等于共享定义、
  没有两张表共享 id 列对象、包内只有 `columns.py` 一处逐字定义、每个自带表的模块都从 `.columns` 导入助手。
- **全量单测**：`pytest tests/unit_tests --no-cov -n 4`。候选 9907 通过 / 46 失败 / 38 跳过 / 7 错误（9998 项）；
  基线与前几轮同为 `bf6309cd7`，9901 通过 / 46 失败 / 38 跳过 / 7 错误（9992 项）。
  候选独有 1 项（`extensions_v2/test_gateway_file_transfer` 的
  `test_import_preparation_refuses_a_target_changed_while_waiting[disconnect]`，既有抖动，第 10 轮已对两棵树
  各隔离复跑 5 次确认）；基线独有 1 项（`gateway/test_gateway_listener_lifecycle` 的
  `test_web_start_waits_until_stop_and_preserves_connection_cleanup`），本轮对两棵树各隔离复跑 4 次均通过
  （单次耗时 4~19 秒波动），属于并发负载下的抖动。6 个新增用例全部通过。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **消费方核对**：仓内没有对列对象赋值或改列列表的代码（`rg` 只命中一处与本包无关的
  `dataclasses.replace(msg, ...)`）；`table_init` 与 `enterprise/config/manager_config` 下各服务只读取表定义。
  `application_config_models` 仍保留 `POLL_REVISION_TABLES` 再导出，未动。
- **文档同步判定**：`table_init.py` 的文档串要求"启用预留字段、新增表或改本包 `TableDefinition`"时必须同步
  agent-runtime 仓的权威表结构文档。本轮列、索引、约束逐字段不变（差分已证），不产生需要记录的版本变化，
  因此判定为不触发；该判定请评审复核。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。未运行 integration 与 `st_test`。

## 遗留

- 10 张字符串主键表仍各自内联主键定义；`reserve1`~`reserve5` 仍由上游共享实例。
- 包外 5 处测试夹具未收敛到共享助手。
- `columns.py` 目前只有 `id_column`；后续若出现第二个跨表列约定再扩充，不预先抽象。
- `config/enterprise/tables` 没有模块级 AGENTS.md 与集中 spec，本轮以真实代码、差分与行为测试为依据。
