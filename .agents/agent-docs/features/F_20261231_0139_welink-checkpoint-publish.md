---
id: F_20261231_0139_welink-checkpoint-publish
title: WeLink 统一 JSON 检查点发布与缓存确认
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_checkpoint.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_poller.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - tests/unit_tests/gateway/test_welink_checkpoint_publish.py
designs: [D-20261231-0133-welink-checkpoint-publish]
---

# WeLink 统一 JSON 检查点发布与缓存确认

2026-12-31 实施 [方案 A](../designs/active/D-20261231-0133-welink-checkpoint-publish/design.md)，
无设计偏差。局部替代游标和成员表的临时文件写法，不改变订阅、投递和恢复的业务规则。
没有专项 spec、配置、外部依赖、公开 API 或磁盘结构变更。

## 实施和取舍

独立模块 `welink_checkpoint` 承接原读取器写函数。共享读取器和独立频道可继续从
`welink_reader` 导入。轮询器直接使用新模块，避免反向导入读取器。三个写入口都在
同目录写独立文件并关闭，只重试替换，不重跑查询、投递、序列化和同步。重试配置
模块私有函数会扩大等待预算和错误范围，故没有引入该依赖。

游标和成员存储每次浅复制一份群映射，替换成功才切换缓存；新增成本随群数线性
增长。两者保留 `json.dumps` 整表编码和关闭流，不新增 `fsync`。待办等原检查点
仍使用 `json.dump` 流式写入并同步。正常路径无重试等待。未评估线上延迟。

## 验证和范围

候选为 `8b1b408d1` 加上述四文件。2026-12-31 Windows Python 3.11.18、3.14.0
各用 `python -m pytest --no-cov` 运行 `tests/unit_tests/gateway/test_welink*.py`、
同目录的 `test_optional_channels_lifecycle.py`、`test_persistent_bindings.py`、
`test_persistent_web_bindings.py`、`test_login_models_bounded.py`、`test_ag_ui_db_store.py`
及 `tests/unit_tests/extensions/test_runtime_state_lifecycle.py`，各 383 项通过。
含测试的反向依赖守卫与主干相同，5 处存量、无新增。

V1 至 V4 的对照、读句柄复现、异常和恢复证据见[故障记录](../bugfix/channel_manager/B_20261231_0139_welink-checkpoint-publish.md)。
已检查共享及独立读取入口、缓存读者、原有写入失败和旧待办恢复测试。未连接
真实 WeLink 或 AgentServer。故障期间同步重试会短暂占用调用线程；没有把读取器
全部内存状态、多个 JSON 文件或并发写者变成事务。文件系统、同步要求、缓存所有权
或轮询生命周期变化时，复验对应错误注入和恢复链路。
