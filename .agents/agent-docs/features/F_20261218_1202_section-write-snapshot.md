---
id: F_20261218_1202_section-write-snapshot
title: 配置段写入复用同一次读取的正文、主键和版本
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/config, agent_gateway/storage]
files:
  - agent_gateway/config/section.py
  - agent_gateway/storage/protocols/persistent.py
  - agent_gateway/storage/backends/file_persistent.py
  - agent_gateway/storage/backends/db/persistent_store.py
  - tests/unit_tests/config/test_section_write_snapshot.py
  - tests/unit_tests/gateway/test_config_poll_revision.py
  - tests/unit_tests/gateway/test_config_section_upsert_body.py
  - tests/unit_tests/gateway/test_config_repository_order3.py
  - tests/unit_tests/storage/test_file_contract.py
  - tests/unit_tests/storage/test_db_contract.py
designs: []
design_note: 配置仓储内部读写路径优化，并为无主键 YAML 替换补充存储层快照条件删除；无独立设计。
---

# 配置段写入复用同一次读取的正文、主键和版本

## 关联依据与决策

关联 [#121](https://gitcode.com/openJiuwen/agent-gateway/issues/121)。此前先读正文计算变更，再由 `upsert` 或 `delete` 重读定位目标。两次读取之间若原行被删除重建，新行可能有相同的初始版本，导致旧正文按新主键写回。

- `merge`、`mutate`、`upsert_body` 和 `replace` 在每次尝试中复用同一行。正常命中只需一次仓储读取；合并和正文写入首次未命中时仍复查，先确定目标再计算正文。
- 原行消失后，允许重试的操作重新计算正文、来源与版本。数据库轮询表整段替换仍向调用方报告冲突；扁平列替换清空未提交字段。替换冲突是否允许重试由 codec 声明，不再依赖 `YamlSectionCodec` 具体类型。
- YAML 替换先删后建。无主键行以完整行快照作为删除条件和定位 key，文件与数据库后端仅在当前行仍与读取快照完全一致时删除；删除未命中时重新读取再替换，空段落也不会退化成任意删除。
- 直接 `upsert` 的输入是外部提供的完整文档，保留无版本保护时更新未命中可创建的行为。仅扩展内部持久化协议的删除条件，无用户可见 API、数据表或配置项变化，无需同步用户文档。

## 验证与边界

2026-12-18，Windows、Python 3.14，基线 `2e839fe15`。在基线源码上运行新测试文件及 SQLite 并发插入、重建用例，4 项通过、11 项失败：5 项重复读取，5 项记忆配置字段或版本不符，1 项日志重建后 `console_level` 从 `WARNING` 被覆盖为 `ERROR`。

首轮另用两个独立的文件后端模拟权限、日志 YAML 段读取后被并发重建且 `id` 改变。两例在基线上通过，在 `0cb89a9f4` 上因删除未命中后直接创建而触发 `DuplicateRecordError`，当时的修复后均只保留替换后的正文。

2026-12-20 检视确认真实权限、日志 YAML 段不带 `id`，首轮用例人为加入 `id`，掩盖了空主键删除会命中任意文档的问题。复查改为不含 `id` 的真实段结构，并补充初始空段、完整快照条件和存储契约用例；覆盖并发重建后重读、替换，以及空快照不会删除新文档。

改动后执行以下命令，99 项通过。SQLite 用例同时检查最终行的主键、版本、未修改字段及条件删除未命中。

```sh
python -m pytest --no-cov -q -o log_cli=false \
  tests/unit_tests/config/test_section_write_snapshot.py \
  tests/unit_tests/gateway/test_config_poll_revision.py \
  tests/unit_tests/gateway/test_config_section_upsert_body.py \
  tests/unit_tests/gateway/test_config_repository_order3.py \
  tests/unit_tests/gateway/test_logging_hotreload.py \
  tests/unit_tests/gateway/test_config_poll_loop.py \
  tests/unit_tests/storage/test_yaml_section_shape.py \
  tests/unit_tests/storage/test_file_contract.py \
  tests/unit_tests/storage/test_db_contract.py
```

本次只减少仓储读次数并处理可观察到的行变更。未给非轮询表增加同主键并发写保护；未将缺行复查与插入、YAML 删除与创建改为原子操作。删除后的创建窗口若再次出现并发插入，仍可能以存储层重复记录错误结束，而不是仓储冲突重试。
