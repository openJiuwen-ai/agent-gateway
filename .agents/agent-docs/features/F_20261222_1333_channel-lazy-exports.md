---
id: F_20261222_1333_channel-lazy-exports
title: 集中声明渠道包的成对惰性导出
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager]
files:
  - agent_gateway/channel_manager/__init__.py
  - tests/unit_tests/gateway/test_protocol_runtime_import_contract.py
designs: []
design_note: 单模块内部重构，保留既有公开导出与按需加载契约。
---

# 集中声明渠道包的成对惰性导出

2026-12-22，Refs #121。渠道类和配置类原先在 `__all__`、分支条件和缓存字典里重复列出。
现在由 `_CHANNEL_EXPORTS` 按原顺序声明九个渠道模块及各自的两个名字，派生名称查找表和
`__all__` 的惰性部分。四个直接导出、`TYPE_CHECKING` 导入和 `dir()` 的可见名称保持不变。

不在包初始化时导入所有渠道，以免启动时加载未启用渠道的 SDK。访问一组中的任一名称时，
先解析两个对象，再一起写入包命名空间；逐个写入会在第二个名字缺失时留下不完整的缓存。
模块加载异常直接上抛；模块已加载但缺少声明的名称时，仍像原来的 `from ... import` 一样
抛出 `ImportError`。补齐模块后可重试，无需清除包级缓存。

## 验证与遗留

- Windows、Python 3.14，使用仓库 `.venv`，通过 `PYTHONPATH` 加载锁定的 agent-core
  `c08d6f8a5` 和 agent-protocol `3d70ab8a9` 源码。对照 `develop` 基线 `4aabbc19c`，
  22 个公开名称及顺序一致。九组分别从渠道类或配置类开始访问，核对缺失配置、恢复重试、
  成对缓存、对象身份及未访问组的缓存状态。新增隔离进程用例覆盖 Telegram 失败与重试。
- 对 `tests/unit_tests/gateway/` 下的 `test_protocol_runtime_import_contract.py`、
  `test_optional_channels_lifecycle.py` 和 `test_gateway_lazy_exports.py` 运行
  `python -m pytest --no-cov`：104 项通过，1 项失败。单独运行
  `test_dingtalk_sdk_start_failure_marks_runtime_failed`，干净基线和候选均读到 `RUNNING`
  而非预期的 `FAILED`；本次不修改钉钉启动状态处理。
- 用本地 `StubAgentServer` 运行 `st_test/testcases_gateway/` 下的
  `test_gateway_optional_channels_lifecycle.py`、`test_gateway_ws_handshake.py` 和
  `test_gateway_proxy_unary.py`，4 项通过，覆盖入口启停顺序、WebSocket 握手和非流式转发。
- 未验证冻结包和真实 SDK 账号。渠道导出、导入路径或打包方式变化后需重验相应入口。
