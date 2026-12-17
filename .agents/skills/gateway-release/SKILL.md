---
name: gateway-release
description: Agent-Gateway（仓库 agent-gateway，PyPI 发行名 openjiuwen-agent-gateway）的发版全流程。在 release 分支上把版本号与内核、协议包、运行时依赖改为 PyPI 版本并重新生成锁文件，提 WorkSwarm 基线，做发版前验证（uv lock --check、官方源同步、全量 UT、ST），构建并校验 wheel，逐项确认后上传 PyPI，最后核对 tag 与下游 swarm 的版本钉。凡是用户提到 gateway 或网关的发版、出发布包、准备 release 分支、把 git 依赖换成 PyPI 版本、上传 openjiuwen-agent-gateway、核对网关 tag 或版本对应关系，即使没有说“发版”二字也要使用。
---

# Agent-Gateway 发版流程

把 `agent-gateway` 的 release 分支发布成 PyPI 包 `openjiuwen-agent-gateway`。流程分五段：准备、验证、构建、上传、收尾，每段结尾有一个关卡，拿到关卡要求的事实才能进入下一段。

上传 PyPI 不可撤回，是整条流程里唯一必须逐项取得用户确认的动作。提交、推送、建 MR 按用户当次的指示执行；分支只推个人 fork，不要推 upstream。

命令和判据放在引用文件里，做到哪一段读哪一份：

| 段落 | 读什么 |
|---|---|
| 准备发布分支 | [准备](references/prepare.md) |
| 发版前验证 | [验证](references/verify.md) |
| 构建发布包、上传 PyPI | [构建与上传](references/build-and-publish.md) |
| tag、下游、版本文档 | [发版后收尾](references/after-release.md) |

重复性的检查（依赖里有没有 git 地址、发布包元数据、PyPI 上已有哪些版本）用 [scripts/release_checks.sh](scripts/release_checks.sh)，不要每次重新拼命令。

## 开工前先确定的信息

| 要确定什么 | 说明 |
|---|---|
| 目标版本和发布分支 | 例如 0.1.2 和 `release/0.1.2`。分支要在上游已经存在 |
| 内核 `openjiuwen`、协议包 `openjiuwen-e2a`、运行时 `openjiuwen-runtime-foundation` 的版本 | 由用户给出。三个版本都必须已经在 PyPI 上，否则锁文件生成不出来 |
| WorkSwarm 基线版本 | 随包发布的桌面端版本号，写在 `agent_gateway/common/_build_config.py` 里。由用户给出，不要拿举例的数字直接用 |
| 是否只发 wheel | 先例（0.1.0、0.1.1）都是只发 wheel，默认沿用，上传前再确认 |

缺少的项目只补问缺失的那几项。判断“某版本是否已发布”“某提交在哪个分支”之前先 `git fetch upstream`，一律按 upstream 引用取数，本地分支可能落后很多。

协议包如果还没发版，要先走协议仓的流程：在 develop 上把三处版本号（`pyproject.toml`、`e2a/__init__.py` 的 `__version__`、`README.md`）改成新版本并提 MR，构建 wheel 上传 PyPI，再把 develop 同步到 main，由维护者建 Release 和 tag（`agent-protocol-V<版本>`）。

## 流程与关卡

### 1. 准备发布分支

从上游的 release 分支开 worktree 和 fork 分支，改 `pyproject.toml`（包名、版本号、三个依赖改为 PyPI 版本号、删除 `[tool.uv.sources]`），重新生成 `uv.lock`，把 WorkSwarm 基线提到用户给的版本。依赖与版本号、WorkSwarm 基线分成两个提交，便于单独调整。

关卡：`pyproject.toml` 里没有任何 git 仓库地址；`uv.lock` 里没有 git 来源；用户确认过 WorkSwarm 基线版本。

### 2. 发版前验证

在 MR 分支上依次做：`uv lock --check`、按官方 PyPI 源同步环境、全量 UT、ST。出现失败时，先用未改动的基线复现同一个用例，再判断是原有失败还是这次引入的。

关卡：`uv lock --check` 通过；UT 中没有这次改动引入的失败；ST 全部通过；验证结果写进了 MR 描述。

### 3. 构建发布包

可以在 MR 合入前构建。清理后用 `uv build` 出包，校验元数据和内容，记录 sha256。MR 合入后重新取上游分支，确认 release 分支顶端的内容与构建用的提交一致，不一致就重新构建。

关卡：元数据里的包名、版本、依赖版本正确且没有 git 地址；干净环境能安装并运行；release 分支顶端与包的源码一致。

### 4. 上传 PyPI

先把要上传的文件、sha256、包的内容、目标项目和 token 权限逐项列给用户，取得明确确认。执行前自动再核对三件事：文件 sha256 没变、PyPI 上还没有这个版本、release 分支顶端没有变化。上传后从 PyPI 查询该版本和 sha256。

关卡：用户明确说“上传”；PyPI 上能查到该版本且 sha256 一致。

### 5. 发版后收尾

核对 tag `V<版本>` 指向的是 release 分支顶端；检查上游是否还有针对同一分支的依赖 MR，它们可能与已合入的改动冲突；提醒下游 swarm 的 release 分支改用 PyPI 版本钉；更新版本对应文档。

关卡：tag 指向正确，或已把偏差告知用户；下游需要做的事已经告诉用户。

## 容易出错的地方

- **冒烟测试要隔离 HOME**：已安装的 `agent-gateway` 启动时会对真实的 `~/.jiuwenswarm` 做目录初始化。测试时把 `HOME` 和 `JIUWENSWARM_DATA_DIR` 指到临时目录。
- **冒烟测试的工作目录**：在含有 `agent_gateway/` 源码的目录里执行 `python -c "import agent_gateway"`，导入的是源码而不是已安装的包。切到中性的目录再测。
- **合并方式影响提交号**：MR 以合并提交方式合入时，分支顶端的内容与 MR 分支相同；以 squash 方式合入时提交号会变。核对内容用 `git diff --quiet <构建提交> upstream/release/<分支>`，不要只比提交号。
- **zsh 的变量写法**：`"$ref:uv.lock"` 会被当成大写修饰符，要写成 `"${ref}:uv.lock"`。
- **预发布依赖要写 `==`**：只有预发布版本的依赖（如 `0.1.2b1`）写成裸依赖或 `>=` 会落到旧稳定版，缺模块不会在安装期报错，要到运行时才暴露。
- **PyPI 项目页描述随文件固化**：上传后不能网页修改，同名文件不能覆盖，描述有误只能发新版本。
