---
id: F_20261223_1819_db-list-column-readers
title: 数据库列表读取按查询复用列信息和方言
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/storage/backends/db]
files:
  - agent_gateway/storage/backends/db/column_metadata.py
  - agent_gateway/storage/backends/db/persistent_store.py
  - tests/unit_tests/storage/test_db_contract.py
designs: []
design_note: 仅优化 DB 后端一次列表查询内的行转换，保持存储契约、字段类型和写入逻辑。
---

# 数据库列表读取按查询复用列信息和方言

## 实施与决策

2026-12-23，基于 `ffd2a341f`。配置轮询和企业配置仓库通过 `DbPersistentBackend.list` 读取列表。
原来每行都要扫描同一张表的日期和布尔列，存在目标列时还会分别查询方言。现在仅在一次查询返回后
创建 `QueryColumns`，按列类型惰性复用结果，整批最多读取一次方言。单行入口仍直接使用 handler。
不在连接或进程级缓存，以免不同请求用到旧表或旧引擎。保持逐行转换顺序、空结果和异常语义，
不改变 `F_20261218_1202_section-write-snapshot` 的写入决策。

## 验证与限制

- Windows、Python 3.14.0，core `c08d6f8a`、protocol `3d70ab8a`、runtime foundation `a359e1ea`。
  `pytest -q --no-cov -o log_cli=false` 运行 `tests/unit_tests/storage` 及 `tests/unit_tests/gateway/`
  下 `test_config_poll_revision.py` 和 `test_db_column_metadata.py`，基线 87 通过，候选 88 通过。
  新增用例覆盖空结果、缺列、跨查询更换方言、输入隔离、非法日期及查询次数。
- 同进程用 `CRON_JOB_TABLE_DEF`，先核对两版 `list` 的结果和字段类型，再交替测量 7 轮。
  模拟 handler 返回字典行，1、100、1000 行每轮分别运行 500、50、5 次，单次中位耗时
  0.0111 → 0.0115、1.0941 → 0.6439、10.3237 → 5.7950 ms。临时文件 SQLite 实际读取 1000 行，
  每轮 3 次，24.9963 → 23.2315 ms。单行无加速，不推断生产请求延迟；未运行全仓或远端数据库联调。
