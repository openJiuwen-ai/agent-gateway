---
id: B_20261228_1214_bundle-member-switches
title: 组合包重新启用时 Gateway 成员未恢复
type: B
author: "lizhiyuan"
author_email: "lizhiyuan65@huawei.com"
modules: [agent_gateway/extensions_v2]
files:
  - agent_gateway/extensions_v2/management/containers.py
  - agent_gateway/extensions_v2/management/registry.py
  - tests/unit_tests/gateway/extensions_v2/test_gateway_package_management.py
  - tests/unit_tests/gateway/extensions_v2/test_package_events.py
  - agent_gateway/extensions_v2/management/install_state.py
  - agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md
designs: []
design_note: 沿用 S_01 的安装记录和运行报告约定，修正释放实例时对成员开关的写入。
---

# 组合包重新启用时 Gateway 成员未恢复

## 现象与影响

[Swarm #9056](https://gitcode.com/openJiuwen/jiuwenswarm/issues/9056) 中，组合包关闭后再开启，界面显示部分启用。按版本切回旧版也可能没有成员生效。验证时需同时核对安装记录、两端运行报告和插件详情。

## 根因与修复

整包停用时，AgentServer 已经保存成员选择。Gateway 在卸载处理器时又走了一次单插件禁用流程，把保留的选择改成关闭。同步过程中如果再按旧快照写回，还有可能覆盖另一个进程刚登记的占用。

按 [S_01](../../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md) 的约定，已迁移工作区的组合包成员仅释放运行实例。有运行报告时仍按原流程报告停用。如果成员占用已释放，遗留的 `pending` 状态仍会触发重试，界面也可能显示部分启用。Gateway 在共享状态事务中复核父包和成员，确认父包仍处于停用状态后，清除过期占用和残留的 `pending`、`active` 状态。独立插件和用户明确选择的禁用继续沿用各自的处理流程。

## 回归证据与限制

测试覆盖有无运行报告、成员显式禁用和过期占用。未占用成员的残留状态在一次同步后清除。并发用例确认旧实例确已释放，另一进程登记的新占用在下一次同步时正常加载。配套的 Swarm 修复保留切走版本的成员选择。联调用本地跨宿主组合包执行关闭、重开、升级和切回，分别在操作完成时及 3 秒后查询详情，并核对两个进程的加载记录。

已有记录中的关闭值没有标明来源。为保留用户选择，修复不批量重开历史上已关闭的成员。
