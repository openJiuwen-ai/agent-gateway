---
description: Shared instructions for AI coding assistants in agent-gateway.
---

# AGENTS.md

Shared instructions for AI coding assistants working in `agent-gateway`.
Keep this file specific, factual, and cross-tool. Prefer nearby code and
tests over assumptions.

`pyproject.toml` is the canonical source of truth for Python/tooling
settings；`CONTRIBUTING.md` 定义提交、分支与文档规范。

## What This Repo Is

agent-gateway 是 AgentServer 的渠道/协议前置网关（Python 包 `agent_gateway`）：

- `application/`、`startup/`、`transport/`：装配根、分阶段启停与 uvicorn 监听。
- `routing/`、`southbound/`：协议运行时、E2A 代理与南向内部契约。
- `channel_manager/`、`im_pipeline/`、`message_handler/`：渠道抽象与 IM/消息管道。
- `cron/`（含 `domain/`、`storage/`、`delivery/` 子包）、`heartbeat/`、`config_poll/`、`runtime/`：定时任务、心跳代理、配置轮询；cron 业务模型与存储实现不再放在 `runtime/cron/`。
- `storage/`、`storage_assembly/`、`config/`：存储屏蔽层、按 edition 装配与配置 Repository。
- `auth/`、`enterprise/`：OAuth/会话凭据、企业平面与 edition 闸门。
- `extensions/`、`extensions_v2/`：V1 扩展资产与 V2 扩展运行时。
- `common/`：无状态公共真源（配置读取、日志初始化、协议方法等）。
- `tests/unit_tests/`：快速确定性覆盖；`tests/integration/`：真实本地 HTTP/WS；
  `st_test/`：黑盒 ST，默认不收集。
- `docs/`：用户文档，Diátaxis 四分类，中文 zh/ 为权威源、en/ 对称。公共行为变化时同步更新。

## Instruction Priority

- Follow system, tool, and user instructions first, then this file, then
  module-local docs.
- Before changing behavior, inspect the touched module, its exported
  surface in `__init__.py`, and nearby tests/examples.
- Prefer small, targeted diffs. Do not refactor unrelated areas
  opportunistically.

## Maintenance Scope

- TUI 已停止维护。除非用户明确要求，需求分析、设计、开发和测试验收默认不包含 TUI 新功能适配，
  检视时不将 TUI 未与 Web 等渠道同步新增能力视为遗漏。此规则不适用于 CLI。
- 保留现有 TUI 实现，不因停止维护而删除或重构，也不为新需求增加 TUI 专属兼容逻辑。
  共享协议、公共组件和其他渠道仍须遵守既有契约与回归测试要求。
- 历史设计、spec 和开发记录中的 TUI 描述不代表后续功能需要同步适配。

## Core Boundaries

- 禁止反向 import jiuwenswarm；守卫脚本 `scripts/check_no_jiuwenswarm_import.py`（基线只减不增）。
- 上游 `openjiuwen`（agent-core）与 `openjiuwen-e2a`（agent-protocol）在 `[tool.uv.sources]`
  以 git+rev 钉住；跨仓改动流程见 `.agents/rules/dependency-boundaries.md`。
- 企业闸门 `enterprise/edition.py::is_enterprise()`；开源路径不得依赖企业装配，
  企业 plane 装配失败抛错不回退。
- `southbound/contracts.py` 是与 AgentServer 的内部契约边界；错误码为字符串常量，
  无全局枚举，不引入第二套错误模型。

## Commands

- Setup: `uv sync`
- Unit tests: `./run_tests.sh -u`
- Integration tests: `./run_tests.sh -i`
- Parallel (xdist): `./run_tests.sh -p`
- Targeted test: `.venv/bin/python -m pytest tests/unit_tests/<path>`
  （`pytest.ini` 默认带 cov、asyncio auto、filterwarnings=error）
- Black-box ST: `.venv/bin/python -m pytest st_test/testcases_gateway --no-cov`
- Build: `bash scripts/build.sh`

## More Detail

- Code style: `.agents/rules/code-style.md`
- Testing: `.agents/rules/testing.md`
- Git workflow: `.agents/rules/git-workflow.md`
- Logging & errors: `.agents/rules/logging-errors.md`
- Dependency boundaries: `.agents/rules/dependency-boundaries.md`
- 贡献规范（提交/分支/PR/文档）：`CONTRIBUTING.md`
- 架构与协议用户文档：`docs/zh/explanation/architecture.md`、
  `docs/zh/reference/e2a-protocol.md`、`docs/zh/reference/logging.md`

## AI coding 流程与文档基础设施

本仓库项目级 skill 维护在 `.agents/skills/`，按当前任务阶段读取：

- `.agents/skills/jw-coding-flow/SKILL.md`：需求、设计、开发、检视与交付的流程入口。
- `.agents/skills/jw-design/SKILL.md`：仅设计阶段，包含设计概览、架构和特性方案参考。
- `.agents/skills/jw-dev/SKILL.md`：开发、测试、契约同步及 feature / bugfix 记忆维护。
- `.agents/skills/jw-review/SKILL.md`：代码检视入口；按 agent-gateway 技术定位、模块规则/spec 审视工作区、提交或分支差异，核对跨层影响、兼容与回归证据并交接复查，不限定 PR 场景。
- `.agents/skills/jw-testing/SKILL.md`：独立撰写与维护转测文档，输出暂存本地被忽略的 designs/testing/，不进入设计生命周期或索引。

**编码开发必须使用 jw-coding-flow**：凡是实现特性、修复缺陷、重构或补写测试等改动代码的任务，动手前先读取
`.agents/skills/jw-coding-flow/SKILL.md`，按其阶段路由与强制要求选择 jw-design / jw-dev 等阶段 skill，不得跳过直接改代码。

模块级 AGENTS.md 与集中 spec 正在逐步建立；缺失时以真实代码、`docs/zh/reference/` 与行为测试为依据，
不虚构模块规范。全局架构设计文档（overview / architecture）尚未建立，架构事实以
`docs/zh/explanation/architecture.md` 与代码为准。

实际资产位于 `.agents/agent-docs/` 的 `designs/`、`specs/`、`features/`、`bugfix/`。
新 design 使用 `D-YYYYMMDD-HHMM-<slug>`；feature / bugfix 使用 `F_` / `B_` 加 `YYYYMMDD_HHMM` 和主题。时间均采用 Asia/Singapore，
精确到分钟；spec 沿用 `S_NN_<slug>` 命名。具体位置与交接规则见对应 skill。
不运行格式化工具或仓库未配置的静态检查（ruff、pylint、mypy 等）。

## D / F / B / S 文档约定

文档根目录为 `.agents/agent-docs/`；元数据、作者与索引规则见 `.agents/skills/jw-design/references/document-metadata.md`。

| 类型 | 用途 | 位置 |
|---|---|---|
| D | 开发前方案、取舍与真实评审/确认 | `designs/proposals/` → `active/` → `archive/` |
| F | 实际实施、开发决策、设计偏差、验证与遗留 | 新文件直接放 `features/F_YYYYMMDD_HHMM_<slug>.md`，不分模块子目录 |
| B | 故障现象、根因、修复决策与回归证据 | `bugfix/<module>/B_YYYYMMDD_HHMM_<slug>.md` |
| S | 当前有效契约、接口、状态与不变量 | `specs/<module>/S_NN_<slug>.md` |

受管文档（含说明与生成索引）必须有 YAML frontmatter。author 使用创建时仓库有效的 Git user.name，author_email 使用对应 user.email；后续普通修改不覆盖原作者。
F/B 必须显式声明 designs；有 D 填完整标识列表，无独立 D 填 [] 并写 design_note，历史待核实用 null 并说明。
modules/files 记录实际模块和代码范围，不能用作者表示长期维护权或把历史设计当成当前实现事实。
写作、修改、迁移文档后在本任务中自动执行：

```bash
python .agents/skills/jw-design/scripts/sync_documents.py --document <本次新建文档路径>
```

执行 Python 前按本仓要求初始化环境（`.venv`）；仅刷新索引时省略 --document。工具维护根总索引及 D/F/B/S 分类索引，不手工改索引。
这项同步是写作收尾，不安装 watcher/Git hook，不授权提交；检视阶段保持候选只读。转测资料继续由 jw-testing 独立管理，不进入正式索引。