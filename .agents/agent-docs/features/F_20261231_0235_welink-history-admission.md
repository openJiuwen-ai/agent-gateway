---
id: F_20261231_0235_welink-history-admission
title: WeLink 按当前订阅身份决定单次历史查询
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/welink/welink_reader.py
  - agent_gateway/channel_manager/im_platforms/welink/welink_poller.py
  - tests/unit_tests/gateway/test_welink_history_admission.py
designs: [D-20261231-0227-welink-history-admission]
---

# WeLink 按当前订阅身份决定单次历史查询

归档日期：2026-12-31。独立调整共享读取器与轮询器的内部交接，无设计偏差。
现行约束见[查询规约](../specs/channel_manager/S_06_welink-history-admission.md)，
复现见[故障记录](../bugfix/channel_manager/B_20261231_0235_welink-history-admission.md)。

## 决策与边界

`_post_reconcile_welink` 更新现有绑定表，`scan()` 把轮询交给工作线程。读取器选群时浅复制绑定表，
复核时沿用 `_eligible`，生成观察键时直接传入已匹配频道。代价为每轮选群临时多存一份绑定引用，
随绑定数线性增长，不新增数据库查询或跨网络的锁。失效群最多占用本轮机会。

仓内只有共享读取器提供原 `needs_catchup` 回调，现改为 `history_mode`。不再把共享助手的补读意图
记到成员发现的集合；独立频道不提供回调。重启整个读取器会打断其他群，单用初始快照则会错过改绑。
包导出、用户配置、提及登记、游标和观察键格式保持不变。

## 验证与限制

基线 `8b1b408d1`，候选为其上本项实现与测试。Windows Python 3.11.18 和 3.14.0，
模拟 CLI，临时 SQLite 及磁盘文件，事件同步控制选群与改绑次序。

- `python -m pytest --no-cov` 覆盖 `tests/unit_tests/gateway/` 中 `test_welink*.py`、
  `test_optional_channels_lifecycle.py`、`test_persistent_bindings.py`、`test_persistent_web_bindings.py`、
  `test_login_models_bounded.py`、`test_ag_ui_db_store.py` 和 `tests/unit_tests/extensions/test_runtime_state_lifecycle.py`，
  两版各 380 通过。移除、未订阅的新身份均无旧群请求；已订阅的新身份能收到首次补读，保留群继续轮询。
- 新增 10 项与上述 Runtime、登录及 AG-UI 的 6 项历史回归在同进程混排 10 轮，两版各 160 次通过。
  反向依赖守卫含测试无新增。

未连接真实 WeLink 或 AgentServer。绑定发布方式、订阅复核顺序或重试策略变化时应重跑上述场景。
