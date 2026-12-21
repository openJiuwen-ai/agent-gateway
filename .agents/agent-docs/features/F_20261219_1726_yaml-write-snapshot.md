---
id: F_20261219_1726_yaml-write-snapshot
title: 文件后端在单次写锁内复用 YAML 文档
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/storage/backends
files:
  - agent_gateway/storage/backends/file_persistent.py
  - tests/unit_tests/storage/test_yaml_write_snapshot.py
designs: []
design_note: 仅调整文件后端持锁读写的内部数据传递，不改存储协议和文件格式。
---

# 文件后端在单次写锁内复用 YAML 文档

2026-12-19，Refs #121。首次记录 `FilePersistentBackend` 的写入文档复用决策。

## 决策

个人版的多个配置段共享一份 YAML。原来一次成功写入先解析记录，再为保留其他配置段重新解析同一文件。
现在 `_FileDocument` 将记录与文件路径、布局、原始 YAML 根节点一起传给写回逻辑。
创建、更新和删除均在已有写锁内加载，沿用原子替换及成功后的通知。JSON 沿用原有编解码和严格检查。

不跨请求缓存根节点，也不复用锁外定位分区时读取的文档：另一写入者可能在取得锁前提交新配置。
该优化依赖共享配置的写入者遵守现有锁约定，不提供绕过锁的并发编辑保护。

## 验证

Windows / Python 3.14，基线 `8f5b52aaa`。对已有文件依次创建、更新、删除渠道，锁内读取从 6 次降至 3 次。
独立读取落盘文件核对引号、注释、其他写入者的配置与分区定位后修改的字段；拒绝或未命中的写入不通知。

`python -m pytest --no-cov -q` 运行 `tests/unit_tests/` 下的 `storage`、`enterprise/a2a_outbound`、
`gateway/test_storage_config_write_lock.py`、`gateway/test_channel_config_yaml.py` 和
`gateway/test_file_persistent_atomic_write.py`，158 项通过。同步到 `746e09f1b` 后复跑同一组，158 项通过。
覆盖跨进程锁、序列化与替换失败；未运行全仓测试。

2026-12-20，对齐 `ede3b0ea1` 后保留 `delete(expected=...)` 的完整行校验。
同一组测试 161 项通过，包括锁内只读取一次、快照不符时不写入也不通知、匹配后才删除。
