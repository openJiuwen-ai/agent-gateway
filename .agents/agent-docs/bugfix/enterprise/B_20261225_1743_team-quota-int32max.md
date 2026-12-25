---
id: B_20261225_1743_team-quota-int32max
title: 团队配额三参数上限 1000 且 X/Y 无不限制表达
type: B
author: zmingh
author_email: sicilyzhu@foxmail.com
modules:
  - agent_gateway/enterprise
  - agent_gateway/enterprise/config/manager_config
  - agent_gateway/config/enterprise/tables
files:
  - agent_gateway/enterprise/team_quota_selection.py
  - agent_gateway/enterprise/team/quota_policy.py
  - agent_gateway/enterprise/config/manager_config/schemas/quota_schemas.py
  - agent_gateway/config/enterprise/tables/team_quota_models.py
  - tests/unit_tests/enterprise/test_team_quota_int32max.py
  - tests/unit_tests/enterprise/test_quota_priority_bounds.py
  - tests/unit_tests/enterprise/test_team_quota_policy_match_expr.py
  - tests/unit_tests/enterprise/test_team_quota_usage_filter.py
designs: []
design_note: "无独立 D：范围/归一/兼容方案与用户逐项确认后直接实施；manager 侧与用户面配套改动分别在 agent-runtime、jiuwenswarm 仓，见各仓 INDEX 备注。"
---

# 团队配额三参数上限放宽到 INT32_MAX 并统一不限制语义

## 现象

团队配额策略三参数 `max_teams_per_user`（X）/ `max_teammates_per_team`（Y）/ `max_teams_per_org`（Z）校验区间过窄：X/Y 为 1..1000（默认 5），Z 为 0..1000（默认 0，0 表示不限制）。客户环境需要比 1000 更大的上限直至「不限制」：配置 1001..2147483647 被 schema 拒绝（422/ValueError）；X/Y 无不限制写法；零策略集群默认 5/5/不限制，无法表达全放开。

## 根因

归一化真源 `agent_gateway/enterprise/team_quota_selection.py`（执行面与管理面共用）把上限钳制在 1000，三个默认常量为 5/5/0，且只有 Z 参数定义了 0=不限制。放宽需三仓联动：jiuwenswarm 直接 import 本仓 `team.quota_policy` / `team_quota_selection`（两仓必须同批部署），manager 侧 schema 与读侧归一在 agent-runtime。MySQL INT 列上界即 INT32_MAX=2147483647，与 priority 列既有 INT32 边界处理同构，Schema 层须提前拦截越界值。

## 修复

单点归一 + 上限放宽，执行面 `limit > 0` 门控零改动：

- INT32_MAX 常量上移 selection 模块；三个默认常量改为 INT32_MAX；钳制上限 1000→INT32_MAX。
- 读时归一：读到的 `<=0` 一律按 INT32_MAX 处理（防御性兜底）——存量 Z=0 行为不变（仍不限制）；无策略集群默认变为全不限制（唯一有意的行为变化，发布说明需写明）。
- X/Y 只接受 1 到 2147483647 的整数，显式配置「不限制」用 2147483647。Gateway 与 Manager 在请求校验和策略写入时均检查边界。旧版 X/Y 最小值为 1，无需迁移。Z 仍接受 0 到 2147483647，写入时将 0 转为 INT32_MAX。
- 展示分轨：用户面 web（jiuwenswarm）INT32_MAX 显示「不限制/unlimited」，团队栏仅展示用户配额用量；管理面 web（agent-runtime）按实际数值千分位显示 2,147,483,647，X/Y 表单最小值改 1、报错文案改「1 到 2147483647 的整数」（Z 不变），配额参数 hint 更新（含 Leader 计数说明）。
- 跨仓改动：agent-runtime manager_server（schemas/models/core/quota/team_quota_policy.py）+ manager_web 表单校验与 i18n + 接口/设计/表结构文档 X/Y 行取值范围；jiuwenswarm 前端 6 文件 + `tests/unit_tests/agentserver/test_team_quota.py` 对齐。
- 上线顺序硬约束：jiuwenswarm 与 gateway 同批（旧 selection 的 `min(1000)` 会把新值读成 1000）；manager 同批或后于 gateway。
- PR !1336 检视补强：四处配额数值转换统一处理非有限浮点引发的异常，读侧按原规则兜底、写侧转为参数错误。旧行兼容用例增加原始零值与命中策略 ID 断言，并在结束时关闭连接；SQLite 已自动提交且复用连接，无需额外 commit。

## 验证

- 部署环境单测：Gateway 四个配额测试文件 56 项通过，Manager `test_int32_field_bounds.py` 6 项通过，AgentServer `test_team_quota.py` 39 项通过。
- Manager API 端到端：X、Y 分别提交 0、-1、2147483648，六次均返回 422 并指出对应字段。用停用的临时策略验证合法写入：省略三项均读回 2147483647；X/Y 互换两个边界值 1 和 2147483647 后均原值读回；同次提交的 Z=0 均读回 2147483647。测试后已删除临时策略。
- 前端产物核对：用户面 dist 含 INT32_MAX 数值与 unlimited 文案特征；管理面 dist 含千分位与 2147483647 特征；web pod 服务产物与构建哈希一致，部署验收「Gateway imported source hashes match specified repositories」通过。
- 页面级展示（管理面千分位/用户面「不限制」文案与团队栏精简）由用户在两端入口复核。
- 检视修订后，在部署环境 Gateway 容器的独立临时源码副本运行上述四个配额测试文件，73 项通过（含正负无穷大、NaN 的读写边界和旧行命中断言）；未替换服务运行代码，未做新的网页复验。

## 遗留

- 用户面 `TeamMembersPanel` compact 变体中的配额行为不可达死代码（全仓唯一调用传 expanded；收起模式由 CompactTaskList 渲染）：本轮 INT32_MAX→「不限制」文案随代码同步修改但实际不可见，待后续清理或接线时一并处理。
- release 线适配未开始：jiuwenswarm `releases/0.2.10` 与 gateway `release/0.1.1` 的 quota_policy 为未拆分旧结构，需单独一套改动。
- 三个参数均无法表达「零配额/禁用」（X/Y 提交 0 直接 422，Z 的 0 是不限制别名）；回退旧代码时已落库为 INT32_MAX 的行会被旧钳制读成 1000（降级而非锁死）。
