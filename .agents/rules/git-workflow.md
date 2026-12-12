# Git Workflow Rules（agent-gateway）

依据 `CONTRIBUTING.md` 与 `.gitcode/` 模板整理。

## 提交

- Conventional Commits：`<type>(<scope>): <summary>`，type 常用 feat/fix/docs/refactor/test/chore。
- 携带 sign-off：`git commit -s`。
- 按模块粒度拆分提交与 PR：一个 PR 聚焦单一模块/单一职责，保持单个 sign-off 提交（避免多提交触发 `stat/needs-squash`），不混入无关格式化或跨模块顺手重构。
- 所有提交先展示具体计划并取得用户确认；不自动提交、推送或创建 PR。

## 分支

- `feature/<name>`、`fix/<name>`、`refactor/<name>`、`docs/<name>`、`chore/<name>`（或 `codex/<name>`），从 `origin/develop` 基线拉出（历史基线 `agent_os`）。

## PR 与合入

- 先推送分支到个人 Fork 仓，再由个人仓向主仓 `openJiuwen/agent-gateway` 的 `develop` 分支创建 PR，不得直接推送主仓分支。
- 按 `.gitcode/PULL_REQUEST_TEMPLATE.md` 填写问题、变更与测试结果。
- 必须关联 Issue：独立闭环问题使用 `Fixes #<id>`，总跟踪/重构伞形 Issue 使用 `Refs #<id>`（避免合并单个模块 PR 时误关总 Issue）。
- 至少一名 Committer 审查通过、问题全部解决、关联流水线与测试通过后方可合入。
- 禁止合入自己创建的 PR。

## 文档同步

- 功能 PR 同步更新 `docs/zh/`（权威源）与 `docs/en/`（对称），按 Diátaxis 四类归位；
  tutorial 用 `01-` 数字前缀，其余 kebab-case 不编号；更新 docs/README.md 导航。
- 开发过程资产（D/F/B/S）按 `.agents/skills/` 流程维护，与用户文档分工见根 AGENTS.md。
