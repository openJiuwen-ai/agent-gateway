# 构建发布包与上传 PyPI

## 1. 构建发布包

可以在 MR 合入前构建，合入后再核对内容是否一致（见第 4 节）。

构建步骤与仓库的 `scripts/build.sh` 相同：清理旧产物，然后 `uv build`。不直接运行那个脚本，是因为它开头会执行一次不带扩展的 `uv sync`，会把已经验证过的环境改掉。

```bash
rm -rf build dist ./*.egg-info
uv build
```

产物在 `dist/` 下，一个 wheel 和一个 sdist。构建完成后 `git status` 应该是干净的。

## 2. 校验发布包

```bash
bash <skill 目录>/scripts/release_checks.sh artifact dist/openjiuwen_agent_gateway-<版本>-py3-none-any.whl
uvx twine check dist/openjiuwen_agent_gateway-<版本>-py3-none-any.whl
```

检查脚本会输出包名、版本、Python 版本范围、依赖的版本、带地址的依赖数量和 sha256。逐项核对：包名是 `openjiuwen-agent-gateway`，版本和依赖版本与 `pyproject.toml` 一致，带地址的依赖数量是 0。`twine check` 的结果应该是 `PASSED`。

再确认 wheel 里的代码与源码一致：

```bash
tmp=$(mktemp -d)
mkdir "$tmp/x"
unzip -q dist/openjiuwen_agent_gateway-<版本>-py3-none-any.whl -d "$tmp/x"
diff -r -x __pycache__ -x '*.pyc' "$tmp/x/agent_gateway" agent_gateway
rm -rf "$tmp"
```

正常的差异只有源码里本来就不打包的两项：`extensions/runtime_management_extension/pyproject.toml` 和 `extensions_v2/docs`。

## 3. 干净环境安装

在新建的虚拟环境里只安装这个 wheel，依赖从 pypi.org 获取，然后运行命令行入口：

```bash
tmp=$(mktemp -d)
mkdir -p "$tmp/home" "$tmp/data" "$tmp/cwd"
uv venv "$tmp/venv" --python 3.11
uv pip install --python "$tmp/venv/bin/python" --index-url https://pypi.org/simple \
    dist/openjiuwen_agent_gateway-<版本>-py3-none-any.whl
cd "$tmp/cwd"
HOME="$tmp/home" JIUWENSWARM_DATA_DIR="$tmp/data" "$tmp/venv/bin/agent-gateway" --help
cd - && rm -rf "$tmp"
```

退出码是 0 并打印出帮助信息即为通过。`HOME`、`JIUWENSWARM_DATA_DIR` 和切换目录这三件事都不能省，原因见主文件的“容易出错的地方”。

只安装 wheel 而不带 `enterprise` 扩展时，启动会多打印一行 `openjiuwen runtime logging bootstrap failed: No module named 'openjiuwen_runtime'`。这是因为日志模块所在的 `openjiuwen-runtime-foundation` 只在扩展里提供，网关对这种情况只告警、不报错，不算故障。

## 4. MR 合入后核对内容

```bash
git fetch upstream release/0.1.x
git diff --quiet <构建时的提交> upstream/release/0.1.x && echo "内容一致"
```

内容一致时，已经构建的包可以直接上传。不一致说明合入之后 release 分支又进了别的改动，回到第 1 节重新构建。

## 5. 上传前必须取得的确认

把下面每一项列给用户，取得明确的答复（例如“上传”）之后才执行。上传后不能覆盖，删除后也不能再用同一个文件名上传。

- 要上传的文件名、大小和 sha256。
- 只上传 wheel，还是连同 sdist 一起上传。
- 包的源码对应的提交，以及它与 release 分支顶端的内容一致。
- 元数据：包名、版本、Python 版本范围、依赖版本。
- 目标 PyPI 项目是 `openjiuwen-agent-gateway`，以及它上面已经有的版本。
- token 对 `openjiuwen-agent-gateway` 有上传权限。这个项目在 PyPI 上只有一个维护者账号 `openjiuwen`。
- 需要用户知道的口径问题，例如内核的 Python 版本上限低于网关声明的范围、WorkSwarm 基线版本。

token 不要出现在回复、日志或仓库文件里。建议用户把 token 存成只有本人可读的文件（权限 600）再告知路径。如果用户把 token 直接贴在对话里，用完后提醒吊销。

把 token 文件路径设成 `TOKEN_FILE`，再做一个零副作用校验：请求不带文件，服务端只会返回认证或元数据错误，不会创建任何内容。

```bash
probe=$(mktemp)
curl -s -o "$probe" -w 'HTTP %{http_code}\n' \
  -u "__token__:$(tr -d '\r\n' < "$TOKEN_FILE")" \
  -F ':action=file_upload' https://upload.pypi.org/legacy/
rm -f "$probe"
```

- `403 Invalid or non-existent authentication information`：token 无效、已撤销，或不属于 pypi.org。test.pypi 的 token 在这里一定是这个结果，不代表 token 本身有问题。
- `400 ... is an invalid value for Name`：认证已通过，请求已进入元数据校验。

首次发布时项目还不存在，无法创建项目级 token，scope 只能是 `Entire account`。这个 token 能写账号下所有项目，上传完成后建议立即在账号设置里吊销它，之后改用只授权 `openjiuwen-agent-gateway` 的项目级 token。

## 6. 上传

执行前自动核对三件事，任何一件不满足就停下来告诉用户：

```bash
shasum -a 256 dist/openjiuwen_agent_gateway-<版本>-py3-none-any.whl     # 与确认时的一致
bash <skill 目录>/scripts/release_checks.sh pypi <版本>                  # PyPI 上还没有这个版本
git fetch upstream release/0.1.x && git diff --quiet <构建提交> upstream/release/0.1.x  # 分支内容没变
```

然后只上传确认过的文件：

```bash
UV_PUBLISH_TOKEN="$(tr -d '\r\n' < "$TOKEN_FILE")" \
  uv publish dist/openjiuwen_agent_gateway-<版本>-py3-none-any.whl
```

token 从文件读入，不要写成命令字面量：字面量会留在 shell 历史和进程参数里。

一定要写出文件名。不带文件参数时 `uv publish` 会上传 `dist/` 下的全部文件。用户名不用另外提供，使用 token 时 `uv publish` 会自动填成 `__token__`。

不要用 curl 手工上传：legacy 端点要求至少一个摘要字段（`md5_digest` 或 `sha256_digest`），缺了会返回 `400 Include at least one message digest`。`uv publish` 和 `twine` 都会自动补齐。

## 7. 上传后核对

```bash
bash <skill 目录>/scripts/release_checks.sh pypi <版本>
```

PyPI 的索引通常在十几秒内更新，查不到时隔几秒重查。确认该版本已经存在，并且 PyPI 上记录的 sha256 与本地文件一致。

从 PyPI 安装的验证是可选的，做法与第 3 节相同，把 wheel 路径换成 `openjiuwen-agent-gateway==<版本>`。如果这一步没有做，汇报时要说明上传后的安装验证没有执行。
