---
id: F_20261230_2002_shared-profile-fixtures
title: 共享 profile 测试先准备卷再验证挂载
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/common]
files: [tests/unit_tests/gateway/test_enterprise_migration.py]
designs: []
design_note: 单文件测试夹具修复，沿用现有业务目录共享和日志本地隔离行为。
---

# 共享 profile 的测试准备与隔离验证

## 实施决定

2026-12-30，Refs #121。针对[目录联接故障](../bugfix/common/B_20261230_2002_shared-profile-fixtures.md)，
将目录准备交给父进程的夹具，不让子进程依赖经联接建目录的能力。
这是测试环境的独立修复，不替代[网关日志](F_20261221_2102_gateway-logging-rework.md)的路径约定。

- 先写入 checkpoint，再挂载共享 `profile`。加载环境后读回数据，核对共享目录身份及不同版本的旧路径修复行为。
- 两个子进程仍经各自的 `get_agent_workspace_dir()` 写入业务文件。父进程核对两处挂载与同一目标的身份、
  两份文件内容、每个节点的用量及日志隔离。不模拟挂载或子进程，以免无法发现错误路径和跨节点写入。
- 两个双进程场景按实测耗时标记 `integration` 和 `slow`，未修改默认收集和执行范围。

## 回归

基线 `2616fd3d5` 加本次测试差异，Windows 默认临时目录，执行 `python -m pytest --no-cov -q -o log_cli=false --durations=3`
并指定 `tests/unit_tests/gateway/` 下文件：

| 环境 | 文件 | 结果 |
| --- | --- | --- |
| Python 3.14.0 | `test_enterprise_migration.py` | 22 通过 |
| Python 3.11.18 | 同上及 `test_log_location.py`、`test_logging_directory.py` | 54 通过，1 项已有符号链接权限跳过 |

两版均执行原失败的三项，未新增跳过。未在本地验证 POSIX 或真实集群；
挂载方式、日志路径或迁移策略变化时重验本组用例。
