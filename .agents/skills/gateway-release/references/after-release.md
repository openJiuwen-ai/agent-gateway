# 发版后收尾

## 1. 核对 tag 与 Release

先例是 tag `V<版本>`，V0.1.0 在 `release/0.1.0` 的顶端。tag 由维护者在 GitCode 上创建 Release 时生成，需要相应权限时把核对结果交给用户去操作。

tag 必须指向 release 分支的顶端。V0.1.1 的 tag 被建在了 develop 的顶端，按它检出得到的是开发线代码，不是发布的代码。

```bash
git fetch upstream --tags
git rev-parse --short V0.1.x upstream/release/0.1.x
```

两个结果不一致时，把 tag 实际指向的提交和分支告诉用户，由维护者决定是否移动 tag。

## 2. 同一分支上的其他依赖 MR

发版 MR 合入后，release 分支的 `pyproject.toml` 和 `uv.lock` 已经改变。上游如果还有针对同一个 release 分支的依赖 MR（例如只改某个依赖版本的 MR），通常会与它在 `uv.lock` 上冲突，而且改动内容已经包含在发版 MR 里。

判断之前先取最新的目标分支，本地的记录可能停在合入之前：

```bash
git fetch upstream release/0.1.x <MR 的头提交>
trial=$(mktemp -d)
git worktree add --detach "$trial" upstream/release/0.1.x
git -C "$trial" merge --no-commit --no-ff <MR 的头提交>
git -C "$trial" diff --name-only --diff-filter=U    # 有冲突的文件
git -C "$trial" merge --abort
git -C <主工作区> worktree remove --force "$trial"
```

试合并的退出码不是 0 就是有冲突。平台 MR 详情里的 `base.sha` 是平台当时看到的目标分支顶端，可以用它判断本地的记录是否过期。

确认冲突后告诉用户：该 MR 与已合入的改动在哪些文件上冲突，它的改动是否已经被包含，因此可以直接关闭。

## 3. 下游 swarm 的版本钉

WorkSwarm 的 release 分支（`releases/<版本>`）要改为依赖 PyPI 上的新版本：`openjiuwen-agent-gateway==<版本>` 和 `openjiuwen-e2a==<版本>`。这部分改动在 swarm 仓库里进行，范围比网关这边大，动手前要先和用户对齐：

- `pyproject.toml` 里的依赖名和 `[tool.uv.sources]` 的键都要是 `openjiuwen-agent-gateway`。pin 的 commit 必须是包含新发行名的提交，否则 `uv lock` 会报 `Package metadata name 'agent-gateway' does not match given name 'openjiuwen-agent-gateway'`。改名提交合入上游之前，本地先用 `uv pip install -e <gateway 仓库>` 验证。
- 网关包的元数据对内核版本有精确要求。例如 0.1.1 要求 `openjiuwen==0.1.22`。swarm 如果仍然把内核钉在版本号不同的 git 提交上，用 pip 安装 swarm 的包时会冲突，因为 pip 没有覆盖机制。通常需要把内核也改成对应的 PyPI 版本，这超出了“只改网关和协议包”的范围，要先确认。
- swarm 的 release 分支有发布门禁脚本 `scripts/release_dependencies.py` 及其单元测试。还有若干按发行名查找网关的地方：PyInstaller 配置、适配包校验脚本、单元测试，以及 OpenShift 镜像的 Dockerfile。发行名变化后这些都要一起处理。
- 先例是 swarm `releases/0.2.9` 上的提交 0216a09017。

## 4. 版本对应文档与 release note

仓库根目录的 `version.md` 和 `version_EN.md` 记录每个版本对应的内核、协议包、运行时版本和 WorkSwarm 版本。发版后补上新的版本，取数时按 upstream 引用、PyPI 和 GitCode 的 tag 与 Release 接口核对，不要沿用上一版的数据。

## 5. 项目页描述不可直接修改

PyPI 项目页的 README 来自上传文件 `METADATA` 里的 `long_description`，上传后随 release 固化：网页没有编辑入口，同名同版本文件不能覆盖，删除 release 后文件名仍被永久占用。发现描述有误只能发新版本，纯文档修正用 post 版本（如 `0.1.0.post1`），项目页会随最新版本更新。
