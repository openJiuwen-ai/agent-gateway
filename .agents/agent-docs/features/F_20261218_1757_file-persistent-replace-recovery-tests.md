---
id: F_20261218_1757_file-persistent-replace-recovery-tests
title: 补充文件存储替换失败后的数据保留与重试测试
type: F
author: haidiniao
author_email: haidiniao@126.com
modules:
  - agent_gateway/storage/backends
files:
  - tests/unit_tests/gateway/test_file_persistent_atomic_write.py
designs: []
design_note: 仅补充测试，沿用现有 FilePersistentBackend 公开接口，无实现改动。
---

# 补充文件存储替换失败后的数据保留与重试测试

2026-12-18，Refs #380。文件后端更新时先写临时文件，再替换目标文件。已有测试覆盖
序列化与替换阶段失败后保留上一条记录，但未验证跨多种布局的替换失败恢复与后续重试。

## 决策

在 `FilePersistentBackend` 公开 `update` 接口上注入 `Path.replace` 失败，比较目标文件
字节、通过 `get` 确认原记录可读、确认无 `.tmp` 残留且 `on_write` 未触发；恢复替换后
用新的后端实例读取并重试更新成功。

参数化四种布局：JSON 列表、JSON 映射、带 `json_document_key` 的 JSON 文档与 YAML 映射。
不模拟进程崩溃或锁超时，只验证替换失败时的事务边界与临时文件回收。

## 验证

- Windows / Python 3.13.14，项目 `.venv`（pytest 9.2.0），在分支
  `chore/380-file-persistent-recovery` 执行
  `python -m pytest tests/unit_tests/gateway/test_file_persistent_atomic_write.py --no-cov -q`，
  8 项通过（含既有 4 项与新增 4 项布局用例）。
- 覆盖错误传播、临时文件回收、原始记录保留及恢复后的更新重试。未连接真实磁盘故障场景。
