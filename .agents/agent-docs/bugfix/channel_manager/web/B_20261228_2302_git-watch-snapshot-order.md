---
id: B_20261228_2302_git-watch-snapshot-order
title: Git 旧轮询覆盖切换后的首个文件快照
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - agent_gateway/channel_manager/web/git_diff_watcher.py
  - tests/unit_tests/gateway/test_git_diff_watcher_snapshot_order.py
designs: []
design_note: 修复注册表内首响和共享轮询交错时错误发布数据的问题，沿用原协议和按层回滚语义。
---

# Git 旧轮询覆盖切换后的首个文件快照

## 现象与根因

同一 `watch_id` 从文件 `a` 切到 `b`。首响已带回 `b` 的 hunk，但客户端紧接着收到内容为空的 `b`，
下一轮又恢复。项目轮询只为 `a` 请求了 hunk，返回时却按同一对象上已更新的 `detail_files` 选择内容，
并把空结果写进新指纹。仅检查订阅对象仍在注册表中无法识别此变化。

另一个交错发生在首响回调尚未完成时：注册表中的临时状态已可被共享轮询读取，失败回滚不能撤回
已经发出的事件。修复按层限制可用轮次，并在回调取消时恢复原状态或移除尚未确认的新订阅。
详见 [F_20261228_2302_git-watch-snapshot-order](../../../features/F_20261228_2302_git-watch-snapshot-order.md)。

## 对照证据

- 本机 WebSocket 经 `WebChannel` 的 `/ws/git` 和 E2A 转发，AgentServer 客户端为替身。
  关闭历史摘要，挂起查询 `a` 的轮询，等 `b` 的首响 `+b1` 到达后放行。两版请求顺序均为
  `a1, b1, b1, b2`（从挂起查询开始计）。基线 `0165fd471` 首响后依次收到空 hunk、`+b1`、`+b2`，
  候选仅收到实际变化 `+b2`。两侧退订后均无订阅残留。
- 在基线加载新增 10 项回归，全部失败：同来源刷新和详情换路径产生过期事件；首响期间启动的两类轮询
  多查了会话历史；摘要、列表、详情在失败或取消前已经推送临时状态。候选全部通过，另核对未切换层和
  同项目其他连接的投递、回滚后恢复、相同内容去重与后续真实变化。
