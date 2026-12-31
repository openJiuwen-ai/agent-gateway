---
id: B_20261230_1939_workspace-link-fixtures
title: Windows 缺少链接特权时工作区路由测试在准备阶段失败
type: B
author: mingo007
modules: [tests/unit_tests/extensions]
files: [tests/unit_tests/extensions/_workspace_links.py, tests/unit_tests/extensions/test_adx_router.py, tests/unit_tests/extensions/test_agentos_router.py]
designs: [D-20261230-1936-workspace-link-fixtures]
author_email: maoqiming1@huawei.com
---

# Windows 缺少链接特权时工作区路由测试在准备阶段失败

2026-12-30，`2616fd3d5` 上三项 ADX 和两项 AgentOS 测试因 `Path.symlink_to` 抛出
`WinError 1314`，没有进入待测的 `send_request` 或 `resolve_agent_workspace`。

## 定位与决策

直接将带 `../absent/../` 的目标交给 Windows 目录联接，补齐 `absent` 后仍不可达；
仅凭 `exists()` 为假可能让用例误过。Windows 上先核对真实目录身份，再改名目标父目录制造断链。
`link/..` 在 Windows 上先折叠父段，POSIX 则先跟随链接，因此分别在实际父路径下准备 `users`。
联接无法从目录变为文件链接，Windows 通过重定向的父目录观察子项从缺失到普通文件。

不跳过用例或模拟路径判定。挂载、错误和禁止创建的原断言继续执行。
验证结果见[实施记录](../../features/F_20261230_1939_workspace-link-fixtures.md)。

## 2026-12-30：默认临时目录复查

`e9b35fe2a` 在工作盘临时目录通过，但换回本机 Windows 默认临时目录后，`relative_root=True`
在 `_config` 经已验证的 `users` 联接创建 `alice` 时报 `WinError 183`。此时尚未调用路由。
夹具现在只对准备用户目录和配置文件的路径执行 `resolve(strict=True)`；传给 `load_router_config`
的仍是原始 `users`。若直接把真实目录传给路由，就无法检验公开挂载路径是否被替换。
