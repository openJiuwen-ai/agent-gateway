---
id: B_20261218_1735_non-finite-channel-revision
title: 渠道记录含非有限浮点 revision 时读取失败
type: B
author: haidiniao
author_email: haidiniao@126.com
modules:
  - storage
  - config/channel
files:
  - agent_gateway/storage/revision.py
  - tests/unit_tests/storage/test_revision_of.py
designs: []
design_note: 仅补齐异常捕获范围，沿用 revision_of 对无法转换的 revision 返回 None 的既有契约。
---

# 渠道记录含非有限浮点 revision 时读取失败

## 现象与影响

[agent-gateway #387](https://gitcode.com/openJiuwen/agent-gateway/issues/387)：渠道配置记录里的 `revision` 若为 `1e400` 这类非有限浮点（JSON 解析后得到 `inf`），`revision_of` 调用 `int(raw)` 抛出 `OverflowError`，异常未被捕获，导致渠道配置读取整体失败。

## 根因与修复决策

`agent_gateway/storage/revision.py` 的 `revision_of` 只捕获 `(TypeError, ValueError)`，而 `int(float("inf"))` 抛出的是 `OverflowError`。修复方式是在原有 `except` 中补上 `OverflowError`，使其与其他无法转换的 revision 一样返回 `None`，不改动其他字段的读取逻辑。

## 回归证据与适用范围

- 分支 `fix/387-float-revision`，基于 `origin/develop` `4c7a1b0`。
- 新增 `tests/unit_tests/storage/test_revision_of.py`，覆盖 `1e400` / `-1e400` 两种 revision 下 `revision_of` 返回 `None`，以及 `DbRowChannelCodec.from_record` 仍能读出渠道其余字段。
