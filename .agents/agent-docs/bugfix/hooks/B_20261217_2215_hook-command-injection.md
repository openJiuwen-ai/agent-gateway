---
id: B_20261217_2215_hook-command-injection
title: Hook command 配置命令注入修复记录
type: B
author: zhangzj
author_email: zhangzhijun9@huawei.com
modules:
  - hooks
files:
  - agent_gateway/hooks/executor.py
designs: []
design_note: 明确的安全缺陷修复，无独立设计文档。
---

# Hook command 配置命令注入修复记录

## 现象与影响

`agent_gateway/hooks/executor.py` 的 `_run_command_hook` 将配置中的 `command` 字符串直接交给
`asyncio.create_subprocess_exec(shell, "-c", command, ...)`。任何能影响 hooks 配置的一方都可以注入
shell 元字符并在 gateway 进程身份下执行任意命令。

## 关联设计与当前契约

无独立设计文档；以当前 hook 配置契约（command/type/timeout/shell）与源码为依据。

## 根因与修复决策

根因是把不可信字符串交给 shell 解析。修复选择：默认只接受 argv 列表，字符串形式仅在显式设置
`HOOKS_ALLOW_SHELL=1` 时兼容。拒绝 `RestrictedPython`/正则过滤方案，因为 hook 命令形态多样，
正则无法可靠覆盖；argv 列表不经过 shell 解释，避免配置字符串中的 shell 元字符被展开。

威胁边界：argv 列表本身仍可指定任意可执行文件（例如 `["bash", "-c", "..."]`），
因此 hook 配置来源必须可信，本修复不等价于“禁止任意命令执行”；可由运营方设置
`HOOKS_ALLOWED_EXECUTABLES`（逗号分隔可执行文件名）进一步收缩默认可执行文件集合。
被拒绝的 command 会记录 warning，并由 `GatewayHookHandler` 聚合记录非 SUCCESS 结果，
避免升级后旧字符串配置静默失效。

## 回归证据与适用范围

- 候选版本：分支 `fix/hook-command-injection`（基于 `origin/develop`）。
- 验证：`python -m py_compile agent_gateway/hooks/executor.py agent_gateway/hooks/handler.py` 通过。
- 单测：`tests/unit_tests/gateway/test_hook_command_lifecycle.py` 覆盖 argv 执行、默认拒绝字符串、
  `HOOKS_ALLOW_SHELL=1` 兼容、非法类型与 `HOOKS_ALLOWED_EXECUTABLES` 过滤（本地缺 e2a 依赖未执行，由 CI UT 验证）。
- 未验证：真实 gateway 进程内的端到端 hook 执行；重验条件为配置 argv 列表与字符串两种形态分别触发。

## 防错模式与资料同步

模式：凡是把外部配置交给 shell 执行的位置，默认禁用 shell 字符串，仅允许 argv 列表，
并在需要兼容时通过显式环境变量开启。本次未修改 AGENTS/spec。

## 遗留与后续

其他同类动态执行入口（如 agent-solution 的 `fn_source`）分别跟踪；本修复不覆盖它们。
