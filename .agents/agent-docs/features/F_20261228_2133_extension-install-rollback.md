---
id: F_20261228_2133_extension-install-rollback
title: 由装配层回收未交接的 Gateway 扩展运行时
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/extensions_v2]
files:
  - agent_gateway/extensions_v2/assembly.py
  - tests/unit_tests/gateway/extensions_v2/test_gateway_extension_runtime_lifecycle.py
designs: []
design_note: 沿用 S_01 的单例与关闭职责，补齐初始化异常路径。
---

# 由装配层回收未交接的 Gateway 扩展运行时

2026-12-28，Refs #121。[故障记录](../bugfix/extensions_v2/B_20261228_2133_extension-install-rollback.md)
记录了三个不同的中断点。本项独立修正初始化到渠道接管之间的清理责任，不改变系统插件的加载选择。

`install_gateway_extensions` 在同一个临界区内启动运行时、挂接渠道钩子、发布单例并启动可选 CLI。
失败或取消时先撤下单例，再调用候选实例的 `shutdown()`。不能调用公开停机入口，因为它需要再次取得装配锁。
关闭操作单独运行并等待到结束：仅屏蔽一次取消仍会让重试越过未完成的清理。清理异常写入日志，
不覆盖首次取消；CLI 自身启动的普通异常仍由原有降级分支处理。正常请求和逐帧处理没有新增工作。

## 验证

Windows、Python 3.14.0，在 `974299ddd` 加本次差异的工作树运行 `python -m pytest --no-cov`
并选择 `tests/unit_tests/gateway/extensions_v2/` 中的 `test_gateway_extension_runtime_lifecycle.py`、
`test_gateway_auth_points.py`、`test_gateway_request.py`、`test_management_sync.py`，121 项通过。
新增用例从初始化入口验证存储解绑、内置处理器释放、重试绑定新渠道、可选 CLI 降级、重复取消和关闭错误。

同环境运行上述扩展 V2 全目录，基线 1221 通过、11 失败、1 跳过，候选 1227 通过、10 失败、1 跳过。
两侧按 pytest 用例 ID 比对，候选失败均在基线出现：8 项无法创建符号链接（WinError 1314），
另有数据素材 URL 缺失及文件导入目标变更时错误码不符。文件导入用例的失败组合在重复执行间有波动。
未连接真实 AgentServer 或外部 CLI；运行时关闭、渠道接管时机或 CLI 启动逻辑变化后需重验。

2026-12-28，变基到 `216c7f3ef`（已包含 CLI 转发任务回收）后，保留两个入口的规约并重新生成索引。
同环境复跑上述四个定向文件及 `test_presentation_control.py`、`test_gateway_review_hardening.py`：
143 通过、1 项因目录符号链接不可用跳过；依赖守卫含测试新增 0。未重跑扩展全目录。
