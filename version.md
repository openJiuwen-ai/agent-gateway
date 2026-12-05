# Agent-Gateway 版本对应关系

本文记录 Agent-Gateway 各版本与其依赖的内核、协议、运行时组件，以及下游 WorkSwarm 之间的版本对应关系。

数据截至 **2026-12-05**，取自各相关仓库的分支与 tag、PyPI 和 GitCode Release；时间均为北京时间。分支顶端的提交会继续前移，复核时以提交号和 tag 为准。

## 1. 一览

| Agent-Gateway 版本 | 状态 | 位置 | 提交 | 内核 `openjiuwen` | 协议 `openjiuwen-e2a` | `openjiuwen-runtime-foundation` | WorkSwarm 基线 |
|---|---|---|---|---|---|---|---|
| **0.1.0** | 已发布 | `release/0.1.0`，tag `V0.1.0` | `9ba942ac2` | 0.1.21 | 0.3.0 | 0.1.2b1 | 0.2.9 |
| **0.1.1** | 已发布 | `release/0.1.1` | `4a8ee6b9e` | 0.1.22 | 0.3.1 | 0.1.2b3 | 0.2.10 |
| 开发线 | 未发版 | `develop` | `26ccce6ed` | git `286f9a326`（包内版本 0.1.21） | git `151460040`（包内版本 0.3.0） | git `70548ece`（包内版本 0.1.0） | 0.2.8 |

已发布版本用 PyPI 版本号钉依赖，开发线用 git 提交钉依赖。tag `V0.1.1` 指向的是开发线而不是 `release/0.1.1`，详见第 5 节。

## 2. 各版本明细

### 0.1.0

| 项 | 值 |
|---|---|
| 分支与提交 | `release/0.1.0`，`9ba942ac2`（2026-11-20）；tag `V0.1.0` 指向同一提交 |
| 分支来源 | 2026-11-05 从 develop `ab7349af2` 切出，此后分支上累计 35 个 develop 没有的提交 |
| 发行包 | [`openjiuwen-agent-gateway` 0.1.0](https://pypi.org/project/openjiuwen-agent-gateway/0.1.0/)，2026-11-20 21:33 上传 PyPI（仅 wheel） |
| GitCode Release | `agent-gateway-V0.1.0`，2026-11-20 22:22 |
| 依赖 | `openjiuwen==0.1.21`、`openjiuwen-e2a==0.3.0`、`openjiuwen-runtime-foundation==0.1.2b1` |
| WorkSwarm 基线 | 0.2.9 |
| 对应的 WorkSwarm | WorkSwarm 0.2.9 依赖 `openjiuwen-agent-gateway==0.1.0` |

### 0.1.1

| 项 | 值 |
|---|---|
| 分支与提交 | `release/0.1.1`，`4a8ee6b9e`（2026-12-04）；发行包构建自 `0b10839d5`，两者源码树相同 |
| 分支来源 | 2026-11-24 从 develop `f7bd195d4` 切出，此后分支上累计 27 个 develop 没有的提交 |
| 发行包 | [`openjiuwen-agent-gateway` 0.1.1](https://pypi.org/project/openjiuwen-agent-gateway/0.1.1/)，2026-12-04 22:09 上传 PyPI（仅 wheel） |
| GitCode Release | `V0.1.1`，2026-12-04 22:13；同名 tag 指向 develop `26ccce6ed`，详见第 5 节 |
| 依赖 | `openjiuwen==0.1.22`、`openjiuwen-e2a==0.3.1`、`openjiuwen-runtime-foundation==0.1.2b3`（`enterprise` extra） |
| WorkSwarm 基线 | 0.2.10 |
| 对应的 WorkSwarm | jiuwenswarm `releases/0.2.10` 目前依赖 gateway 提交 `f6db314722`，即本分支改用 PyPI 版本号钉之前的提交 |

### 开发线

| 项 | 值 |
|---|---|
| 分支与提交 | `develop`，`26ccce6ed`（2026-12-04） |
| 包名与版本号 | `agent-gateway` / `0.0.1` |
| 依赖 | agent-core `286f9a326`、agent-protocol `151460040`、agent-runtime `70548ece`，均为 git 提交钉；另有 `ag-ui-protocol==1.0.0` |
| WorkSwarm 基线 | 0.2.8 |
| 对应的 WorkSwarm | jiuwenswarm `develop` 目前依赖 gateway 提交 `33f27d7238`（2026-12-02） |
| 下一版本 | 平台里程碑 `agent-gateway 0.1.2` 已创建，尚无 `release/0.1.2` 分支 |

版本号只在发布分支上写入。develop 的 `pyproject.toml` 自 2026-10-29 起一直是包名 `agent-gateway`、版本 `0.0.1`；两次发版都是在发布分支上把包名改为 `openjiuwen-agent-gateway`、写入版本号，并把依赖从 git 提交钉换成 PyPI 版本号钉（0.1.0 为 !279，0.1.1 为 !574）。

## 3. 上游组件版本对照

### 已发布版本

| 组件 | 所在仓库 | 版本 | 仓库 tag | 上传 PyPI 时间 | 使用方 |
|---|---|---|---|---|---|
| `openjiuwen` | agent-core | 0.1.21 | `v0.1.21` | 2026-11-20 19:41 | Agent-Gateway 0.1.0、WorkSwarm 0.2.9 |
| `openjiuwen` | agent-core | 0.1.22 | `v0.1.22` | 2026-12-04 18:58 | Agent-Gateway 0.1.1 |
| `openjiuwen-e2a` | agent-protocol（`openjiuwen-e2a/`） | 0.3.0 | `agent-protocol-V0.3.0` | 2026-11-20 17:58 | Agent-Gateway 0.1.0、WorkSwarm 0.2.9 |
| `openjiuwen-e2a` | agent-protocol（`openjiuwen-e2a/`） | 0.3.1 | `agent-protocol-V0.3.1` | 2026-12-04 20:53 | Agent-Gateway 0.1.1 |
| `openjiuwen-runtime-foundation` | agent-runtime（`foundation/`） | 0.1.2b1 | 无（仓库 tag 最新为 `v0.1.1`） | 2026-11-19 20:11 | Agent-Gateway 0.1.0、WorkSwarm 0.2.9 |
| `openjiuwen-runtime-foundation` | agent-runtime（`foundation/`） | 0.1.2b2 | 无 | 2026-12-01 17:38 | 无 |
| `openjiuwen-runtime-foundation` | agent-runtime（`foundation/`） | 0.1.2b3 | 无 | 2026-12-04 14:29 | Agent-Gateway 0.1.1 |

### 开发线使用的 git 提交

| 仓库 | 提交 | 提交日期 | 包内版本 | 与已发布版本的关系 | 使用方 |
|---|---|---|---|---|---|
| agent-core | `286f9a326` | 2026-12-02 | 0.1.21 | — | Agent-Gateway develop |
| agent-core | `15aacd524a` | 2026-12-04 | 0.1.21 | — | jiuwenswarm develop |
| agent-core | `96e1f28234` | 2026-12-03 | 0.1.21 | — | jiuwenswarm `releases/0.2.10` |
| agent-protocol | `151460040` | 2026-11-27 | 0.3.0 | 晚于 `agent-protocol-V0.3.0`，早于 `agent-protocol-V0.3.1` | Agent-Gateway develop、jiuwenswarm develop |
| agent-protocol | `10ad4a2ee` | 2026-11-18 | 0.3.0 | 属于 `agent-protocol-V0.3.0` | jiuwenswarm `releases/0.2.10` |
| agent-runtime | `70548ece` | 2026-12-03 | 0.1.0 | 仓库内没有对应的 tag | Agent-Gateway develop |

## 4. WorkSwarm 对应

WorkSwarm 的仓库是 jiuwenswarm，它通过依赖 `openjiuwen-agent-gateway`（已发布版本）或 `agent-gateway` 的 git 提交（开发中的版本）来引入 Agent-Gateway。

| WorkSwarm 版本 | 分支与提交 | 依赖 gateway 的方式 | `openjiuwen` | `openjiuwen-e2a` | `openjiuwen-runtime-foundation` |
|---|---|---|---|---|---|
| 0.2.9 | `releases/0.2.9`，分支顶端 `3df89588f3`（2026-12-03）；tag `v0.2.9` 为 `453dce3054`（2026-11-21） | PyPI `openjiuwen-agent-gateway==0.1.0` | 0.1.21 | 0.3.0 | 0.1.2b1 |
| 0.2.10（未发版，分支内版本号为 0.2.9.beta5） | `releases/0.2.10`，`29f8aa949d`（2026-12-05） | git `f6db314722` | git `96e1f28234` | git `10ad4a2ee` | 0.1.2b3 |
| 开发线（版本号 0.2.9.beta5） | `develop`，`719cbcd666`（2026-12-05） | git `33f27d7238` | git `15aacd524a` | git `151460040` | 0.1.2b1 |

jiuwenswarm 的 `releases/0.2.8` 线（tag `v0.2.8`）不依赖 agent-gateway，没有对应的 Agent-Gateway 版本。

## 5. 需要留意的地方

- **tag `V0.1.1` 不在发布分支上。** 它指向 develop 顶端 `26ccce6ed`，而 PyPI 上的 0.1.1 构建自 `release/0.1.1`。按该 tag 检出得到的是开发线代码：包名 `agent-gateway`、版本 `0.0.1`、依赖为 git 提交钉、WorkSwarm 基线 0.2.8。需要 0.1.1 的发布源码时请使用 `release/0.1.1` 分支。tag `V0.1.0` 则与 `release/0.1.0` 顶端一致。
- **`openjiuwen-runtime-foundation` 的安装方式有变化。** 0.1.0 把它列为必装依赖；0.1.1 起它属于 `enterprise` extra，需要 `pip install openjiuwen-agent-gateway[enterprise]` 才会安装。不带 extra 安装 0.1.1 时，启动会打印一条 `openjiuwen runtime logging bootstrap failed` 告警。
- **开发线的 git 提交钉不能按包内版本号与已发布版本比较。** 例如 develop 依赖的 agent-runtime `70548ece` 包内版本是 0.1.0，而 PyPI 上同名包已到 0.1.2b3；判断内容新旧要看提交。
- **Python 版本上限不一致。** Agent-Gateway 声明 `>=3.11,<3.15`，而 `openjiuwen` 0.1.21 和 0.1.22 声明 `>=3.11,<3.14`，Python 3.14 环境无法安装这两个内核版本。
- **Agent-Gateway 没有独立的运行时版本号。** `agent_gateway/common/version.py` 的 `__version__` 取自 `_build_config.py` 里的 WorkSwarm 基线，即第 1 节表中的"WorkSwarm 基线"一列；该文件由 jiuwenswarm 的 `scripts/build_config.py --sync` 生成，版本标签和更新检查都从这里取名目。已安装的 Agent-Gateway 版本以发行包元数据为准：`python -c "from importlib.metadata import version; print(version('openjiuwen-agent-gateway'))"`。

## 6. 版本时间线

| 时间 | 事件 |
|---|---|
| 2026-11-05 | `release/0.1.0` 从 develop `ab7349af2` 切出 |
| 2026-11-20 | !279 在 `release/0.1.0` 上写入版本号 0.1.0，并改用 PyPI 版本号钉 |
| 2026-11-20 21:33 | 0.1.0 上传 PyPI |
| 2026-11-20 22:22 | GitCode Release `agent-gateway-V0.1.0`，tag `V0.1.0` |
| 2026-11-24 | `release/0.1.1` 从 develop `f7bd195d4` 切出 |
| 2026-12-04 | !574 在 `release/0.1.1` 上写入版本号 0.1.1，并改用 PyPI 版本号钉 |
| 2026-12-04 22:09 | 0.1.1 上传 PyPI |
| 2026-12-04 22:13 | GitCode Release `V0.1.1`，tag `V0.1.1`（指向 develop `26ccce6ed`） |
