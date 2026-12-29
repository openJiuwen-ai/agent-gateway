---
id: F_20261222_2113_template-create-share
title: 14 个企业模板服务共用 create 落库外壳
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise]
files:
  - agent_gateway/enterprise/config/manager_config/core/template/persistence.py
  - agent_gateway/enterprise/config/manager_config/core/template/a2ui_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/advanced_config_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/agent_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/embedding_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/execution_guard_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/expert_package_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/extension_config_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/mcp_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/model_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/permissions_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/react_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/recommendation_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/skill_prebuilt_template.py
  - agent_gateway/enterprise/config/manager_config/core/template/source_config_template.py
  - tests/unit_tests/enterprise/test_template_persistence_contract.py
  - tests/unit_tests/gateway/test_execution_guard_template.py
designs: []
design_note: 同构 create 流程去重，保留校验顺序、模块内取仓库、落库语义与返回形状；创建日志按检视意见使用仓库名。
---

# 14 个企业模板服务共用 create 落库外壳

2026-12-22，Refs #121。`core/template/` 下 14 个模板服务的 `create` 各自复制同一段流程：
`upsert_template_row(repo, template.get("template_id"), lambda now: builder(template, now=now))`
→ 组装 `{"template_id": normalize_template_id(...)}` → `logger.info("[ManagerConfigReceiver] <集合名> create template_id=%s", ...)`。
只有日志文案里的模板集合名与行建模函数不同。`persistence.py` 已把 get / upsert / update / delete
收敛为共享原语，服务层 `delete` 也有 `delete_template_via_service` 外壳，`create` 是最后一处成组重复。

首版（`432b7ea9f`）由 `persistence.create_template_via_service(repo, template, *, kind, build_row, logger)` 持有这段流程
（已加入 `__all__`）；14 个模块的 `create` 保留各自的入参校验与
`repo = require_enterprise_repository(_TABLE)`，其余委托外壳。生产代码合计 +113/−156
（14 个模块各 +6/−10~12，`persistence.py` +29/−2）。

## 首版保留的差异

| 差异 | 处理 |
| --- | --- |
| 日志文案里的集合名 | `kind` 参数（如 `embedding_templates`），与取仓库用的 `_TABLE`（`embedding_template`，单数）本就不同名 |
| 行建模函数 | `build_row` 参数；`expert_package` 传 `_build_row`，其余传 `_build_row_from_template` |
| 模块专属校验 | 留在各自 `create`：非 dict；body 必需（execution_guard / permissions / react）；template_id 与 template_name 必需（a2ui / advanced_config / recommendation） |
| react 的 `_normalize_template_id` | 仍是 `normalize_template_id` 的薄封装（建行与 update 仍用它）；外壳统一用后者，行为一致 |

## 首版决策

- **外壳收 `repo` 而不是 `table`**：最初版本让外壳自己用 `_TABLE` 取仓库，实测让 8 个现存用例失效
  （`test_execution_guard_template`、`test_package_allowlist_catalog`、
  `test_expert_package_template_swarmflow` 在模板模块上打 `require_enterprise_repository` 补丁后调用 `create`）。
  改为模块内取仓库再传入后，与 `upsert_template_row` / `apply_template_update` 等既有原语一致，
  取仓库与 upsert 的先后顺序也不变，现存测试零改动。
- **保留 `kind` 与 `_TABLE` 两个名字**：表名单数、日志复数是基线事实，合并会改变日志文案或仓库名。
- **不统一 a2a_access_policy / a2a_outbound**：两者自维护 upsert 流程（`self._upsert` 形态不同），不在本轮范围。
- **不触碰 update / delete**：`model_template` / `permissions_template` 的 `delete` 仍内联，属另一问题。

## 首版验证

- **差分对照**：基线 `07df1c09b` 的 14 个模块从 git blob 载入，与候选同进程跑同一矩阵
  （14 个模块 × 12 种入参变体 = 168 组），比较返回、抛出异常、被请求的仓库表名、upsert 参数与行内容、
  日志记录（logger 名 / 级别 / 消息），0 处不一致。
- **新增单测**：`tests/unit_tests/enterprise/test_template_persistence_contract.py` 增加 36 项：外壳的建行、
  更新行（保留库内 `created_at`）、日志文案与“外壳不自行取仓库”；14 个模块的接线（模块内取仓库的表名、
  `kind` 文案、落库行、返回形状）；校验先于委托（非 dict / 缺 body / 缺 template_id / 缺 template_name 时
  不请求仓库、不写库）。该文件 114 项全通过。
- **模板与企业面回归**：`pytest tests/unit_tests/enterprise tests/unit_tests/gateway --no-cov -n 4`
  候选 6971 通过 / 38 失败 / 29 跳过，失败全部落在 mtls、migration、持久绑定、gateway 锁等既有区域，
  无模板相关用例。
- **全量单测**：`pytest tests/unit_tests --no-cov -n 4`。基线 `07df1c09b`：9836 通过 / 48 失败 / 7 错误
  （junit 55 项问题）。候选两次：与基线并行那次 9870 通过 / 50 失败 / 7 错误；单独重跑 9871 通过 /
  49 失败 / 7 错误。两次的 junit 问题集合都包含基线全部 55 项；额外多出的分别是 2 项与 1 项，
  三次候选独有失败互不重复（`test_harmonyos_dev` 进程清理、`test_startup_review_regressions[catalog_hangs]`、
  `extensions_v2` 文件传输 `disconnect`），在候选单独复跑均通过；本轮新增的 36 项在两次全量中全部通过。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。
  未验证完整 `uv sync --locked` 环境，未运行 integration 与 `st_test`。

## 2026-12-23 检视修订（!1213）

- `create_template_via_service(repo, template, *, build_row, logger)` 不再接收 `kind`。14 个服务的创建日志
  直接使用 `repo.store_name`（如 `advanced_config_template`），替代首版保留复数集合名的决定。
  校验错误仍使用复数集合名；取仓库、落库、返回值和 update / delete 不变。
- `Callable` 的位置参数列表无法表达仅限关键字的 `now`，改用 `_TemplateRowBuilder` 协议声明
  `(template, *, now: datetime)`，与 `utc_now()` 的返回类型、实际调用及 14 个建行函数一致。
- 同一 Windows / Python 3.14 环境下，更新后的 16 个创建用例在首版因必传 `kind` 或复数日志失败。
  修订后 `pytest --no-cov` 运行 `tests/unit_tests` 下的 `test_*template*.py` 和 `test_package_allowlist_catalog.py`，
  244 项通过，含执行护栏 HTTP 入口。另用 `EnterpriseRecordRepository` 和模拟存储验证 14 个服务的新增与已有行更新，
  28 组日志名均与写入表名一致。未重跑全量、integration 或 `st_test`。

## 遗留

- 日志记录的 `filename` / `lineno` / `funcName` 从各模块的 `create` 变为
  `persistence.create_template_via_service`；logger 名、级别不变，生产日志格式不含这些来源字段。
- `model_template` / `permissions_template` 的 `delete` 仍内联。
- `a2a_access_policy_template` / `a2a_outbound_template` 仍自维护 upsert 流程。

## 2026-12-28 实施演进：14 个模板服务的更新校验和结果处理

继创建流程共享后，同一组服务把 `update` 的公共规则也交给 `persistence.py`。
首版「不触碰 update」仅描述当时的范围。本次保留创建、删除和两类 A2A 服务的实现，
也不改变 PATCH 接口、字段规则、持久化格式和刷新策略。无独立设计，Refs #121。

`template_routers._add_template_crud` 调用各服务的 `update`。`prepare_template_update` 先检查
ID 和非空更新对象，再用各服务的请求模型校验，最后归一化 ID，以保留多个参数同时非法时
的报错顺序。专家包服务仍把假值 ID 视为缺失。`finish_template_update` 在写入未命中时抛出
原有 `ValueError`，仅成功才写日志。更新日志沿用服务的集合名和 logger，`stacklevel=2`
保留服务调用位置，不套用创建日志的 `repo.store_name`。

没有把整个更新过程套入创建流程。Agent、Embedding 和 Model 只在行更新时读取，
其余 11 个服务预读未命中后仍可再次读取。合并两次读取会改变记录在两次读取之间出现时
的结果。各服务保留取仓库、字段合并和写入顺序。创建与更新契约测试共用 `SERVICE_CASES`。

### 更新流程验证

Windows、Python 3.14、`PYTHONUTF8=1`，`python -m pytest --no-cov -q -o log_cli=false`：

- `tests/unit_tests/enterprise/` 下的 `test_template_persistence_contract.py`、`test_template_id_normalization.py`、
  `test_template_switch_contract.py`、`test_expert_package_template_swarmflow.py`、`test_advanced_config_template_service.py`、
  `test_a2ui_config_service.py`、`test_recommendation_config_service.py`、`test_model_template.py`、`test_source_config_template_schema.py`，
  以及 `tests/unit_tests/gateway/` 下的 `test_execution_guard_template.py`、`test_expert_package_skips_refresh.py`、
  `test_react_template.py`、`test_agentos_template.py`、`test_package_allowlist_catalog.py`。
  `c0f968152` 和 `6f4539aaa` 两个基线各 260 通过，候选新增 43 项后各 303 通过。新增用例覆盖更新校验顺序、读写次数、
  未命中和日志，以及 React 模板首读未命中、再次读到、写入时消失的情形。
- 12 月 22 日在 `bf6309cd7` 上运行上述范围除 `test_model_template.py`、`test_source_config_template_schema.py`、
  `test_agentos_template.py`、`test_package_allowlist_catalog.py` 外的测试，原实现加回归与候选各 186 通过。
  12 月 26 日在 `0aca99c8d` 上适配已合入的创建流程，完整范围基线 260 通过，加回归后原实现和候选各 303 通过。
- 本次重放 14 类服务各 14 组输入，与 12 月 26 日基线快照比较，196 组结果、异常、入参、
  仓库调用与格式化日志均一致。覆盖正常更新、未命中、两次读取间出现、写入时消失、读写异常及非法输入。
  首读未命中、再次可读时 11 类成功，另 3 类仍报未找到。
- FastAPI TestClient 通过实际路由与服务执行 28 次 PATCH。未命中返回 404、不写入也不刷新；
  命中返回 200、写入一次，除专家包外各刷新一次。仓库与刷新函数使用替身，读写竞争通过顺序返回模拟。
  未连接企业集群或真实数据库。读库策略、请求模型或错误映射变化后需重验。

### 2026-12-28 检视修订（!1366）

14 个服务的 `update` 直接传入取仓库用的 `_TABLE`，不再各自维护集合名和未命中标签。
表名为单数，校验错误与成功日志沿用加 `s` 的集合名，未命中仍将表名中的下划线换为空格。
契约测试保留独立的集合名预期，避免表名变化时预期随实现一起改变。
在上述环境和范围重验，`7d2f7fbed` 基线 260 项通过，修订后 303 项通过；
196 组服务调用与 28 次 PATCH 对照原快照均无差异。新增不同命名规则的模板时需复核文案。
