---
id: F_20261222_2124_json-map-lookup
title: 文件后端按 JSON 映射键缩小查询范围
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/storage/backends]
files:
  - agent_gateway/storage/backends/file_persistent.py
  - tests/unit_tests/storage/test_file_contract.py
designs: []
design_note: 仅减少文件后端只读查询的记录构造，不改存储接口、锁或文件格式。
---

# 文件后端按 JSON 映射键缩小查询范围

2026-12-22，Refs #121。个人版装配文件后端和 `SessionMapRepository` 时，`SessionMap.find_session_id`
的缓存未命中会触发 `get`。此前查一条也会为整个 JSON 映射复制记录并逐条过滤。

`get` 仍委托 `list`。路径字段排除后，若首个主键字段有普通字符串等值条件，按 JSON 外层键
只为每个分区中命中的值构造记录。仍读取所有相关分区并执行其他条件过滤、排序和分页。
保留空键、值为 null、外层键覆盖同名字段的行为。非字符串不强转；旧数组和包装文档沿用原解码。
不跨请求缓存文件，也不将部分记录交给写入路径。与 [写锁内复用 YAML 文档](F_20261219_1726_yaml-write-snapshot.md)
相互独立。仍完整解析 JSON，整体复杂度没有降到常数。

## 验证

- Windows，Python 3.14，锁文件与基线 `9a16d5f39` 一致。`python -m pytest --no-cov -q -o log_cli=false`
  运行 `tests/unit_tests/storage` 及 `tests/unit_tests/gateway/` 的 `test_session_map_repository_wiring.py`、
  `test_config_repository_order3.py`、`test_storage_config_write_lock.py`、`test_channel_config_yaml.py`、
  `test_file_persistent_atomic_write.py`。基线加 2 项回归和候选均 123 通过。
- 使用 `build_gateway_store_registry` 和临时文件，映射、数组、空值、非对象等 7 种文档，10 种键值、
  3 组条件、2 种排序及 5 组分页，共 2,100 对 `list` 结果一致。
- 同一份临时 `session_map.json`，调用 `SessionMapRepository.get` 取最后一条或不存在的键。
  每组预热 2 对，再交替计时 21 对。返回值符合预期，`list_all` 一致，文件字节未变。
  单独计数时，每次构造的映射记录由全表条数减至命中 1 条、未命中 0 条。

| 映射条数 | 命中中位耗时，基线 → 候选（ms） | 未命中中位耗时（ms） |
|---|---|---|
| 10 | 1.798 → 1.897 | 1.481 → 1.504 |
| 1,000 | 3.600 → 2.652 | 3.322 → 2.403 |
| 10,000 | 20.803 → 12.099 | 21.330 → 11.755 |

小文件未测得收益。数据包含异步调度、文件读取与解析，不代表线上请求或进程内缓存命中耗时。
未做完整 IM 链路联调；文件布局、记录解码或过滤语义变化后需重验。

## 2026-12-26：逐分区扫描接入后的复验

基线 `0aca99c8d` 已改为[逐分区扫描](F_20261222_1444_file-partition-scan.md)。现在由
`list` 将排除路径变量后的记录条件传给 `_iter_files`，不提前结束分区迭代。
只有读取 JSON 映射时才用普通字符串键选取单条记录；数组、包装文档仍先按原规则解码。
定位更新或删除目标时不传入查询条件，锁内 `_load_document` 仍读取完整文件。

- Windows、Python 3.14.0、锁定依赖。沿用上面的 pytest 范围，增加
  `tests/unit_tests/gateway/test_storage_async_bridge.py`。基线 132 项、候选 135 项通过。
  新增 3 项在原实现也通过，包含路径字段同名、混合分区排序分页与页满后遇到损坏文件。
- `SessionMap` 注入真实文件后端的 `SessionMapRepository`，两种作用域分别用新实例验证冷读、
  同一会话不同用户的查找、创建和更新；再通过 Repository 删除一条，确认另一条不受影响。
  基线和候选各阶段临时文件字节一致。未覆盖真实 IM 或数据库链路。
- 按上文方法复验 2,100 对查询，结果一致。每组计时 21 对，10 / 1,000 / 10,000 条时命中中位耗时
  （ms）依次为 0.793 → 0.771、1.892 → 1.318、14.066 → 8.191，未命中为 0.799 → 0.838、
  1.824 → 1.373、15.268 → 8.492。万条映射单次命中构造 1 条，未命中构造 0 条，仍完整解析 JSON。
