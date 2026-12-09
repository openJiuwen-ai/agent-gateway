# 准备发布分支

在 `release/<版本线>` 分支上把版本号和依赖改成可发布的状态。develop 分支始终保持包名 `agent-gateway`、版本 `0.0.1`、git 依赖，发版需要的改动只出现在 release 分支上。

先例：0.1.0 是 !279（依赖切换）加 !268（WorkSwarm 基线）；0.1.1 是 !574（两个提交：依赖与版本号、WorkSwarm 基线）。

## 1. 取基线

```bash
git fetch upstream release/0.1.x
git worktree add -b chore/rel01x-pypi-pins ../agent-gateway-wt-rel01x upstream/release/0.1.x
git -C ../agent-gateway-wt-rel01x branch --unset-upstream
```

从远程跟踪分支建出的新分支会自动跟踪 upstream。工作区的约定是分支只推个人 fork，取消跟踪是为了避免一次不带参数的 `git push` 推到 upstream。

## 2. 改 pyproject.toml

以 release 分支上的实际内容为准，目标是三个依赖只剩 PyPI 版本号，没有任何 git 地址。各版本线的写法略有差别，下表是 0.1.1 时的对照：

| 位置 | 原来的内容 | 改成 |
|---|---|---|
| `[project]` 的 `name` | `agent-gateway` | `openjiuwen-agent-gateway` |
| `[project]` 的 `version` | `0.0.1` | 目标版本 |
| `dependencies` | `openjiuwen>=…`，提交由 `[tool.uv.sources]` 固定 | `openjiuwen==<内核版本>` |
| `dependencies` | `openjiuwen-e2a @ git+…#subdirectory=e2a-python-sdk` | `openjiuwen-e2a==<协议包版本>` |
| `enterprise`、`test` 两个扩展 | `openjiuwen-runtime-foundation==…`，各一处 | `openjiuwen-runtime-foundation==<运行时版本>` |
| `[tool.uv.sources]` | 含 `openjiuwen-e2a`、`openjiuwen` 的 git 源 | 整段删除 |

包名必须是 `openjiuwen-agent-gateway`：PyPI 上已有 `agentgateway`（1.1.9），而 Warehouse 会把名字去掉 `-`、`_`、`.` 后比较，`agent-gateway` 会被判定为同名，上传直接返回 `400 ... too similar to an existing project`，并不会新建项目。网关的命令行入口（`agent-gateway`）和导入名（`agent_gateway`）不随包名变化，不用改。

运行时依赖如果只有在 PyPI 上的预发布版本（例如 `0.1.2b1`），必须写精确的 `==`。pip 和 uv 默认跳过预发布版本，写成裸依赖或 `>=` 会落到旧的稳定版：`openjiuwen-runtime-foundation` 0.1.1 缺少 `foundation.audit`、`security.link_mtls_config`、`db.utils`，会让 60 多个模块导入失败。

依赖上方的注释原来解释的是“由母仓用 git 地址固定提交”，改完之后换成一句话说明走 PyPI 发行版本。例如：

```toml
dependencies = [
    # 协议层与 Agent 内核走 PyPI 发行版本（PyPI 拒收 direct URL 依赖）
    "openjiuwen==0.1.22",
    "openjiuwen-e2a==0.3.1",
```

## 3. 重新生成锁文件

```bash
uv lock
uv lock --check
```

`uv lock` 会按 `requires-python` 为每个 Python 版本分组求解。内核的 Python 上限通常比网关窄（例如 `openjiuwen` 0.1.21 是 `<3.14`，而网关声明 `<3.15`），某个分组无解时 lock 会直接失败并提示找不到对应版本。遇到这种情况先把 `requires-python` 收到依赖的交集内，或与用户确认这一口径，不要靠放宽上界绕过。

release 分支的 `uv.lock` 使用的索引是 pypi.org，直接生成即可，不需要指定索引。develop 工作区的锁文件用的是华为云镜像，不要把那边改索引的经验带过来。

生成后确认三件事：

```bash
git diff --stat uv.lock                # 只有根包和改动的几个包变化
grep -c 'git = "' uv.lock              # 0
grep -c 'git+' uv.lock                 # 0
grep -o 'registry = "[^"]*"' uv.lock | sort | uniq -c    # 只有 https://pypi.org/simple
```

如果 PyPI 上还没有某个依赖版本（例如内核还没发布），`uv lock` 会失败。这时停下来告诉用户缺哪个版本，不要用本地 wheel 或 git 地址代替。

## 4. WorkSwarm 基线

`agent_gateway/common/_build_config.py` 里有 5 个字段带版本号，要一起改：

```text
VERSION             '0.2.10'
APP_FULL_NAME       'WorkSwarm 0.2.10'
DMG_FILENAME        'WorkSwarm-0.2.10-macos.dmg'
SETUP_BASE_NAME     'WorkSwarm-0.2.10-windows'
SETUP_FILENAME      'WorkSwarm-0.2.10-windows.exe'
```

文件头写着“由脚本生成，不要手工修改”，但网关仓库里没有这个生成脚本，先例（!268）也是直接改这个文件。基线版本由用户给出。

## 5. 提交与 MR

分两个提交，并带上签名。署名和 sign-off 一律用本机 git 配置，不要写死他人姓名；
Trae 等工具会注入 `GIT_COMMITTER_*`，显式覆盖可以避免把提交者写成工具账号：

```bash
git add pyproject.toml uv.lock
GIT_AUTHOR_NAME="$(git config user.name)" GIT_AUTHOR_EMAIL="$(git config user.email)" \
GIT_COMMITTER_NAME="$(git config user.name)" GIT_COMMITTER_EMAIL="$(git config user.email)" \
git commit -s -m "chore(gateway): v0.1.x 发布准备，切换 git 依赖为 PyPI 发行版本"
git add agent_gateway/common/_build_config.py
GIT_AUTHOR_NAME="$(git config user.name)" GIT_AUTHOR_EMAIL="$(git config user.email)" \
GIT_COMMITTER_NAME="$(git config user.name)" GIT_COMMITTER_EMAIL="$(git config user.email)" \
git commit -s -m "[0.1.x] chore(gateway): bump WorkSwarm baseline to <基线版本>"
git push -u origin chore/rel01x-pypi-pins
```

第一个提交的正文列出改了哪些依赖、各改成什么版本，以及锁文件只有哪些包变化。

MR 的目标分支是 release 分支，不是 develop。正文按仓库的 `.gitcode/PULL_REQUEST_TEMPLATE.md` 填写，类型用 `/kind task`。正文里不要出现 `#数字`，平台会把它变成关联的 issue；引用其他 MR 用 `!编号`。

正文示例（0.1.1 时使用的结构）：

```markdown
**What type of PR is this?**

/kind task

**What does this PR do / why do we need it**:

为 v0.1.x 发布做准备，做法与上一版发布时一致。

1. 包名由 `agent-gateway` 改为 `openjiuwen-agent-gateway`，版本由 `0.0.1` 改为 `0.1.x`。
2. git 依赖切换为 PyPI 发行版本：`openjiuwen==…`、`openjiuwen-e2a==…`、`openjiuwen-runtime-foundation==…`。
3. 删除 `[tool.uv.sources]`，重新生成 `uv.lock`：只有根包和上述包变化，不再包含 git 依赖。
4. WorkSwarm 基线由 … 提到 …（单独一个提交，便于按需调整）。

**Which issue(s) this PR fixes**:

无关联 issue（发布准备）。

**Code review checklist**:

+ - [x] whether to verify the function's return value：不涉及，本次没有代码逻辑改动。
+ - [x] Whether to comply with SOLID principle / Demeter's law：不涉及。
+ - [x] Whether there is UT test case && the test case is a valid：没有新增代码，因此没有新增用例；全量 UT 结果见下方。
+ - [x] Whether the API change is involved：否。
+ - [x] Whether official document modification is involved：否。

验证结果（Python 3.11）：

- `uv lock --check` 通过；安装后得到的依赖版本。
- 全量 UT：通过、跳过、失败的数量，失败用例与基线对照的结论。
- ST：通过数量。

需要知悉：

- 已知的口径问题，例如内核的 Python 版本上限低于网关声明的范围。
```
