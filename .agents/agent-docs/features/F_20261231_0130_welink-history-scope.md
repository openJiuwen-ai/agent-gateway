---
id: F_20261231_0130_welink-history-scope
title: WeLink 共享读取器区分可补读页和增量
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_poller.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - tests/unit_tests/gateway/test_welink_history_scope.py
  - tests/unit_tests/gateway/test_welink_multi_runtime.py
designs: [D-20261231-0120-welink-history-scope]
---

# WeLink 共享读取器区分可补读页和增量

2026-12-31 按 [方案 A](../designs/active/D-20261231-0120-welink-history-scope/design.md)
实施，无设计偏差。这是共享读取器首次观察的一项新决定，不替代提及直达、发现模式、
企业装配或服务端可见性策略。没有专项 spec、公开 API、配置或存储格式变更。

## 实施与取舍

`WelinkRuntime.replace_channels` 原地变更绑定，提及可同时登记订阅。查询前的补读意图
不能代表查询结束时的资格。`WelinkPoller` 每轮清空 `catchup_page`，只对成功的
无游标请求提供过滤回声后的历史，包括有效空页。实际请求参数是页用途的依据，
不重新查询，不依赖消息数量。`poll()` 仍返回原来的普通消息列表。

订阅模式每轮只查一个群，解析时由请求指定群号。`WelinkReader._history_jobs` 按该群
查询一次资格，先准备首次观察，再为已观察或本页已安排补读的身份生成普通任务。
不再为每条消息重复查订阅来计划任务。任务各自持有目标列表，消费时仍核对身份和
订阅。保留已有的补读后普通投递、游标推进、重试和旧待办恢复逻辑。直接丢弃整轮会
延误已有助手；即时追加查询会改变每轮调用预算，均未采用。

## 验证与限制

候选为 `8b1b408d1` 加上述四个文件。2026-12-31 在 Windows Python 3.11.18 和
3.14.0 用 `python -m pytest --no-cov` 运行 `tests/unit_tests/gateway/test_welink*.py`、
同目录的 `test_optional_channels_lifecycle.py`、`test_persistent_bindings.py`、
`test_persistent_web_bindings.py`、`test_login_models_bounded.py`、`test_ag_ui_db_store.py`
和 `tests/unit_tests/extensions/test_runtime_state_lifecycle.py`，两版各 378 项通过。
3.14 首轮并行运行时两处替换临时文件报 WinError 5，原样单独重跑通过，未改变写入语义。
含测试的反向依赖守卫仍为基线 5 处，无新增。

V1 至 V4 的基线对照及磁盘证据见[故障记录](../bugfix/channel_manager/B_20261231_0130_welink-history-scope.md)。
另在 3.11 将六个并发场景的入站处理接到 `MessageHandler.handle_persistent_welink_event`，
以模拟客户端检查 26 个 E2A 请求的渠道、群、发件人和事件，六场景均通过。
未连接真实 WeLink、AgentServer。新助手可能多等一次该群调度，只保证下次最近一页
（最多 20 条），不修复既往错误观察或已建立的权限。查询模式、群调度、任务恢复、
绑定身份或入站协议变更时须复验。临时文件占用及轮询线程停止不属于本次修复。
