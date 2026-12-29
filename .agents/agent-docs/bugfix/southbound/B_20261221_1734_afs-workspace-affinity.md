---
id: B_20261221_1734_afs-workspace-affinity
title: AFS 工作区软链接解析后 ADX 跳过归属查询
type: B
author: linkuan
author_email: linkuan2@huawei.com
modules:
  - agent_gateway/southbound/orchestration
files:
  - agent_gateway/southbound/orchestration/managed/router.py
  - tests/unit_tests/extensions/test_adx_router.py
  - tests/unit_tests/extensions/test_agentos_router.py
designs: []
design_note: 按 Issue 464 恢复 ADX 已有的工作区路径约定。
---

# AFS 工作区软链接解析后 ADX 跳过归属查询

## 现象与根因

[Issue #464](https://gitcode.com/openJiuwen/agent-gateway/issues/464) 中，AFS 将公共目录 `/home/agentos/users/alice` 链接到 `/run/afs/imports/node-a/users/alice`。Gateway 将解析后的路径传给 ADX，超出了 ADX 配置的工作区根目录。即使文件可访问，ADX 也会跳过用户归属查询，调度时缺少对数据所在节点的偏好。

## 修复与验证

`resolve_agent_workspace()` 将相对根目录转为绝对路径，保留公共目录的软链接。ADX 不接受含 `..` 的挂载源，因此只对截至最后一个 `..` 的路径前缀做严格解析。各执行节点需要能解析同一公共路径。

Gateway 直接校验将要发送的公共路径。对 `alice -> ../absent/../imports/alice` 这样的链接，若 `absent` 不存在，非严格解析可能返回一个存在的目录，但系统无法通过原链接访问该目录。此时 Gateway 在调用 ADX 创建接口前拒绝请求。

在 `develop` 基线 `d61dba57` 上，`test_adx_create_preserves_workspace_symlink_for_affinity` 使用真实软链接和模拟的 ADX HTTP 接口检查创建请求。修复前 `host_path` 指向内部目录，修复后挂载源与 `JIUWENSWARM_USER_DIRECTORY` 都保留公共路径。失效链接和指向普通文件的链接仍会被拒绝。该测试不覆盖多节点调度结果。

在 `3ecba330` 上补测相对根目录为软链接、通过 `link/../users` 访问公共目录和链接经过缺失目录三个场景，修复前均复现。修复后，两个路由测试文件共 301 个用例通过。
