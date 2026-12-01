# Git Workflow Rules（agent-gateway）

依据 `CONTRIBUTING.md` 与 `.gitcode/` 模板整理。

## 提交

- Conventional Commits：`<type>(<scope>): <summary>`，type 常用 feat/fix/docs/refactor/test/chore。
- 携带 sign-off：`git commit -s`。
- 提交身份使用当前 git 用户；命令环境若注入 GIT_COMMITTER_NAME/EMAIL，需显式覆盖：

```bash
GIT_COMMITTER_NAME="$(git config user.name)" GIT_COMMITTER_EMAIL="$(git config user.email)" git commit -s ...
```

- 提交前 `git fetch upstream` 并 rebase 到上游基线分支（当前 `develop`，历史基线 `agent_os`）。
- 一个提交/PR 只做一件事，不混入无关格式化或重构。
- 所有提交先展示具体计划并取得用户确认；不自动提交、推送或创建 PR。

## 分支

- `feature/<name>`、`fix/<name>`、`docs/<name>`、`chore/<name>`，从上游基线拉出。
- 不以任何方式修改上游远端分支（直接 push/merge/rebase 远端等）。

## PR 与合入

- 按 `.gitcode/PULL_REQUEST_TEMPLATE.md` 填写问题、变更与测试结果。
- 至少一名 Committer 审查通过、问题全部解决、关联流水线与测试通过后方可合入。
- 禁止合入自己创建的 PR。

## 文档同步

- 功能 PR 同步更新 `docs/zh/`（权威源）与 `docs/en/`（对称），按 Diátaxis 四类归位；
  tutorial 用 `01-` 数字前缀，其余 kebab-case 不编号；更新 docs/README.md 导航。
- 开发过程资产（D/F/B/S）按 `.agents/skills/` 流程维护，与用户文档分工见根 AGENTS.md。