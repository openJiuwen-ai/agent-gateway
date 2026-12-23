---
id: F_20261222_2259_sdk-catalogue-dict-prune
title: SDK 目录卡片与详情共用空字段裁剪规则
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/extensions/sdk]
files:
  - agent_gateway/extensions/sdk/base.py
  - agent_gateway/extensions/sdk/connector_source.py
  - agent_gateway/extensions/sdk/skill_source.py
  - tests/unit_tests/extensions/test_sdk_catalogue_dicts.py
designs: []
design_note: 两个公开 SPI 模块里 4 处逐字相同的裁剪循环收敛为 base 的一个私有助手，输出与键序不变，按 jw-coding-flow 评估无需独立设计。
---

# SDK 目录卡片与详情共用空字段裁剪规则

2026-12-22，Refs #121。`extensions/sdk` 的两个公开 SPI 模块里，`SkillCandidate.to_dict` / `SkillDetail.to_dict` /
`ConnectorCandidate.to_dict` / `ConnectorDetail.to_dict` 各自在构造 `raw` 字典后内联同一段裁剪：遍历 `raw.items()`，
丢掉 `None` 与空 tuple / list / dict，其余按键序写入新字典。4 处逐字相同；调整"哪些值算空"需要改 4 个地方，
两个模块还可能漂移。

现在 `base.py` 新增私有 `_prune_empty_fields(raw)`（紧邻既有的 `_verification_result_to_dict`），4 个 `to_dict`
改为 `return _prune_empty_fields(raw)`，两个模块各加一行 import。生产代码 +19/−24，测试 +214（13 个新用例）。

## 保留的差异（显式未统一）

| 位置 | 规则 | 说明 |
| --- | --- | --- |
| 目录卡片 / 详情（4 处） | 丢 `None`、空 tuple / list / dict | 本轮收敛 |
| `base._verification_result_to_dict` | 只丢 `None` 与空 dict（`value != {}`） | 语义不同，保留原样 |

空字符串、`0`、`False` 不算"空"，两种规则都保留；裁剪用 `value in ((), [], {})`（`==` 比较），本轮未改成 `is` 或类型判断。

## 决策

- **助手放在 `base.py`**：两个 SPI 模块本来就从 `base` 导入 `_verification_result_to_dict` 等私有助手，不新增 import 边；
  `base.__all__` 只有 `MANIFEST_FILENAME` 与 `BaseExtension`，新增私有函数不进入导出面。
- **保持逐字相同的循环**：`result` / `for key, value in raw.items()` / `continue` / `result[key] = value`，
  键序、值类型与异常（例如值的 `__eq__` 抛错）都不变，不改写成推导式以免引入差异。
- **签名用 `Mapping[str, Any]`**：调用点传的是 `dict`，助手返回新的 `dict`，不修改入参。
- **不合并两个规则**：`_verification_result_to_dict` 只丢 `None` 与空 dict，会保留空 tuple / list；强行统一会改变校验结果的线上形态。

## 拒绝的方案

- **把 4 个 `to_dict` 整体抽成共享函数**：两个模块的字段名不同（`skill_id` / `asset_id`、`name` / `package_name`，
  Detail 多 `detail_description` / `changelog`），共享会退化成字段映射表。
- **用 `dataclasses.asdict` 重建再裁剪**：`asdict` 会深拷贝嵌套值，改变 `metadata` 内对象的同一性，
  并丢掉当前显式的键序与类型转换（`list(self.tags)`）。
- **把裁剪规则搬到 `extensions/types.py` 或新模块**：`base` 已经是两个 SPI 模块的共享底座，多一个模块只增加跳转。
- **顺手统一 `_verification_result_to_dict`**：语义不同，见上。

## 验证

- **差分对照**：基线 `bf6309cd7` 的 `skill_source` / `connector_source` / `base` 从 git blob 载入，与候选同进程跑同一矩阵
  （4 个类 × 每个字段单独取 23 种值 + 全 `None` / 全空 tuple / 全空 dict / 全非空 + 每类 500 组随机组合 = 3120 组；
  另加 `_verification_result_to_dict` 3174 组），比较序列化结果的 `repr`、键序、值类型名与抛出异常，0 处不一致。
- **相关单测**：新增 `test_sdk_catalogue_dicts.py` 13 项通过（4 个类的满字段键序、最小字段的裁剪结果与"空字符串保留"、
  `tags` / `all_versions` / `metadata` 不与入参共享、4 处都委托给共享助手、`_prune_empty_fields` 的保序 /
  保留 `0`、`False`、`""` / 按 `==` 比较、`_verification_result_to_dict` 规则未被改动）。这 4 个 `to_dict` 此前没有任何测试覆盖。
- **全量单测**：`pytest tests/unit_tests --no-cov -n 4`。候选 9913 通过 / 47 失败 / 7 错误（10005 项）；
  基线与第 5–8 轮同为 `bf6309cd7`，复用该基线运行：9901 通过 / 46 失败 / 7 错误（9992 项）。
  候选独有 1 项（`extensions_v2/test_gateway_file_transfer` 的
  `test_import_preparation_refuses_a_target_changed_while_waiting[disconnect]`），基线独有 0 项；
  第 8 轮已对两棵树各隔离复跑 5 次（候选 3 次、基线 2 次失败，失败参数化项不固定），属于既有抖动。
  13 个新增用例全部通过。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **仓内消费方核对**：`extensions/registry.py` 只导入 `SkillSourceExtension` / `ConnectorSourceExtension`，
  `slash_command.py` 与 `template_schemas.py` 不涉及这 4 个数据类；网关内部没有调用这 4 个 `to_dict` 的路径。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。未运行 integration 与 `st_test`。

## 遗留

- 这 4 个 `to_dict` 的输出是 Provider 与母仓转发模块消费的线上形态，本轮证据基于差分与单测，没有母仓侧端到端验证。
- `_verification_result_to_dict` 与 `_prune_empty_fields` 两套裁剪规则并存。
- `extensions/sdk` 无模块级 AGENTS.md 与集中 spec，本轮以真实代码与行为测试为依据。
