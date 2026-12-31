---
id: F_20261231_0001_welink-live-fanout
title: WeLink 共享读取器按当前绑定选择下一位群消息接收者
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/welink]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - tests/unit_tests/gateway/test_welink_multi_runtime.py
designs: []
design_note: 仅修正 WeLink 共享读取器的实例查找时机，沿用既有订阅、待办和运行时视图。
---

# WeLink 共享读取器按当前绑定选择下一位群消息接收者

2026-12-31，Refs #121。首次记录共享读取器在局部重载期间的投递决策。
此处处理的是[过期的接收者实例](../bugfix/channel_manager/B_20261231_0001_welink-live-fanout.md)，
不改变消息别名、附件处理或独立频道的轮询。

## 状态归属

`targets` 保留原待办顺序，`target_agents` 固定原助手身份。每次处理这条待办时仍查询一次群订阅，
得到凭据和助手的组合。轮到某个凭据时才从 `WelinkRuntime.channel_view` 获取当前实例。
实例不存在、助手已变或原组合不在订阅中时按原来的失效路径移除该目标。同一助手更换实例时使用新实例。
已经进入 `_deliver` 的调用不撤回，订阅变化在下次读取订阅时可见。

不在每次等待后重建全部接收者，也不为每个目标单独查 SQLite。投递阶段省去对全部频道的遍历和实例字典副本，
只按待办中的凭据查当前视图及订阅集合。没有新增锁、CLI 调用、检查点字段或迁移步骤。

## 验证

以 `8b1b408d1` 为基线，Windows / Python 3.11.18 和 3.14.0 分别执行
`python -m pytest --no-cov -q -o log_cli=false`，选择 `tests/unit_tests/gateway/` 下
`test_welink*.py`、`test_optional_channels_lifecycle.py` 和 `test_persistent_web_bindings.py`，
各 273 项通过。测试使用模拟历史响应、实际订阅库和临时检查点文件，覆盖绑定变更及重启重试。
反向依赖守卫含测试，5 项存量、0 新增。未连接真实 WeLink 或 AgentServer，未测端到端吞吐。
