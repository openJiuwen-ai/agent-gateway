---
id: B_20261230_1110_workspace-error-isolation
title: 工作区转发异常和取消会触发个人版宿主导入
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/web_method_register/workspace.py
  - tests/unit_tests/enterprise/workspace/test_workspace_web_handlers.py
designs: []
design_note: 修复单模块异常分支绕过现有版本和宿主能力判断的问题，不改变公开接口。
---

# 工作区转发异常和取消会触发个人版宿主导入

`workspace.tree`、`preview`、`download` 和 `entries.delete` 的 `except` 会先求值
`_workspace_error_type()`，即使实际抛出的是 `CancelledError`。它重新加载本地宿主，
忽略了企业版短路和个人版缺包缓存。捕获导入错误只能掩盖现象，不能避免加载副作用。
修正后，匹配只读已探测类型，企业版不使用个人版的异常类型。

## 复现与对照

- Windows / Python 3.14.0，`2d97748fe` 按例重置能力缓存，在注册方法调用中让客户端解析抛错。
  四个方法合计，企业版尝试加载 4 次，缺包个人版 5 次；修正后分别 0 和 1 次，
  返回均为 `INTERNAL_ERROR`。另用同类型异常替身验证个人版业务错误保留码和详情
  （删除不带详情），切换企业版后不再把客户端异常误映为 `NOT_FOUND`。新增用例原先 6 败，修后 6 过。
- 仓外探针经 `_register_web_handlers` 绑定可用客户端替身，等待 `send_request` 启动后取消，
  用 `sys.meta_path` 记录并拒绝宿主根包加载。每种版本各执行上述四个方法，加载计数同上；
  两侧均传播全部取消且无额外响应。这是本地调用次数对照，不是线上耗时测量。

见[实施记录](../../../features/F_20261230_1110_workspace-error-isolation.md)。未新增或移除宿主导入点。
