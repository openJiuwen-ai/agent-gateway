---
id: F_20261222_1444_file-partition-scan
title: 文件后端逐分区扫描，减少分页和写前定位的内存占用
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/storage/backends
files:
  - agent_gateway/storage/backends/file_persistent.py
  - tests/unit_tests/storage/test_file_contract.py
designs: []
design_note: 单模块内部优化，不改变存储协议、文件格式或写锁语义。
---

# 文件后端逐分区扫描

2026-12-22 · Refs #121

## 决策与边界

缺少路径字段时，原实现先保留全部分区的记录，即使只查询一条或只需定位写入文件。
改为按原路径顺序逐文件解析。无排序的正向分页只对命中行计数，跳过 offset 后保留当前页；
若先收集 offset + limit 条再切片，深分页仍会持有几乎全部记录。全局排序或负数切片仍收集全部命中行。

页满或找到首个更新目标后仍检查余下文件，否则后续包装数组的结构错误会被掩盖。
跨分区删除先完成严格读取，只保留路径，再逐文件加锁、重读并校验 expected。
这不提供跨文件事务，也不改变 [YAML 写入快照](F_20261219_1726_yaml-write-snapshot.md) 的锁内读写决策。

## 验证与限制

- Windows、Python 3.14，基于 develop `225ab9d66` 的本次工作区：`pytest --no-cov` 运行存储、配置、
  会话映射、日志热加载和 A2A outbound 相关单测 223 项通过；`test_a2a_outbound_http_lifecycle.py` 2 项通过。
  新增 8 例覆盖跨分区过滤分页、零和负数切片，以及后续分区异常时 get/update/delete 报错且首文件字节不变。
- 对照 `7bafdc8fc` 与本次实现：JSON 数组、映射、包装数组和 YAML 映射各 4 个分区，
  6 组过滤 × 3 种排序 × 10 组分页共 720 组结果一致。快进至上述基线仅涉及心跳与文档，存储代码和依赖未变。
- 本地 `tracemalloc` 样本：32 个包装 JSON 文件，每个 256 行，每行含 512 字符的 label。
  预热线程池后逐次回收并独立测量，首条 get 的 Python 分配峰值从 6658 降至 712 KiB，
  offset=8000、limit=5 从 6654 降至 710 KiB。单文件仍完整解码，未测 RSS、吞吐或全仓回归。
  路径顺序、解码器或分页策略变化后需重验。
