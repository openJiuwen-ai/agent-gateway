---
id: B_20261230_2002_shared-profile-fixtures
title: Windows 默认临时目录中经共享 profile 联接建目录失败
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/common]
files: [tests/unit_tests/gateway/test_enterprise_migration.py]
designs: []
design_note: 只调整共享目录测试数据的准备顺序，不改变迁移、兼容链接或日志契约。
---

# Windows 共享 profile 测试在准备数据时失败

## 现象与根因

2026-12-30，基线 `2616fd3d5`，在本机 Windows 默认临时目录执行
`pytest tests/unit_tests/gateway/test_enterprise_migration.py -k "shared_profile or missing_links" --no-cov`。
Python 3.11.18 和 3.14.0 均为 2 通过、3 失败。共享目录的个人版旧路径修复场景及两个版本的双进程场景
都在夹具通过 `profile` 联接创建 `.checkpoint` 或 `workspace` 时抛出 `WinError 183`。

独立复现中，联接和目标 `samefile` 为真，直接经联接创建缺失目录报错而目标仍为空。
先在目标准备目录，再经联接写文件可从目标读回。在工作盘临时目录两种顺序均可用；
没有证据表明所有 Windows 主机都会失败，也未将其归因于特定 Python 版本。

## 修复与边界

挂载前准备共享数据，测试仍经原有路径读写和检查真实文件。不能仅换 `--basetemp`，
否则默认命令仍失败；也不捕获 `FileExistsError` 继续执行或跳过共享场景。
这不证明部署环境一定能通过联接创建新目录。回归入口和结果见
[实施记录](../../features/F_20261230_2002_shared-profile-fixtures.md)。
