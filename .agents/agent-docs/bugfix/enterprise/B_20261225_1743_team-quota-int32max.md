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
  - agent_gateway/enterprise/config/manager_config/core/quota/team_quota.py
  - agent_gateway/enterprise/team/quota_policy.py
  - agent_gateway/enterprise/config/manager_config/schemas/quota_schemas.py
  - agent_gateway/config/enterprise/tables/team_quota_models.py
  - tests/unit_tests/enterprise/test_team_quota_int32max.py
designs: []
design_note: "Release 适配：主 B 记录 Gateway 配额与 jiuwenswarm 用户面变更；不新建设计或实现文档，不移入 develop 模块重构。"
---

# 团队配额三参数上限放宽到 INT32_MAX 并统一不限制语义

## 现象

团队配额策略三参数 `max_teams_per_user`（X）/ `max_teammates_per_team`（Y）/ `max_teams_per_org`（Z）校验区间过窄：X/Y 为 1..1000（默认 5），Z 为 0..1000（默认 0，0 表示不限制）。客户环境需要比 1000 更大的上限直至「不限制」：配置 1001..2147483647 被 schema 拒绝（422/ValueError）；X/Y 无不限制写法；零策略集群默认 5/5/不限制，无法表达全放开。

## 根因

release 执行面 `enterprise/team/quota_policy.py` 与管理面 `enterprise/config/manager_config/core/quota/team_quota.py` 各自计算配额，默认 X/Y 为 5、Z 为 0，组织配额读取上限仍为 1000。请求模型和新表定义也使用旧范围及默认值。只移植 develop 的部分文件会漏改管理面，且 release 不存在拆分后的 `team_quota_selection.py`。

## 修复

保留 release 原有结构和策略匹配顺序，只移植配额变更：

- INT32_MAX 常量定义在 release 原有 `team/quota_policy.py`，管理面引用该常量；两条计算路径的三项默认值均改为 INT32_MAX，组织配额读取不再截到 1000。
- 旧组织配额 0 读取为 INT32_MAX，继续不限制；已有有限配额原值保留，不批量改写旧行。无策略时三项默认不限制，模板中已有显式人数限制仍保留。
- X/Y 只接受 1 到 2147483647 的整数，显式配置「不限制」用 2147483647。Gateway 与 Manager 在请求校验和策略写入时均检查边界。旧版 X/Y 最小值为 1，无需迁移。Z 仍接受 0 到 2147483647，写入时将 0 转为 INT32_MAX。
- 用户面 web（jiuwenswarm）INT32_MAX 显示「不限制/unlimited」，团队栏仅展示用户配额用量；保留 release 原先先检查用户配额、再检查组织配额的顺序。
- jiuwenswarm 配额执行继承 Gateway 存储，无需复制一套后端实现；两仓需要配套升级。本轮不移植 agent-runtime，不更改现有部署。
- 同步 PR !1336 检视修订：执行面与管理面读取非有限数值时兜底，写入时将转换异常统一为带字段名的 ValueError；保留 release 原有有限值处理和策略顺序，不移植 develop 模块拆分。旧库测试确认原始 3/7/0 行存在且命中 legacy，并关闭连接；无需额外 commit。
- PR !1339 适用性检视后同步：执行面与管理面共用的 X/Y 读取函数遇负数、非数字、NaN 或无穷大时按 1 并告警，正数封顶 INT32_MAX；缺失、空字符串和旧 0 保留默认值，Z 兼容规则不变。无策略时配置人数也统一处理；补测试连接清理及旧行匹配隔离。release 没有 quota 的索引错分组，本轮不修改索引。

## 验证

- release 候选代码在独立临时容器中验证，使用 release HEAD 基线叠加本地改动；此前 quota/develop 分支的测试与 API 结果不作为本 release 的验收证据。
- Gateway：`test_team_quota_int32max.py`、`test_team_quota_policy_match_expr.py`、`test_quota_match_expr.py` 共 43 项通过。覆盖请求边界、写入校验、新默认值、执行面与管理面一致性，以及有/无组织配额列的旧 SQLite 数据库升级；旧 X/Y 显式值 3/7 保留，旧 Z=0 继续不限制。
- Jiuwenswarm：`test_team_quota.py`、`test_member_limits.py` 共 55 项通过，覆盖有限配额拦截、组织隔离、租约释放、并发准入、显式模板人数限制和成员护栏。日志中的预期异常由用例主动触发，最终无失败。
- release 用户面在独立测试目录执行 `node --test tests/i18nLocales.test.mjs`：7 项通过；`npm run build`（TypeScript 编译及 Vite 打包）通过。构建存在依赖注释、混合导入和大文件提示，不影响成功；尚未进行浏览器页面复核。
- 提交前自查：两仓 12 个变更代码/测试文件与独立测试目录逐文件 SHA256 一致；未引入 develop 配额拆分、策略优先级修复或无关索引。SQLite 缺组织列仍沿用原有补列默认 0，读取时归一，避免改写存量数据。未修改准入锁、事务或并发路径。
- 检视同步后，release 独立源码副本在部署环境容器运行上述三个 Gateway 配额测试文件，64/64 通过；覆盖正负无穷大与 NaN 的两面读取、三字段写入拒绝、旧库策略命中。两份业务源码与测试文件 SHA256 均与本地一致；未修改运行中服务，未新增页面复验，不变更两份 INDEX。
- PR !1339 同步后，上述三个 Gateway 测试文件在 release 独立源码副本运行 82/82 通过，业务源码与测试 SHA256 和本地一致；实际覆盖两面损坏 X/Y 收紧与告警、正数封顶、配置读取及旧库命中。未替换线上代码或重启，未做新页面复验；未另建缺依赖环境。该测试集合与 quota 的 82 项不同。

## 遗留

- 用户面 `TeamMembersPanel` compact 变体中的配额行为不可达死代码（全仓唯一调用传 expanded；收起模式由 CompactTaskList 渲染）：本轮 INT32_MAX→「不限制」文案随代码同步修改但实际不可见，待后续清理或接线时一并处理。
- 本轮不改现有部署，页面人工复核与实际升级演练待后续安排；独立测试不等同于完整部署验收。
- 三个参数均无法表达「零配额/禁用」（X/Y 提交 0 直接 422，Z 的 0 是不限制别名）；回退旧代码时已落库为 INT32_MAX 的行会被旧钳制读成 1000（降级而非锁死）。
