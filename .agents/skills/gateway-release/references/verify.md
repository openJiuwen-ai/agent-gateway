# 发版前验证

在 MR 分支上完成，结果写进 MR 描述。原则是出现失败先用未改动的基线复现，再下结论。

## 1. 锁文件一致性

仓库的 `scripts/build.sh` 用的是不带 `--locked` 的 `uv sync`，构建时不会校验锁文件，所以这项要单独执行。用本机的 uv 和 PyPI 上最新的 uv 各跑一次，确认换一台机器构建时锁文件也不会被改动：

```bash
uv lock --check
uvx uv@latest lock --check
```

两个命令的退出码都应该是 0，并且不改动 `uv.lock`。

## 2. 依赖里没有 git 地址

```bash
bash <skill 目录>/scripts/release_checks.sh sources .
```

它按依赖声明的形态检查 `pyproject.toml`：没有 `git+` 直接地址、`.git@` / `.git#` 形态、` @ <scheme>://` 形态的依赖，也没有 `atomgit` 和 `[tool.uv.sources]`；`uv.lock` 里没有 git 来源，索引只有 pypi.org。PyPI 拒收带 git 地址的依赖，上传时会直接失败。

## 3. 按官方源同步环境

```bash
UV_DEFAULT_INDEX="https://pypi.org/simple" uv sync --group dev --extra test \
    --default-index="https://pypi.org/simple"
```

同步后 `git status` 应该是干净的，也就是锁文件没有被改动。

## 4. 全量 UT

测试会读写用户目录，执行时把 `HOME` 和 `JIUWENSWARM_DATA_DIR` 指到临时目录：

```bash
iso=$(mktemp -d)
mkdir -p "$iso/home" "$iso/data"
HOME="$iso/home" JIUWENSWARM_DATA_DIR="$iso/data" PYTHONDONTWRITEBYTECODE=1 \
    .venv/bin/python -m pytest tests -q -p no:cacheprovider --no-cov -o log_cli=false
rm -rf "$iso"
```

全量测试需要几分钟。`-p no:cacheprovider` 避免在仓库里留下缓存目录，`--no-cov` 关闭覆盖率以加快速度。

release 分支上可能有用例本来就失败。0.1.1 时有 3 个失败在 `tests/integration/gateway/test_gateway_message_trace.py`，原因是断言过期。遇到失败时这样对照：

1. 另开一个未改动的基线工作目录，按原锁文件同步环境：
   ```bash
   git worktree add --detach ../agent-gateway-wt-base upstream/release/0.1.x
   ```
2. 在基线和 MR 分支上分别只跑失败的用例所在的文件，重复两三次。
3. 两边失败的用例和报错相同，说明与这次改动无关；只在 MR 分支失败，说明是这次引入的，要先处理。

用完的基线工作目录要移除，执行移除命令时不要站在那个目录里面：

```bash
git -C <主工作区> worktree remove --force ../agent-gateway-wt-base
```

## 5. ST

```bash
iso=$(mktemp -d)
mkdir -p "$iso/home" "$iso/data"
HOME="$iso/home" JIUWENSWARM_DATA_DIR="$iso/data" PYTHONDONTWRITEBYTECODE=1 \
    .venv/bin/python -m pytest st_test/testcases_gateway --no-cov
rm -rf "$iso"
```

ST 会启动真实的网关进程，需要两三分钟。和 UT 一样必须隔离 `HOME` 与 `JIUWENSWARM_DATA_DIR`：不隔离时网关会在真实的 `~/.jiuwenswarm` 下建目录、写日志。0.1.1 时是 292 个全部通过。

## 6. 与 swarm 的依赖冲突预检

网关 wheel 用 `==` 精确 pin。swarm 若仍用 git rev 钉同一批包，两边不能共存：git 直链会让索引版本无法满足，`uv lock` 直接报无解。为确认发布版本和 swarm 合得来，在临时副本里把 swarm 的这几个依赖改成与发布元数据一致的索引版本，再解析一次。

```bash
# 1) 导出临时副本，不要改原仓库
work=$(mktemp -d)
git -C <swarm 仓库> archive <release 分支> | tar -x -C "$work"

# 2) git 依赖改成索引版本，并删掉 gateway 的 uv sources 覆盖
cd "$work" && python3 - <<'PY'
import re, pathlib
p = pathlib.Path("pyproject.toml"); s = p.read_text(encoding="utf-8")
s = re.sub(r'openjiuwen-e2a @ git\+[^"\n]+', 'openjiuwen-e2a==<协议包版本>', s)
s = re.sub(r'openjiuwen-agent-gateway @ git\+[^"\n]+', 'openjiuwen-agent-gateway==<版本>', s)
s = re.sub(r' @ git\+https://gitcode\.com/openJiuwen/agent-core\.git@[0-9a-f]{40}', '==<内核版本>', s)
s = re.sub(r'(?m)^openjiuwen[-\w]* = \{ git = .*\n', '', s)
p.write_text(s, encoding="utf-8")
PY

# 3) 先做不落盘的冲突检查
uv lock --dry-run

# 4) 需要更完整时再真实安装
uv sync
uv pip check -p .venv/bin/python
rm -rf "$work"
```

`Resolved N packages` 即无冲突；`No solution found ... openjiuwen` 说明还有未对齐的 git pin 或版本号不一致。若报错里出现 git URL，先检查预检是否漏删了 `[tool.uv.sources]` 里其他 `openjiuwen*` 条目（上面的正则已覆盖所有 `openjiuwen*` 的 git 源，但 swarm 也可能换用其他写法）。0.1.0 实测：336 个包解析通过，`uv sync` 后 `uv pip check` 输出 `All installed packages are compatible`。

## 7. 写进 MR 描述的内容

- `uv lock --check` 的结果，以及同步后安装到的依赖版本。
- 全量 UT 的通过、跳过、失败数量，失败用例与基线对照的结论。
- ST 的通过数量。
- 已知的口径问题。例如 0.1.1 时内核 `openjiuwen` 0.1.22 只支持到 Python 3.13，而网关声明的范围是到 3.14，实际在 3.14 上装不上。
