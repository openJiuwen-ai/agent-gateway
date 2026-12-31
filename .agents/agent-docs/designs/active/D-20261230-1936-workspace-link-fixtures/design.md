---
id: D-20261230-1936-workspace-link-fixtures
title: 托管工作区目录链接测试设计方案
slug: workspace-link-fixtures
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: tooling
modules: [tests/unit_tests/extensions]
scope: 仅调整 ADX 与 AgentOS 工作区路径测试的文件系统准备
type: D
files: []
---

# 托管工作区目录链接测试设计方案

## 背景与约束

Windows 无创建符号链接特权时，五个工作区用例在进入路由或解析函数前抛出 1314。
需要在临时目录中真实重定向路径，分别验证公开挂载路径和无效目标的拒绝结果。
沿用[托管客户端规约](../../../specs/southbound/S_02_adx-managed-client.md)，不修改生产代码、
权限、全局夹具、路径解析策略或 CI 收集范围。Windows 临时目录须支持目录联接。

## 关键决策与替代方案

方案 A 在 `tests/unit_tests/extensions` 内共享 `link_workspace_directory(link: Path, target: Path) -> None`。
它只处理已存在的绝对目录目标，先创建符号链接，仅在 Windows 缺少创建特权时改用
`_winapi.CreateJunction`。其他错误直接上抛。成功后以 `samefile` 验证重定向。

```mermaid
flowchart LR
    T[临时目录] --> S{创建目录符号链接}
    S -->|成功| C[核对目标身份]
    S -->|Windows 1314| J[创建目录联接] --> C
    S -->|其他异常| E[测试失败]
    C --> V[构造场景并调用真实路由或解析函数]
```

不按平台跳过测试，也不模拟 `Path.exists`。目录联接不能等价表示带缺失中间段的相对符号链接，
或在目录和文件之间切换类型，因此不能将所有 `symlink_to` 参数原样转给联接接口。

## 详细设计与通过条件

| 场景 | 目录与操作 | 观察点 |
| --- | --- | --- |
| V1 工作区亲和性 | `test_adx_router.py` 分别重定向用户目录或相对配置的工作区根 | `send_request` 成功，挂载源和用户环境变量保留公开路径，容器目标不变 |
| V2 目标不可达 | POSIX 保留穿过缺失目录再回退的相对链接；Windows 先验证真实重定向，再改名目标目录 | 公开路径不存在、请求报工作区不存在、无创建调用 |
| V3 父路径遍历 | `test_agentos_router.py` 使用 `link/../users`，按平台将公开的 `users` 链接放在其父目录下 | `resolve_agent_workspace` 解析父段但保留末段公开路径 |
| V4 无效类型 | POSIX 保留指向缺失目标再创建普通文件的链接；Windows 重定向父目录并在其下创建同名文件 | 先报不存在，再报非目录 |

所有目标均位于单例 `tmp_path` 内，由 pytest 管理。复跑两个测试文件和非权限错误对照，
核对 Windows 两个解释器及 Linux CI。不同系统对父段的处理不同，Windows 结果不能替代 POSIX 链接验证。
不涉及部署、数据或 API 迁移；实施及故障证据交由开发记录维护。

## 确认与交接

2026-12-30：依据用户对后续方案 A、设计、开发和交付的预授权进入开发，无独立人工评审。
按 V1 至 V4 交接，无待决项。
